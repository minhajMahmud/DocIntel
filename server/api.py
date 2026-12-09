"""FastAPI backend. Long work runs in Celery (server.tasks); this process only records, queues and reads."""
import hashlib
import json
import re
import shutil
import threading
import uuid
import zipfile
from pathlib import Path

import pymupdf
from fastapi import FastAPI, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import config, db, embed, vstore
from docintel.export import to_txt

from . import share_api
from .kb import METHODS, KBError, kb
from .tasks import TEXT, detect_format, doc_dir, extract_task, original, reviewed, vectorize_task

app = FastAPI(title="docintel")
app.include_router(share_api.router)


@app.middleware("http")
async def admin_only(request: Request, call_next):
    """With DOCINTEL_ADMIN_TOKEN set, all management API calls need it; share/API-key routes use their own credential."""
    p = request.url.path
    if p.startswith("/api/") and not share_api.PUBLIC.match(p) and not share_api.is_admin(request):
        return JSONResponse({"detail": "admin login required"}, status_code=401)
    return await call_next(request)

SUPPORTED = {"pdf", "docx", "doc", "xlsx", "xlsm", "xls", "pptx", "ppt", "png", "jpg", "jpeg", "tif", "tiff", "bmp", "webp",
             "zip"} | TEXT
MEDIA = {"mp3", "wav", "m4a", "ogg", "flac", "aac", "mp4", "mkv", "mov", "avi", "webm"}
_ID = re.compile(r"^[0-9a-f]{16}$")
_COLL = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
ZIP_MAX_MEMBERS, ZIP_MAX_BYTES = 500, 2 * 2**30


@app.on_event("startup")
def startup():
    config.DATA.mkdir(parents=True, exist_ok=True)
    db.init()
    # Warm the query encoder so the first search is not a 20 s model load.
    threading.Thread(target=lambda: embed.model(config.QUERY_DEVICE), daemon=True).start()


def get_doc(doc_id: str) -> dict:
    if not _ID.match(doc_id):
        raise HTTPException(400, "invalid document id")
    d = db.one("SELECT * FROM documents WHERE id=%s", doc_id)
    if not d:
        raise HTTPException(404, "document not found")
    return d


def coll_name(name: str | None) -> str:
    name = name or config.DEFAULT_COLLECTION
    if not _COLL.match(name):
        raise HTTPException(400, "collection name: 1-64 chars of letters, digits, _ or -")
    return name


def job_view(j):
    return j and {k: j[k] for k in ("id", "doc_id", "kind", "status", "steps", "error", "created_at", "finished_at")}


# ---------------- upload ----------------

def _ingest(tmp: Path, filename: str, size: int, sha: str, parent: str | None = None, collection: str | None = None) -> dict:
    named = Path(filename).suffix.lower().lstrip(".")
    ext = detect_format(tmp, named)  # stored and processed as what the bytes are, not what the name says
    doc_id = sha[:16]
    existing = db.one("SELECT id, extract_status FROM documents WHERE id=%s", doc_id)
    if existing:
        tmp.unlink(missing_ok=True)
        return {"id": doc_id, "filename": filename, "duplicate": True, "job_id": None}
    ddir = doc_dir(doc_id)
    ddir.mkdir(parents=True, exist_ok=True)
    dest = ddir / f"original.{ext or 'bin'}"
    shutil.move(tmp, dest)
    db.q("INSERT INTO documents (id, filename, format, size, parent_id) VALUES (%s,%s,%s,%s,%s)",
         doc_id, filename, ext or "unknown", size, parent)
    db.set_stage(doc_id, "UPLOADED", f"content is .{ext}, file name says .{named or '(none)'}" if ext != named else None)
    if ext == "zip":
        return _expand_zip(doc_id, dest, filename, collection)
    # collection: where the automatic vectorization after extraction stores the chunks
    job = db.new_job(doc_id, "extract", {"collection": collection})
    if ext in MEDIA:
        msg = f".{ext}: audio/video transcription is not available in this build"
        db.step(job, 1, "failed", msg)
        db.finish_job(job, "failed", f"File validation: {msg}")
        db.q("UPDATE documents SET extract_status='failed', report=%s WHERE id=%s",
             {"status": "failed", "units_failed": [{"unit": "file", "error": msg}], "warnings": [], "missing": []}, doc_id)
        db.set_stage(doc_id, "PROCESSING_FAILED", msg)
    else:
        extract_task.delay(str(job), doc_id)  # unsupported types fail visibly in the validation step
    return {"id": doc_id, "filename": filename, "duplicate": False, "job_id": str(job)}


def _expand_zip(doc_id: str, path: Path, filename: str, collection: str | None = None) -> dict:
    members, skipped = [], []
    try:
        with zipfile.ZipFile(path) as z:
            infos = [i for i in z.infolist() if not i.is_dir() and not i.filename.startswith("__MACOSX/")]
            if len(infos) > ZIP_MAX_MEMBERS or sum(i.file_size for i in infos) > ZIP_MAX_BYTES:
                raise ValueError(f"archive too large (>{ZIP_MAX_MEMBERS} files or >{ZIP_MAX_BYTES >> 30} GB unpacked)")
            for i in infos:
                name = Path(i.filename).name  # flatten: no path from the archive ever reaches the filesystem
                ext = Path(name).suffix.lower().lstrip(".")
                if ext not in SUPPORTED - {"zip"} and ext not in MEDIA:
                    skipped.append({"name": i.filename, "reason": f"unsupported type .{ext}"})
                    continue
                tmp = config.DATA / f"upload-{uuid.uuid4().hex}"
                h = hashlib.sha256()
                with z.open(i) as src, open(tmp, "wb") as out:
                    while b := src.read(2**20):
                        h.update(b)
                        out.write(b)
                r = _ingest(tmp, name, i.file_size, h.hexdigest(), parent=doc_id, collection=collection)
                members.append({"name": i.filename} | r)
        status = "partial" if skipped else "complete"
        rep = {"status": status, "members": members, "skipped": skipped, "warnings":
               [f"{len(skipped)} archive members not processed" ] if skipped else [], "missing": [], "units_failed": []}
    except (zipfile.BadZipFile, ValueError) as e:
        status = "failed"
        rep = {"status": "failed", "units_failed": [{"unit": "file", "error": str(e)}], "warnings": [], "missing": []}
    db.q("UPDATE documents SET extract_status=%s, report=%s WHERE id=%s", status, rep, doc_id)
    if status == "failed":
        db.set_stage(doc_id, "PROCESSING_FAILED", rep["units_failed"][0]["error"])
    else:  # the archive itself is not indexed; each member runs its own pipeline
        db.set_stage(doc_id, "EXTRACTED", f"archive: {len(members)} members processed as separate documents")
    return {"id": doc_id, "filename": filename, "duplicate": False, "job_id": None, "members": members, "skipped": skipped}


@app.post("/api/documents/upload")
async def upload(files: list[UploadFile], collection: str | None = Form(None)):
    coll = coll_name(collection) if collection else None
    out = []
    limit = config.MAX_UPLOAD_MB * 2**20
    for f in files:
        name = Path(f.filename or "upload").name
        tmp = config.DATA / f"upload-{uuid.uuid4().hex}"
        h, size = hashlib.sha256(), 0
        with open(tmp, "wb") as w:
            while b := await f.read(2**20):
                size += len(b)
                if size > limit:
                    break
                h.update(b)
                w.write(b)
        if size > limit:
            tmp.unlink()
            out.append({"filename": name, "error": f"file exceeds {config.MAX_UPLOAD_MB} MB"})
            continue
        fmt = detect_format(tmp, Path(name).suffix.lower().lstrip("."))
        if fmt not in SUPPORTED and fmt not in MEDIA:
            tmp.unlink()
            out.append({"filename": name, "error": f"unsupported file type .{fmt}"})
            continue
        out.append(_ingest(tmp, name, size, h.hexdigest(), collection=coll))
    return out


# ---------------- documents ----------------

@app.get("/api/documents")
def list_documents(q: str = "", page: int = 1, per_page: int = 25, include_members: bool = True):
    per_page = max(1, min(per_page, 200))
    where = "WHERE filename ILIKE %s" + ("" if include_members else " AND parent_id IS NULL")
    rows = db.q(f"SELECT id, filename, format, size, parent_id, extract_status, vector_status, stage, stage_reason, collection, chunk_count, "
                f"created_at, updated_at FROM documents {where} ORDER BY created_at DESC LIMIT %s OFFSET %s",
                f"%{q}%", per_page, (max(page, 1) - 1) * per_page)
    total = db.one(f"SELECT count(*) AS n FROM documents {where}", f"%{q}%")["n"]
    return {"items": rows, "total": total, "page": page, "per_page": per_page}


def _preview_pages(doc_id: str, fmt: str) -> dict:
    src = _preview_src(doc_id, fmt)
    if not src:
        err = doc_dir(doc_id) / "preview.err"
        return {"pages": 0, "reason": err.read_text() if err.exists() else f"no visual preview for .{fmt}"}
    with pymupdf.open(src) as p:
        return {"pages": len(p)}


def _preview_src(doc_id: str, fmt: str) -> Path | None:
    if fmt in ("pdf", "png", "jpg", "jpeg", "tif", "tiff", "bmp"):
        try:
            return original(doc_id)
        except FileNotFoundError:
            return None
    p = doc_dir(doc_id) / "preview.pdf"
    return p if p.exists() else None


@app.get("/api/documents/{doc_id}")
def get_document(doc_id: str):
    d = get_doc(doc_id)
    jobs = db.q("SELECT * FROM jobs WHERE doc_id=%s ORDER BY created_at DESC", doc_id)
    last = {k: job_view(next((j for j in jobs if j["kind"] == k), None)) for k in ("extract", "vectorize")}
    members = db.q("SELECT id, filename, format, extract_status, vector_status FROM documents WHERE parent_id=%s", doc_id)
    return d | {"jobs": last, "members": members, "preview": _preview_pages(doc_id, d["format"]) if d["format"] != "zip" else None}


@app.post("/api/documents/{doc_id}/extract")
def extract(doc_id: str):
    d = get_doc(doc_id)
    if d["format"] == "zip":
        raise HTTPException(400, "archives are expanded on upload; reprocess the member documents")
    if d["extract_status"] == "running":
        raise HTTPException(409, "extraction already running")
    job = db.new_job(doc_id, "extract", {"collection": d["collection"]})
    db.q("UPDATE documents SET extract_status='pending', updated_at=now() WHERE id=%s", doc_id)
    db.set_stage(doc_id, "UPLOADED", "reprocessing requested")
    extract_task.delay(str(job), doc_id)
    return {"job_id": str(job)}


@app.post("/api/documents/{doc_id}/cancel")
def cancel(doc_id: str):
    """Queued jobs never start; running ones stop at their next checkpoint (page, stage or embedding batch)."""
    get_doc(doc_id)
    jobs = db.q("UPDATE jobs SET status='cancelled' WHERE doc_id=%s AND status IN ('queued','running') RETURNING id, status",
                doc_id)
    if not jobs:
        raise HTTPException(409, "nothing to cancel: no queued or running job")
    db.set_stage(doc_id, "PROCESSING_FAILED", "cancelled by user")
    db.q("UPDATE documents SET extract_status = CASE WHEN extract_status IN ('pending','running') THEN 'failed' "
         "ELSE extract_status END, vector_status = CASE WHEN vector_status='running' THEN 'failed' ELSE vector_status END "
         "WHERE id=%s", doc_id)
    return {"cancelled": [str(j["id"]) for j in jobs]}


@app.post("/api/documents/{doc_id}/process")
def process(doc_id: str, collection: str | None = None):
    """Run whatever the document still needs: a good extraction is reused and only chunk/embed/store/verify run."""
    d = get_doc(doc_id)
    if any(j["status"] in ("queued", "running") for j in db.q("SELECT status FROM jobs WHERE doc_id=%s", doc_id)):
        raise HTTPException(409, "already processing")
    if d["extract_status"] in ("complete", "complete_ocr", "partial") and (doc_dir(doc_id) / "extraction.json").exists():
        return {"resumed_from": "chunking"} | vectorize(doc_id, VectorizeReq(collection=collection or d["collection"]))
    return {"resumed_from": "extraction"} | extract(doc_id)


@app.get("/api/documents/{doc_id}/extraction")
def get_extraction(doc_id: str):
    get_doc(doc_id)
    p = doc_dir(doc_id) / "extraction.json"
    if not p.exists():
        raise HTTPException(404, "not extracted yet")
    data = json.loads(p.read_text())
    data["reviews"] = {r["element_id"]: r["text"] for r in
                       db.q("SELECT element_id, text FROM reviews WHERE doc_id=%s", doc_id)}
    return data


@app.get("/api/documents/{doc_id}/download")
def download(doc_id: str, fmt: str = "json", reviewed_version: bool = False):
    get_doc(doc_id)
    if not (doc_dir(doc_id) / "extraction.json").exists():
        raise HTTPException(404, "not extracted yet")
    data = reviewed(doc_id) if reviewed_version else json.loads((doc_dir(doc_id) / "extraction.json").read_text())
    stem = Path(data["document"]["file"]).stem + (".reviewed" if reviewed_version else "")
    if fmt == "json":
        return Response(db.dumps(data), media_type="application/json",
                        headers={"Content-Disposition": f'attachment; filename="{stem}.json"'})
    return PlainTextResponse(to_txt(data), headers={"Content-Disposition": f'attachment; filename="{stem}.txt"'})


class Review(BaseModel):
    element_id: str
    text: str | None = None  # None removes the correction


@app.put("/api/documents/{doc_id}/review")
def review(doc_id: str, r: Review):
    get_doc(doc_id)
    data = json.loads((doc_dir(doc_id) / "extraction.json").read_text())
    if not any(e["id"] == r.element_id for e in data["elements"]):
        raise HTTPException(404, "element not found")
    if r.text is None:
        db.q("DELETE FROM reviews WHERE doc_id=%s AND element_id=%s", doc_id, r.element_id)
    else:
        db.q("INSERT INTO reviews (doc_id, element_id, text) VALUES (%s,%s,%s) ON CONFLICT (doc_id, element_id) "
             "DO UPDATE SET text=EXCLUDED.text, updated_at=now()", doc_id, r.element_id, r.text)
    return {"ok": True}


@app.get("/api/documents/{doc_id}/file")
def get_file(doc_id: str):
    d = get_doc(doc_id)
    try:
        return FileResponse(original(doc_id), filename=d["filename"])
    except FileNotFoundError as e:
        raise HTTPException(404, str(e))


@app.get("/api/documents/{doc_id}/pages/{n}")
def page_image(doc_id: str, n: int, dpi: int = 110):
    d = get_doc(doc_id)
    src = _preview_src(doc_id, d["format"])
    if not src:
        raise HTTPException(404, "no visual preview")
    with pymupdf.open(src) as p:
        if not 1 <= n <= len(p):
            raise HTTPException(404, "page out of range")
        png = p[n - 1].get_pixmap(dpi=max(36, min(dpi, 200))).tobytes("png")
    return Response(png, media_type="image/png", headers={"Cache-Control": "max-age=3600"})


class VectorizeReq(BaseModel):
    collection: str | None = None
    allow_uncertain: bool = False
    project_id: str | None = None  # "Add to Project Knowledge Base": also attach the collection to this project


@app.post("/api/documents/{doc_id}/vectorize")
def vectorize(doc_id: str, r: VectorizeReq):
    d = get_doc(doc_id)
    if d["extract_status"] in ("pending", "running"):
        raise HTTPException(409, "extraction not finished")
    if d["extract_status"] == "failed":
        raise HTTPException(400, "extraction failed; fix or reprocess before vectorizing")
    if d["vector_status"] == "running":
        raise HTTPException(409, "vectorization already running")
    if r.allow_uncertain and config.VECTOR_POLICY != "user_choice":
        raise HTTPException(403, f"processing policy {config.VECTOR_POLICY!r} forbids embedding uncertain content")
    coll = coll_name(r.collection)
    job = db.new_job(doc_id, "vectorize", {"collection": coll, "allow_uncertain": r.allow_uncertain})
    if r.project_id:
        if not db.one("SELECT 1 FROM projects WHERE id=%s", share_api._uuid(r.project_id)):
            raise HTTPException(404, "project not found")
        if not db.one("SELECT 1 FROM collections WHERE name=%s", coll):
            dim = embed.dim(config.QUERY_DEVICE)
            vstore.ensure(coll, dim)
            db.q("INSERT INTO collections (name, model, dim) VALUES (%s,%s,%s) ON CONFLICT DO NOTHING", coll, config.EMBED_MODEL, dim)
        db.q("INSERT INTO project_collections (project_id, collection) VALUES (%s,%s) ON CONFLICT DO NOTHING", r.project_id, coll)
    vectorize_task.delay(str(job), doc_id, coll, r.allow_uncertain)
    return {"job_id": str(job)}


@app.get("/api/documents/{doc_id}/chunks")
def chunks(doc_id: str):
    get_doc(doc_id)
    p = doc_dir(doc_id) / "chunks.json"
    if not p.exists():
        return {"chunks": [], "parents": {}, "stats": None}
    return json.loads(p.read_text())


@app.delete("/api/documents/{doc_id}")
def delete_document(doc_id: str):
    get_doc(doc_id)
    ids = [doc_id] + [m["id"] for m in db.q("SELECT id FROM documents WHERE parent_id=%s", doc_id)]
    colls = [c["name"] for c in db.q("SELECT name FROM collections")]
    for i in ids:
        for c in colls:  # every collection, not just the recorded one: no orphaned vectors
            vstore.delete_doc(c, i)
    db.q("DELETE FROM documents WHERE id = ANY(%s)", ids)
    for i in ids:
        shutil.rmtree(doc_dir(i), ignore_errors=True)
    return {"deleted": ids}


# ---------------- jobs ----------------

@app.get("/api/jobs/{job_id}")
def get_job(job_id: str):
    try:
        uuid.UUID(job_id)
    except ValueError:
        raise HTTPException(400, "invalid job id")
    j = db.one("SELECT * FROM jobs WHERE id=%s", job_id)
    if not j:
        raise HTTPException(404, "job not found")
    return job_view(j)


@app.get("/api/jobs")
def list_jobs(limit: int = 100):
    return db.q("SELECT j.id, j.doc_id, j.kind, j.status, j.steps, j.error, j.created_at, j.finished_at, d.filename "
                "FROM jobs j JOIN documents d ON d.id=j.doc_id ORDER BY j.created_at DESC LIMIT %s", min(limit, 500))


# ---------------- collections ----------------

class CollectionReq(BaseModel):
    name: str


@app.post("/api/collections")
def create_collection(r: CollectionReq):
    name = coll_name(r.name)
    if db.one("SELECT 1 FROM collections WHERE name=%s", name):
        raise HTTPException(409, "collection exists")
    dim = embed.dim(config.QUERY_DEVICE)
    vstore.ensure(name, dim)
    db.q("INSERT INTO collections (name, model, dim) VALUES (%s,%s,%s)", name, config.EMBED_MODEL, dim)
    return {"name": name, "dim": dim, "model": config.EMBED_MODEL}


def _coll_info(c):
    try:
        info = vstore.client().get_collection(c["name"])
        return c | {"points": info.points_count, "storage": str(info.status.value)}
    except Exception as e:
        return c | {"points": None, "storage": f"unavailable: {e}"}


@app.get("/api/collections")
def list_collections():
    return [_coll_info(c) | {"documents": c["documents"]} for c in db.q(
        "SELECT c.*, (SELECT count(*) FROM documents d WHERE d.collection=c.name AND d.vector_status='stored') AS documents "
        "FROM collections c ORDER BY c.created_at")]


@app.get("/api/collections/{name}")
def get_collection(name: str):
    c = db.one("SELECT * FROM collections WHERE name=%s", coll_name(name))
    if not c:
        raise HTTPException(404, "collection not found")
    docs = db.q("SELECT id, filename, format, chunk_count, updated_at FROM documents WHERE collection=%s "
                "AND vector_status='stored' ORDER BY updated_at DESC", name)
    return _coll_info(c) | {"docs": docs}


@app.get("/api/collections/{name}/points")
def collection_points(name: str, doc_id: str | None = None, limit: int = 50, offset: str | None = None):
    if doc_id and not _ID.match(doc_id):
        raise HTTPException(400, "invalid document id")
    pts, nxt = vstore.scroll(coll_name(name), doc_id, min(limit, 200), offset)
    return {"points": pts, "next": nxt}


@app.delete("/api/collections/{name}/documents/{doc_id}")
def remove_from_collection(name: str, doc_id: str):
    get_doc(doc_id)
    vstore.delete_doc(coll_name(name), doc_id)
    db.q("DELETE FROM chunks WHERE doc_id=%s AND collection=%s", doc_id, name)
    if db.q("UPDATE documents SET vector_status='none', collection=NULL WHERE id=%s AND collection=%s RETURNING id",
            doc_id, name):
        db.set_stage(doc_id, "EXTRACTED", f"vectors removed from collection {name!r}: not searchable")
    return {"ok": True}


@app.delete("/api/collections/{name}")
def delete_collection(name: str):
    name = coll_name(name)
    if vstore.client().collection_exists(name):
        vstore.client().delete_collection(name)
    db.q("DELETE FROM chunks WHERE collection=%s", name)
    db.q("UPDATE documents SET vector_status='none', collection=NULL, stage='EXTRACTED', "
         "stage_reason='collection deleted: not searchable' WHERE collection=%s", name)
    db.q("DELETE FROM collections WHERE name=%s", name)
    return {"ok": True}


# ---------------- search & ask ----------------

class SearchReq(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    collection: str | None = None
    collections: list[str] | None = None
    project_id: str | None = None
    limit: int = Field(10, ge=1, le=50)
    doc_id: str | None = None
    doc_ids: list[str] | None = None
    filters: dict | None = None
    mode: str = "hybrid"
    with_context: bool = False

    def kw(self):
        ids = (self.doc_ids or []) + ([self.doc_id] if self.doc_id else [])
        if any(not _ID.match(i) for i in ids):
            raise HTTPException(400, "invalid document id")
        return dict(collection=self.collection, collections=self.collections, project_id=self.project_id,
                    doc_ids=ids or None, filters=self.filters, limit=self.limit, mode=self.mode,
                    with_context=self.with_context)


def _kb(fn, *a, **kw):
    try:
        return fn(*a, **kw)
    except KBError as e:
        raise HTTPException(e.status, str(e))


def _scope(r: SearchReq):
    names = _kb(kb.collections, r.collection, r.collections, r.project_id)
    return names[0] if len(names) == 1 else names


@app.post("/api/search")
def search(r: SearchReq):
    hits = _kb(kb.search, r.query, **r.kw())
    return {"query": r.query, "collection": _scope(r), "method": METHODS.get(r.mode, r.mode),
            "min_similarity": config.MIN_SIMILARITY, "results": hits}


@app.post("/api/context")
def context(r: SearchReq, max_words: int = 1500):
    """RAG context block for other modules / LLM apps: evidence-grade passages with citation ids."""
    return _kb(kb.context, r.query, max_words=max_words, **r.kw())


@app.get("/api/settings")
def settings():
    return {"embed_model": config.EMBED_MODEL, "default_collection": config.DEFAULT_COLLECTION,
            "embed_batch": config.EMBED_BATCH, "max_upload_mb": config.MAX_UPLOAD_MB,
            "vector_policy": config.VECTOR_POLICY, "min_similarity": config.MIN_SIMILARITY,
            "supported": sorted(SUPPORTED), "media_supported": False,
            "processing_mode": f"worker {config.EMBED_DEVICE}, query {config.QUERY_DEVICE}",
            "sharing_enabled": config.SHARING, "auth_required": bool(config.ADMIN_TOKEN)}


from . import v1_api  # noqa: E402  (imports this module back; must come after every route it calls)

app.include_router(v1_api.router)

_dist = config.ROOT / "web" / "dist"
if _dist.exists():
    app.mount("/", StaticFiles(directory=_dist, html=True), name="web")
