"""Exports and imports. Packages are versioned ZIPs with a manifest of SHA-256 checksums.
A transfer is only marked completed after the written package has been re-read and verified."""
import csv
import hashlib
import io
import json
import shutil
import time
import urllib.request
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from qdrant_client import models

from docintel import chunk as chunking
from docintel import export as docexport

from . import config, db, embed, vstore

DOC_SCHEMA = "docintel.document/1"
COLL_SCHEMA = "docintel.collection/1"
BATCH = 256


def tdir(tid: str) -> Path:
    return config.DATA / "transfers" / str(tid)


def set_status(tid, **kw):
    cols = ", ".join(f"{k}=%s" for k in kw)
    # list values here are JSON (files), not Postgres arrays
    vals = [db.Jsonb(v) if isinstance(v, list) else v for v in kw.values()]
    db.q(f"UPDATE transfers SET {cols} WHERE id=%s", *vals, tid)


def claim(tid) -> bool:
    return bool(db.q("UPDATE transfers SET status='running' WHERE id=%s AND status='queued' RETURNING id", tid))


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while b := f.read(2**20):
            h.update(b)
    return h.hexdigest()


def _zip(src: Path, files: list[dict], dest: Path):
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as z:
        for f in files:
            # Snapshots are already compressed tar archives.
            z.write(src / f["name"], f["name"], compress_type=zipfile.ZIP_STORED if f["name"].endswith(".snapshot") else None)
        z.write(src / "manifest.json", "manifest.json")


def verify_zip(path: Path) -> dict:
    """Re-read a package: every manifest file present with the recorded size and SHA-256."""
    with zipfile.ZipFile(path) as z:
        man = json.loads(z.read("manifest.json"))
        names = set(z.namelist())
        for f in man["files"]:
            if f["name"] not in names:
                raise ValueError(f"{f['name']} listed in manifest but missing from package")
            h, n = hashlib.sha256(), 0
            with z.open(f["name"]) as src:
                while b := src.read(2**20):
                    h.update(b)
                    n += len(b)
            if h.hexdigest() != f["sha256"] or n != f["size"]:
                raise ValueError(f"{f['name']}: checksum or size mismatch")
    return man


def _finish(tid, work: Path, files: list[dict], manifest: dict, verify_extra=None):
    for f in files:
        f["size"], f["sha256"] = (work / f["name"]).stat().st_size, sha256_file(work / f["name"])
    manifest["files"] = files
    (work / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1, default=str))
    set_status(tid, detail="packaging")
    pkg = tdir(tid) / "package.zip"
    _zip(work, files, pkg)
    set_status(tid, detail="verifying package")
    man = verify_zip(pkg)
    if verify_extra:
        verify_extra(pkg, man)
    shutil.rmtree(work, ignore_errors=True)
    set_status(tid, status="completed", detail="verified", size=pkg.stat().st_size,
               files=[{k: f[k] for k in ("name", "size", "sha256")} | {"note": f.get("note")} for f in files],
               finished_at=datetime.now(timezone.utc))


def _fail(tid, e: Exception, work: Path | None = None):
    if work:
        shutil.rmtree(work, ignore_errors=True)
    (tdir(tid) / "package.zip").unlink(missing_ok=True)  # never leave an unverified package downloadable
    set_status(tid, status="failed", error=str(e), finished_at=datetime.now(timezone.utc))


# ---------------- document export ----------------

def export_document(tid: str, doc_id: str, formats: list[str], include_original: bool):
    from .tasks import doc_dir, original, reviewed
    work = tdir(tid) / "work"
    try:
        set_status(tid, detail="rendering")
        doc = db.one("SELECT filename, format, extract_status, vector_status, collection FROM documents WHERE id=%s", doc_id)
        data = reviewed(doc_id)
        cp = doc_dir(doc_id) / "chunks.json"
        chunks = json.loads(cp.read_text()) if cp.exists() else None
        files = docexport.write(data, chunks, work, formats)
        if include_original:
            src = original(doc_id)
            name = "original/" + doc["filename"].replace("/", "_")
            (work / "original").mkdir(exist_ok=True)
            shutil.copy(src, work / name)
            files.append({"name": name, "format": "original", "note": "The uploaded file, unchanged."})
        manifest = {"schema_version": DOC_SCHEMA, "exported_at": datetime.now(timezone.utc).isoformat(),
                    "document": {"id": doc_id, "filename": doc["filename"], "format": doc["format"],
                                 "extraction_status": doc["extract_status"], "vector_status": doc["vector_status"],
                                 "collection": doc["collection"], "elements": len(data["elements"]),
                                 "chunks": len((chunks or {}).get("chunks") or []),
                                 "reviewed_elements": sum(1 for e in data["elements"] if e["attrs"].get("reviewed"))},
                    "report": data["report"], "formats": formats}

        def check(pkg, man):
            with zipfile.ZipFile(pkg) as z:
                if "extraction.json" in z.namelist():
                    n = len(json.loads(z.read("extraction.json"))["elements"])
                    if n != man["document"]["elements"]:
                        raise ValueError(f"extraction.json has {n} elements, expected {man['document']['elements']}")
        _finish(tid, work, files, manifest, check)
        db.audit("export.document.completed", doc_id, {"transfer": str(tid), "formats": formats})
    except Exception as e:
        _fail(tid, e, work)


# ---------------- collection export ----------------

def _collection_config(name: str) -> dict:
    info = vstore.client().get_collection(name)
    dense = info.config.params.vectors["dense"]
    return {"name": name, "dense": {"name": "dense", "size": dense.size, "distance": dense.distance.value},
            "sparse": {"name": "sparse", "modifier": "idf"},
            "payload_indexes": {k: str(v.data_type.value) for k, v in (info.payload_schema or {}).items()},
            "points_count": info.points_count}


def export_collection(tid: str, name: str, doc_id: str | None, snapshot: bool):
    work = tdir(tid) / "work"
    work.mkdir(parents=True, exist_ok=True)
    try:
        cfg = _collection_config(name)
        expected = vstore.count(name, doc_id)
        flt = vstore.doc_filter(doc_id) if doc_id else None
        docs: dict = {}
        versions = set()
        n, offset = 0, None
        fields = ["chunk_id", "doc_id", "filename", "type", "pages", "section", "status", "lang", "parent_id",
                  "model_version", "sources", "text"]
        with open(work / "points.jsonl", "w") as pj, open(work / "chunks.csv", "w", newline="", encoding="utf-8-sig") as cf:
            w = csv.writer(cf)
            w.writerow(fields)
            while True:  # streamed in batches: memory stays flat for any collection size
                pts, offset = vstore.client().scroll(name, scroll_filter=flt, limit=BATCH, offset=offset,
                                                     with_payload=True, with_vectors=True)
                for p in pts:
                    sv = p.vector.get("sparse")
                    pj.write(json.dumps({"id": str(p.id), "vector": {
                        "dense": p.vector["dense"],
                        "sparse": {"indices": list(sv.indices), "values": list(sv.values)} if sv else None},
                        "payload": p.payload}, ensure_ascii=False) + "\n")
                    pl = p.payload
                    w.writerow([json.dumps(pl.get(k), ensure_ascii=False) if isinstance(pl.get(k), list) else pl.get(k)
                                for k in fields])
                    d = docs.setdefault(pl["doc_id"], {"doc_id": pl["doc_id"], "filename": pl.get("filename"),
                                                       "format": pl.get("format"), "chunks": 0})
                    d["chunks"] += 1
                    versions.add(pl.get("model_version"))
                    n += 1
                set_status(tid, detail=f"exported {n}/{expected} points")
                if offset is None:
                    break
        if n != expected:
            raise ValueError(f"exported {n} points but the collection holds {expected}: it changed during export")
        files = [{"name": "points.jsonl", "note": "One point per line: id, dense + sparse vectors, full payload (text + metadata)."},
                 {"name": "chunks.csv", "note": "Chunk text and metadata without vectors."},
                 {"name": "collection.json", "note": "Qdrant collection configuration."},
                 {"name": "documents.json", "note": "Documents in this export with their chunk counts."},
                 {"name": "README.md", "note": "Setup, import and search instructions."},
                 {"name": "import_to_qdrant.py", "note": "Standalone importer (needs only qdrant-client)."}]
        (work / "collection.json").write_text(json.dumps(cfg, indent=1))
        (work / "documents.json").write_text(json.dumps(list(docs.values()), ensure_ascii=False, indent=1))
        (work / "README.md").write_text(_readme(name, cfg, versions, n))
        shutil.copy(Path(__file__).with_name("import_to_qdrant.py"), work / "import_to_qdrant.py")
        if snapshot and not doc_id:
            set_status(tid, detail="creating Qdrant snapshot")
            _snapshot(name, work / "qdrant.snapshot")
            files.append({"name": "qdrant.snapshot", "note": "Native Qdrant snapshot (restore via Qdrant's snapshot API)."})
        manifest = {"schema_version": COLL_SCHEMA, "exported_at": datetime.now(timezone.utc).isoformat(),
                    "collection": {"name": name, "id": name, "filter": {"doc_id": doc_id} if doc_id else None},
                    "embedding": {"model": config.EMBED_MODEL, "model_versions": sorted(v for v in versions if v),
                                  "dim": cfg["dense"]["size"], "distance": cfg["dense"]["distance"],
                                  "sparse": "hashed BM25 term weights (crc32 of NFC-lowercased tokens; Qdrant IDF modifier)"},
                    "chunking": {"strategy": "structure-aware (sections, tables with headers, sentence splits)",
                                 "version": chunking.VERSION, "max_words": config.CHUNK_WORDS,
                                 "overlap_words": config.CHUNK_OVERLAP, "parent_words": chunking.PARENT_WORDS},
                    "processing_version": config.PIPELINE_VERSION,
                    "counts": {"points": n, "documents": len(docs)}, "documents": list(docs.values())}

        def check(pkg, man):
            dim, lines = man["embedding"]["dim"], 0
            with zipfile.ZipFile(pkg) as z, z.open("points.jsonl") as f:
                for line in io.TextIOWrapper(f, encoding="utf-8"):
                    p = json.loads(line)
                    if len(p["vector"]["dense"]) != dim or not p["payload"].get("chunk_id") or "text" not in p["payload"]:
                        raise ValueError(f"point {p['id']} is missing its vector, chunk id or text")
                    lines += 1
            if lines != man["counts"]["points"]:
                raise ValueError(f"points.jsonl has {lines} lines, manifest says {man['counts']['points']}")
        _finish(tid, work, files, manifest, check)
        set_status(tid, result={"points": n, "documents": len(docs)})
        db.audit("export.collection.completed", name, {"transfer": str(tid), "points": n, "doc_id": doc_id})
    except Exception as e:
        _fail(tid, e, work)


def _snapshot(name: str, dest: Path):
    c = vstore.client()
    snap = c.create_snapshot(name, wait=True)
    try:
        with urllib.request.urlopen(f"{config.QDRANT_URL}/collections/{name}/snapshots/{snap.name}", timeout=600) as r, \
                open(dest, "wb") as out:
            shutil.copyfileobj(r, out, 2**20)
    finally:
        c.delete_snapshot(name, snap.name, wait=True)


def _readme(name, cfg, versions, n) -> str:
    return f"""# Vector collection package: {name}

{n} chunks with their text, metadata and vectors. Created by DocIntel ({COLL_SCHEMA}).

- Embedding model: `{config.EMBED_MODEL}` ({', '.join(sorted(v for v in versions if v))})
- Dense vectors: {cfg['dense']['size']} dimensions, {cfg['dense']['distance']} distance (named vector `dense`)
- Sparse vectors: named vector `sparse`, IDF modifier (keyword search)
- Integrity: `manifest.json` lists the SHA-256 of every file.

## Import into your own Qdrant

```bash
docker run -d -p 6333:6333 qdrant/qdrant
pip install qdrant-client
unzip package.zip -d pkg && cd pkg
python import_to_qdrant.py --url http://localhost:6333 --collection {name}
```

The importer verifies checksums, refuses to overwrite an existing collection and checks the point count afterwards.
Or upload `package.zip` on the **Export & Share** page of another DocIntel server (Import Collection).

## Search it

Queries must be embedded with the same model, or results are meaningless:

```python
from qdrant_client import QdrantClient
from sentence_transformers import SentenceTransformer

model = SentenceTransformer("{config.EMBED_MODEL}")
client = QdrantClient("http://localhost:6333")
q = model.encode("your question", normalize_embeddings=True).tolist()
for hit in client.query_points("{name}", query=q, using="dense", limit=5).points:
    p = hit.payload
    print(round(hit.score, 3), p["filename"], "page", p.get("pages"), p["chunk_id"])
    print(p["text"][:300])
```

Every payload carries `doc_id`, `chunk_id`, `filename`, `pages`, `section`, `sources` (file#page locators), `text`.
"""


# ---------------- collection import ----------------

def import_collection(tid: str, path: str, target: str | None):
    pkg = Path(path)
    created = None
    try:
        set_status(tid, detail="verifying package checksums")
        man = verify_zip(pkg)
        if not str(man.get("schema_version", "")).startswith("docintel.collection/"):
            raise ValueError(f"not a collection package (schema {man.get('schema_version')!r})")
        emb = man["embedding"]
        if emb["model"] != config.EMBED_MODEL:
            raise ValueError(f"package was embedded with {emb['model']}; this server embeds queries with "
                             f"{config.EMBED_MODEL}, so search would be meaningless")
        dim = embed.dim(config.EMBED_DEVICE)
        if emb["dim"] != dim:
            raise ValueError(f"package vectors are {emb['dim']}-d, this server's model produces {dim}-d")
        if emb["distance"].lower() != "cosine":
            raise ValueError(f"unsupported distance {emb['distance']}")
        name = target or man["collection"]["name"]
        from .kb import _COLL
        if not _COLL.match(name):
            raise ValueError(f"invalid collection name {name!r}")
        if vstore.client().collection_exists(name):
            raise ValueError(f"collection {name!r} already exists; choose another target name")
        vstore.ensure(name, dim)
        created = name
        n, batch, docs = 0, [], {}
        with zipfile.ZipFile(pkg) as z, z.open("points.jsonl") as f:
            for line in io.TextIOWrapper(f, encoding="utf-8"):
                p = json.loads(line)
                if len(p["vector"]["dense"]) != dim:
                    raise ValueError(f"point {p['id']} has a {len(p['vector']['dense'])}-d vector")
                vec = {"dense": p["vector"]["dense"]}
                if p["vector"].get("sparse"):
                    vec["sparse"] = models.SparseVector(**p["vector"]["sparse"])
                batch.append(models.PointStruct(id=p["id"], vector=vec, payload=p["payload"]))
                pl = p["payload"]
                d = docs.setdefault(pl["doc_id"], {"filename": pl.get("filename"), "format": pl.get("format"), "chunks": 0})
                d["chunks"] += 1
                if len(batch) >= BATCH:
                    vstore.client().upsert(name, batch, wait=True)
                    n += len(batch)
                    batch = []
                    set_status(tid, detail=f"imported {n}/{man['counts']['points']} points")
        if batch:
            vstore.client().upsert(name, batch, wait=True)
            n += len(batch)
        stored = vstore.count(name)
        if stored != man["counts"]["points"]:
            raise ValueError(f"stored {stored} points, package has {man['counts']['points']}")
        # Search check: a point's own vector must find that point first.
        with zipfile.ZipFile(pkg) as z, z.open("points.jsonl") as f:
            first = json.loads(next(io.TextIOWrapper(f, encoding="utf-8")))
        top = vstore.client().query_points(name, query=first["vector"]["dense"], using="dense", limit=1).points
        if not top or str(top[0].id) != first["id"]:
            raise ValueError("search check failed: a stored vector did not retrieve its own point")
        db.q("INSERT INTO collections (name, model, dim) VALUES (%s,%s,%s) ON CONFLICT DO NOTHING", name, emb["model"], dim)
        for doc_id, d in docs.items():
            # Imported documents are registered (search results link to them) but have no original file here.
            db.q("INSERT INTO documents (id, filename, format, size, extract_status, vector_status, collection, chunk_count, "
                 "report, stage, stage_reason) VALUES (%s,%s,%s,0,'imported','stored',%s,%s,%s,'NEEDS_REVIEW',"
                 "'imported from a package: vectors verified on import; original file and extraction are not on this "
                 "server') ON CONFLICT (id) DO NOTHING",
                 doc_id, d["filename"] or doc_id, d["format"] or "unknown", name, d["chunks"],
                 {"status": "imported", "imported_from": man["collection"], "exported_at": man["exported_at"],
                  "warnings": ["imported from a package: original file and extraction are not on this server"],
                  "missing": [], "units_failed": []})
        set_status(tid, status="completed", detail="verified", result={"collection": name, "points": stored,
                                                                        "documents": len(docs)},
                   finished_at=datetime.now(timezone.utc))
        db.audit("import.collection.completed", name, {"transfer": str(tid), "points": stored})
    except Exception as e:
        if created:
            vstore.client().delete_collection(created)  # no half-imported collections
        set_status(tid, status="failed", error=str(e), finished_at=datetime.now(timezone.utc))
    finally:
        pkg.unlink(missing_ok=True)
