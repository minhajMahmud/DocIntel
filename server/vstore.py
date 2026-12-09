import uuid

from qdrant_client import QdrantClient, models

from .config import QDRANT_URL

_client = None


def client() -> QdrantClient:
    global _client
    if _client is None:
        _client = QdrantClient(url=QDRANT_URL, timeout=60)
    return _client


def ensure(name: str, dim: int):
    c = client()
    if not c.collection_exists(name):
        c.create_collection(name, vectors_config={"dense": models.VectorParams(size=dim, distance=models.Distance.COSINE)},
                            sparse_vectors_config={"sparse": models.SparseVectorParams(modifier=models.Modifier.IDF)})
        for f in ("doc_id", "type", "lang"):
            c.create_payload_index(name, f, models.PayloadSchemaType.KEYWORD)
        c.create_payload_index(name, "page", models.PayloadSchemaType.INTEGER)
    else:
        size = c.get_collection(name).config.params.vectors["dense"].size
        if size != dim:
            raise ValueError(f"collection {name!r} has {size}-d vectors, model produces {dim}-d")


def point_id(chunk_id: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, chunk_id))


def doc_filter(doc_id: str):
    return models.Filter(must=[models.FieldCondition(key="doc_id", match=models.MatchValue(value=doc_id))])


def upsert(name: str, items: list[tuple[str, list[float], dict, dict]]):
    """items: (chunk_id, dense, sparse{indices,values}, payload)."""
    client().upsert(name, wait=True, points=[
        models.PointStruct(id=point_id(cid), vector={"dense": dv, "sparse": models.SparseVector(**sv)}, payload=p)
        for cid, dv, sv, p in items])


def delete_doc(name: str, doc_id: str, keep: list[str] | None = None):
    """Delete a document's points; with keep, only stale points whose chunk_id is not in keep."""
    c = client()
    if c.collection_exists(name):
        f = doc_filter(doc_id)
        if keep is not None:
            f.must_not = [models.FieldCondition(key="chunk_id", match=models.MatchAny(any=keep))]
        c.delete(name, points_selector=models.FilterSelector(filter=f), wait=True)


def count(name: str, doc_id: str | None = None) -> int:
    return client().count(name, count_filter=doc_filter(doc_id) if doc_id else None, exact=True).count


def search(name: str, dense: list[float], sparse: dict, limit: int, flt=None, mode: str = "hybrid"):
    """hybrid: dense + sparse candidates fused with reciprocal rank fusion; dense/sparse: one signal only.
    Exact cosine and keyword scores are attached to every hit either way."""
    c = client()
    if mode == "dense":
        fused = c.query_points(name, query=dense, using="dense", limit=limit, query_filter=flt, with_payload=True).points
    elif mode == "sparse":
        fused = c.query_points(name, query=models.SparseVector(**sparse), using="sparse", limit=limit, query_filter=flt,
                               with_payload=True).points
    else:
        fused = c.query_points(name, prefetch=[
            models.Prefetch(query=dense, using="dense", limit=limit * 4, filter=flt),
            models.Prefetch(query=models.SparseVector(**sparse), using="sparse", limit=limit * 4, filter=flt),
        ], query=models.FusionQuery(fusion=models.Fusion.RRF), limit=limit, with_payload=True).points
    if not fused:
        return []
    ids = [p.id for p in fused]
    cos = {p.id: p.score for p in c.query_points(name, query=dense, using="dense", limit=len(ids),
                                                  query_filter=models.Filter(must=[models.HasIdCondition(has_id=ids)])).points}
    kw = {p.id: p.score for p in c.query_points(name, query=models.SparseVector(**sparse), using="sparse", limit=len(ids),
                                                 query_filter=models.Filter(must=[models.HasIdCondition(has_id=ids)])).points}
    return [{"payload": p.payload, "rrf": p.score, "similarity": cos.get(p.id), "keyword": kw.get(p.id)} for p in fused]


def scroll(name: str, doc_id: str | None, limit: int, offset=None, with_vectors: bool = False):
    pts, nxt = client().scroll(name, scroll_filter=doc_filter(doc_id) if doc_id else None, limit=limit, offset=offset,
                               with_payload=True, with_vectors=["dense"] if with_vectors else False)
    if with_vectors:
        return [p.payload | {"vector": p.vector["dense"]} for p in pts], nxt
    return [p.payload for p in pts], nxt


def retrieve(name: str, chunk_ids: list[str]) -> list[dict]:
    return [p.payload for p in client().retrieve(name, [point_id(c) for c in chunk_ids], with_payload=True)]
