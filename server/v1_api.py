"""External integration API (/api/v1): how other applications ingest documents and retrieve RAG-ready chunks.

Auth: the admin token (cookie or Bearer; open in local single-user mode) or an API key (Bearer or X-API-Key).
A key only sees its collections; `can_write` keys may also upload, process and delete vectors in them.
This platform stops at retrieval: answer generation belongs to the consuming RAG application.
"""
from pathlib import Path

from fastapi import APIRouter, Form, HTTPException, Request, UploadFile
from pydantic import BaseModel, Field

from . import api as core  # partially initialised at import time; only used inside handlers
from . import config, db, embed, share_api, vstore
from .kb import KBError, kb

router = APIRouter(prefix="/api/v1", tags=["integration v1"])
CHUNK_COLS = ("chunk_id, doc_id, collection, seq, type, text, section, pages, lang, status, parent_id, sources, quality, "
              "chunking_version, embedding_model, processing_version")


class Principal:
    def __init__(self, request: Request):
        if share_api.is_admin(request):
            self.key, self.collections, self.write = None, None, True  # admin: everything
        else:
            self.key = share_api._key(request)  # 401 on a bad key, rate-limited per key
            self.collections, self.write = self.key["collections"], self.key["can_write"]
        self.ip = share_api.ip(request)

    def sees(self, collection: str | None) -> bool:
        return self.collections is None or collection in self.collections

    def need_write(self, collection: str):
        if not self.write:
            raise HTTPException(403, "this API key is read-only")
        if not self.sees(collection):
            raise HTTPException(403, f"no access to collection {collection!r}")

    def doc(self, doc_id: str) -> dict:
        d = core.get_doc(doc_id)  # 400 bad id, 404 missing
        if not (self.sees(d["collection"]) or (self.key and d["uploaded_by_key"] == self.key["id"])):
            raise HTTPException(404, "document not found")  # same answer as missing: no existence leak
        return d

    def collection(self, name: str | None) -> str:
        if not name:
            if self.collections is None:
                return config.DEFAULT_COLLECTION
            if len(self.collections) != 1:
                raise HTTPException(400, "this key covers several collections: pass `collection`")
            return self.collections[0]
        if not self.sees(name):
            raise HTTPException(403, f"no access to collection {name!r}")
        return name

    def audit(self, action: str, target: str, detail: dict | None = None):
        db.audit(f"v1.{action}", target, (detail or {}) | {"key": str(self.key["id"]) if self.key else "admin"}, self.ip)


def _page(page: int, per_page: int) -> tuple[int, int]:
    if page < 1 or not 1 <= per_page <= 200:
        raise HTTPException(400, "page >= 1 and 1 <= per_page <= 200")
    return page, per_page


def _status(d: dict) -> dict:
    return {"document_id": d["id"], "stage": d["stage"], "stage_reason": d["stage_reason"],
            "rag_ready": d["stage"] == "RAG_READY", "extraction_status": d["extract_status"],
            "vector_status": d["vector_status"], "collection": d["collection"], "chunk_count": d["chunk_count"],
            "updated_at": d["updated_at"]}


def _doc(d: dict) -> dict:
    rep = d.get("report") or {}
    return _status(d) | {"filename": d["filename"], "file_type": d["format"], "size": d["size"],
                         "profile": rep.get("profile"), "extraction_confidence": rep.get("confidence"),
                         "warnings": rep.get("warnings", []), "missing": rep.get("missing", []),
                         "created_at": d["created_at"]}


def _chunk(r: dict) -> dict:
    """Stable external chunk schema (internal names differ: doc_id, section, type, sources)."""
    return {"chunk_id": r["chunk_id"], "document_id": r["doc_id"], "collection": r["collection"], "text": r["text"],
            "parent_chunk_id": r["parent_id"], "page_number": r["pages"][0] if r["pages"] else None,
            "pages": r["pages"], "section_title": r["section"], "element_type": r["type"],
            "source_reference": r["sources"][0] if r["sources"] else None, "source_references": r["sources"],
            "language": r["lang"], "extraction_quality": {"status": r["status"], **(r["quality"] or {})},
            "chunking_version": r["chunking_version"], "embedding_model": r["embedding_model"],
            "processing_version": r["processing_version"]}


# ---------------- documents ----------------

@router.post("/documents/upload")
async def upload(request: Request, files: list[UploadFile], collection: str | None = Form(None)):
    p = Principal(request)
    coll = p.collection(collection)
    p.need_write(coll)
    out = await core.upload(files, coll)
    if p.key:
        ids = [r["id"] for r in out if r.get("id") and not r.get("duplicate")]
        db.q("UPDATE documents SET uploaded_by_key=%s WHERE id = ANY(%s)", p.key["id"], ids)
    p.audit("upload", coll, {"files": [r.get("filename") for r in out]})
    return {"items": [{"document_id": r.get("id"), "filename": r["filename"], "duplicate": r.get("duplicate", False),
                       "error": r.get("error"), "status_url": r.get("id") and f"/api/v1/documents/{r['id']}/status"}
                      for r in out]}


@router.post("/documents/{doc_id}/process")
def process(doc_id: str, request: Request, collection: str | None = None):
    p = Principal(request)
    d = p.doc(doc_id)
    p.need_write(p.collection(collection or d["collection"]))
    p.audit("process", doc_id)
    return core.process(doc_id, p.collection(collection or d["collection"]))


@router.get("/documents")
def documents(request: Request, collection: str | None = None, stage: str | None = None, page: int = 1,
              per_page: int = 50):
    p = Principal(request)
    page, per_page = _page(page, per_page)
    where, args = ["true"], []
    if collection:
        where.append("collection = %s")
        args.append(p.collection(collection))
    if p.collections is not None:
        where.append("(collection = ANY(%s) OR uploaded_by_key = %s)")
        args += [p.collections, p.key["id"]]
    if stage:
        where.append("stage = %s")
        args.append(stage.upper())
    w = " AND ".join(where)
    rows = db.q(f"SELECT * FROM documents WHERE {w} ORDER BY created_at DESC LIMIT %s OFFSET %s",
                *args, per_page, (page - 1) * per_page)
    total = db.one(f"SELECT count(*) AS n FROM documents WHERE {w}", *args)["n"]
    return {"items": [_doc(d) for d in rows], "total": total, "page": page, "per_page": per_page}


@router.get("/documents/{doc_id}")
def document(doc_id: str, request: Request):
    return _doc(Principal(request).doc(doc_id))


@router.get("/documents/{doc_id}/status")
def status(doc_id: str, request: Request):
    d = Principal(request).doc(doc_id)
    jobs = db.q("SELECT kind, status, steps, error, created_at, finished_at FROM jobs WHERE doc_id=%s "
                "ORDER BY created_at DESC LIMIT 4", doc_id)
    ver = (d["vector_report"] or {}).get("verification")
    return _status(d) | {"jobs": jobs, "stage_log": d["stage_log"], "verification": ver}


@router.get("/documents/{doc_id}/extraction")
def extraction(doc_id: str, request: Request, representation: str = "structured", page: int = 1, per_page: int = 200):
    """structured: canonical elements with full metadata; raw: text as extracted; cleaned: normalized text."""
    Principal(request).doc(doc_id)
    if representation not in ("structured", "raw", "cleaned"):
        raise HTTPException(400, "representation must be structured, raw or cleaned")
    page, per_page = _page(page, per_page)
    data = core.get_extraction(doc_id)  # includes human corrections (reviews) separately, never merged into raw
    els = data["elements"]
    part = els[(page - 1) * per_page: page * per_page]
    if representation != "structured":
        key = "text" if representation == "raw" else "norm"
        part = [{"element_id": e["id"], "element_type": e["type"], "page_number": e["page"], "section_title": e["section"],
                 "text": e[key], "status": e["status"], "source_reference": e["source"]} for e in part]
    return {"document": data["document"], "report": data["report"], "reviews": data["reviews"],
            "representation": representation, "items": part, "total": len(els), "page": page, "per_page": per_page}


@router.get("/documents/{doc_id}/chunks")
def chunks(doc_id: str, request: Request, page: int = 1, per_page: int = 100):
    Principal(request).doc(doc_id)
    page, per_page = _page(page, per_page)
    rows = db.q(f"SELECT {CHUNK_COLS} FROM chunks WHERE doc_id=%s ORDER BY seq LIMIT %s OFFSET %s",
                doc_id, per_page, (page - 1) * per_page)
    total = db.one("SELECT count(*) AS n FROM chunks WHERE doc_id=%s", doc_id)["n"]
    return {"items": [_chunk(r) for r in rows], "total": total, "page": page, "per_page": per_page}


@router.get("/documents/{doc_id}/vectors")
def vectors(doc_id: str, request: Request, limit: int = 100, offset: str | None = None, with_vectors: bool = False):
    d = Principal(request).doc(doc_id)
    if not d["collection"]:
        raise HTTPException(404, "document has no vectors")
    if not 1 <= limit <= 256:
        raise HTTPException(400, "1 <= limit <= 256")
    pts, nxt = vstore.scroll(d["collection"], doc_id, limit, offset, with_vectors)
    return {"collection": d["collection"], "items": pts, "next_offset": nxt and str(nxt)}


@router.delete("/documents/{doc_id}/vectors")
def delete_vectors(doc_id: str, request: Request):
    p = Principal(request)
    d = p.doc(doc_id)
    if not d["collection"]:
        raise HTTPException(404, "document has no vectors")
    p.need_write(d["collection"])
    core.remove_from_collection(d["collection"], doc_id)
    left = vstore.count(d["collection"], doc_id)
    if left:
        raise HTTPException(500, f"{left} vectors remain after delete")
    p.audit("delete_vectors", doc_id, {"collection": d["collection"]})
    return {"document_id": doc_id, "collection": d["collection"], "deleted": True, "remaining_vectors": 0}


# ---------------- collections ----------------

def _coll(c: dict) -> dict:
    cl = vstore.client()
    info = cl.get_collection(c["name"]) if cl.collection_exists(c["name"]) else None
    return {"collection_id": c["name"], "name": c["name"], "embedding_model": c["model"], "dim": c["dim"],
            "distance": info and info.config.params.vectors["dense"].distance.value,
            "vectors": info and vstore.count(c["name"]), "status": info and info.status.value,
            "documents": db.one("SELECT count(*) AS n FROM documents WHERE collection=%s", c["name"])["n"],
            "created_at": c["created_at"]}


@router.get("/collections")
def collections(request: Request):
    p = Principal(request)
    rows = db.q("SELECT * FROM collections ORDER BY name")
    return {"items": [_coll(c) for c in rows if p.sees(c["name"])]}


class NewCollection(BaseModel):
    name: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")


@router.post("/collections")
def create_collection(r: NewCollection, request: Request):
    p = Principal(request)
    p.need_write(r.name)
    if db.one("SELECT 1 FROM collections WHERE name=%s", r.name) or vstore.client().collection_exists(r.name):
        raise HTTPException(409, "collection exists")
    dim = embed.dim(config.QUERY_DEVICE)
    vstore.ensure(r.name, dim)
    db.q("INSERT INTO collections (name, model, dim) VALUES (%s,%s,%s)", r.name, config.EMBED_MODEL, dim)
    p.audit("create_collection", r.name)
    return _coll(db.one("SELECT * FROM collections WHERE name=%s", r.name))


@router.get("/collections/{name}")
def collection(name: str, request: Request):
    Principal(request).collection(name)
    c = db.one("SELECT * FROM collections WHERE name=%s", name)
    if not c:
        raise HTTPException(404, "collection not found")
    return _coll(c)


# ---------------- retrieval ----------------

class Retrieve(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    collection: str | None = None  # collection_id; default: the key's only collection, or the default collection
    top_k: int = Field(10, ge=1, le=50)
    document_ids: list[str] | None = None
    filters: dict | None = None  # type, lang, section, page_from, page_to
    mode: str = "hybrid"  # hybrid | dense | sparse


def _result(h: dict) -> dict:
    return {"chunk_id": h["chunk_id"], "document_id": h["doc_id"], "filename": h["filename"], "text": h["text"],
            "score": h["score"], "similarity": h["similarity"], "keyword_score": h["keyword_score"],
            "evidence": h["evidence"], "page_number": h["page"], "pages": h["pages"], "section_title": h["section"],
            "element_type": h["type"], "source_reference": (h["sources"] or [None])[0], "source_references": h["sources"],
            "parent_chunk_id": h["parent_id"], "extraction_status": h["chunk_status"], "embedding_model": h["model_version"]}


@router.post("/retrieve")
def retrieve(r: Retrieve, request: Request):
    p = Principal(request)
    coll = p.collection(r.collection)
    if r.document_ids and any(not core._ID.match(i) for i in r.document_ids):
        raise HTTPException(400, "invalid document id")
    try:
        hits = kb.search(r.query, collection=coll, doc_ids=r.document_ids, filters=r.filters, limit=r.top_k, mode=r.mode)
    except KBError as e:
        raise HTTPException(e.status, str(e))
    p.audit("retrieve", coll)
    c = db.one("SELECT model, dim FROM collections WHERE name=%s", coll) or {}
    return {"query": r.query, "collection": coll, "top_k": r.top_k, "mode": r.mode,
            "min_similarity": config.MIN_SIMILARITY, "embedding": {"model": c.get("model"), "dim": c.get("dim")},
            "results": [_result(h) for h in hits]}


@router.post("/search")
def search(r: Retrieve, request: Request):
    """Alias of /retrieve (same request and response)."""
    return retrieve(r, request)


@router.get("/integration/config")
def integration_config(request: Request):
    from docintel import chunk as chunking
    p = Principal(request)
    return {"api_version": "v1", "processing_version": config.PIPELINE_VERSION,
            "embedding": {"model": config.EMBED_MODEL, "version": embed.version(), "distance": "Cosine",
                          "dim": embed.dim(config.QUERY_DEVICE)},
            "sparse": "hashed BM25 (crc32 tokens, Qdrant IDF), fused with dense by RRF in mode=hybrid",
            "chunking": {"version": chunking.VERSION, "max_words": config.CHUNK_WORDS,
                         "overlap_words": config.CHUNK_OVERLAP, "parent_words": chunking.PARENT_WORDS},
            "min_similarity": config.MIN_SIMILARITY, "rate_limit_per_minute": config.RATE_LIMIT,
            "collections": [c["name"] for c in db.q("SELECT name FROM collections ORDER BY name") if p.sees(c["name"])],
            "access": {"admin": p.key is None, "write": p.write},
            "stages": db.STAGES, "rag_ready_stage": "RAG_READY",
            "supported_formats": sorted(core.SUPPORTED), "max_upload_mb": config.MAX_UPLOAD_MB,
            "docs": "/docs (OpenAPI) and docs/API.md"}
