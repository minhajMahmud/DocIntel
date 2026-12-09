"""KnowledgeBaseService: the one interface every module (API, sharing, external RAG apps, exports) uses to read the
knowledge base. Retrieval only: answer generation belongs to the consuming RAG application, not this platform.

Documents live in Postgres (records) + data/docs (files, extraction, chunks); vectors live in Qdrant.
Nothing here copies content: callers get references (doc_id, chunk_id, collection) plus the stored passages.
"""
import json
import re

from qdrant_client import models

from . import config, db, embed, vstore
from .tasks import doc_dir

_COLL = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
METHODS = {"hybrid": "hybrid (dense + BM25 sparse, RRF fusion)", "dense": "dense semantic", "sparse": "BM25 keyword"}


class KBError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def _filter(doc_ids=None, filters=None) -> models.Filter | None:
    """filters: type, lang, section (exact), page_from, page_to. Unknown keys are rejected, not ignored."""
    f = dict(filters or {})
    bad = set(f) - {"type", "lang", "section", "page_from", "page_to"}
    if bad:
        raise KBError(400, f"unknown filter(s): {sorted(bad)}")
    must = []
    if doc_ids:
        must.append(models.FieldCondition(key="doc_id", match=models.MatchAny(any=list(doc_ids))))
    for k in ("type", "lang", "section"):
        if f.get(k):
            must.append(models.FieldCondition(key=k, match=models.MatchValue(value=f[k])))
    if f.get("page_from") is not None or f.get("page_to") is not None:
        must.append(models.FieldCondition(key="page", range=models.Range(gte=f.get("page_from"), lte=f.get("page_to"))))
    return models.Filter(must=must) if must else None


def _hit(h, coll):
    p = h["payload"]
    return {"chunk_id": p["chunk_id"], "doc_id": p["doc_id"], "filename": p["filename"], "collection": coll,
            "page": p.get("page"), "pages": p.get("pages"), "section": p.get("section"), "type": p.get("type"),
            "text": p["text"], "sources": p.get("sources"), "table": p.get("table"), "image": p.get("image"),
            "chunk_status": p.get("status"), "model_version": p.get("model_version"), "parent_id": p.get("parent_id"),
            "score": round(h["rrf"], 4), "similarity": h["similarity"] and round(h["similarity"], 4),
            "keyword_score": h["keyword"] and round(h["keyword"], 4), "rerank_score": None,
            "evidence": (h["similarity"] or 0) >= config.MIN_SIMILARITY}


class KnowledgeBaseService:
    def collections(self, collection: str | None = None, collections: list[str] | None = None,
                    project_id: str | None = None) -> list[str]:
        """Resolve the search scope: explicit collection(s), a project's collections, or the default collection."""
        if project_id:
            names = [r["collection"] for r in db.q("SELECT collection FROM project_collections WHERE project_id=%s",
                                                    project_id)]
            if not db.one("SELECT 1 FROM projects WHERE id=%s", project_id):
                raise KBError(404, "project not found")
            if not names:
                raise KBError(400, "project has no collections")
        else:
            names = collections or [collection or config.DEFAULT_COLLECTION]
        for n in names:
            if not _COLL.match(n):
                raise KBError(400, f"invalid collection name {n!r}")
            if not vstore.client().collection_exists(n):
                raise KBError(404, f"collection {n!r} does not exist")
        return names

    def search(self, query: str, *, collection=None, collections=None, project_id=None, doc_ids=None, filters=None,
               limit: int = 10, mode: str = "hybrid", with_context: bool = False) -> list[dict]:
        if mode not in METHODS:
            raise KBError(400, f"mode must be one of {list(METHODS)}")
        names = self.collections(collection, collections, project_id)
        flt = _filter(doc_ids, filters)
        dense = embed.encode([query], config.QUERY_DEVICE, 1, query=True)[0]
        sparse = embed.sparse(query, query=True)
        hits = [_hit(h, n) for n in names for h in vstore.search(n, dense, sparse, limit, flt, mode)]
        # One collection keeps its fused order; across collections the shared cosine scale decides.
        if len(names) > 1:
            hits.sort(key=lambda h: h["similarity"] or 0, reverse=True)
        hits = hits[:limit]
        if with_context:
            parents: dict = {}
            for h in hits:
                if h["parent_id"]:
                    if h["doc_id"] not in parents:
                        cp = doc_dir(h["doc_id"]) / "chunks.json"
                        parents[h["doc_id"]] = json.loads(cp.read_text())["parents"] if cp.exists() else {}
                    h["context"] = parents[h["doc_id"]].get(h["parent_id"], {}).get("text")
        return hits

    def passages(self, collection: str, chunk_ids: list[str]) -> list[dict]:
        """Exact stored passages by chunk id (source passage retrieval)."""
        self.collections(collection)
        return vstore.retrieve(collection, chunk_ids)

    def document(self, doc_id: str) -> dict | None:
        d = db.one("SELECT id, filename, format, extract_status, vector_status, collection, chunk_count, report, "
                   "vector_report, created_at FROM documents WHERE id=%s", doc_id)
        if d:
            cp = doc_dir(doc_id) / "chunks.json"
            d["chunks"] = json.loads(cp.read_text())["chunks"] if cp.exists() else []
        return d

    def context(self, query: str, max_words: int = 1500, **kw) -> dict:
        """RAG context: evidence-grade passages only, each tagged with its citation id and source."""
        hits = [h for h in self.search(query, **kw) if h["evidence"]]
        parts, used, words = [], [], 0
        for h in hits:
            w = len(h["text"].split())
            if words + w > max_words and parts:
                break
            parts.append(f"[{h['chunk_id']}] ({h['filename']}, page {h['page']}, {h['section']})\n{h['text']}")
            used.append(h)
            words += w
        return {"context": "\n\n".join(parts), "citations": used}


kb = KnowledgeBaseService()
