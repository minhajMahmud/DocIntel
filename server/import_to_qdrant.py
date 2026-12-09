"""Standalone importer for a DocIntel collection package. Needs only `pip install qdrant-client`.

Usage (inside the unzipped package):  python import_to_qdrant.py --url http://localhost:6333 [--collection NAME]
"""
import argparse
import hashlib
import json
from pathlib import Path

from qdrant_client import QdrantClient, models

ap = argparse.ArgumentParser()
ap.add_argument("--url", default="http://localhost:6333")
ap.add_argument("--api-key", default=None)
ap.add_argument("--collection", help="target name (default: the exported collection's name)")
ap.add_argument("--dir", default=str(Path(__file__).parent))
a = ap.parse_args()
root = Path(a.dir)
man = json.loads((root / "manifest.json").read_text())
cfg = json.loads((root / "collection.json").read_text())

for f in man["files"]:
    h = hashlib.sha256()
    with open(root / f["name"], "rb") as fh:
        while b := fh.read(2**20):
            h.update(b)
    if h.hexdigest() != f["sha256"]:
        raise SystemExit(f"checksum mismatch: {f['name']} (package damaged)")

name = a.collection or man["collection"]["name"]
c = QdrantClient(url=a.url, api_key=a.api_key, timeout=120)
if c.collection_exists(name):
    raise SystemExit(f"collection {name!r} already exists; pass --collection NEW_NAME")
c.create_collection(name, vectors_config={"dense": models.VectorParams(size=cfg["dense"]["size"],
                                                                       distance=models.Distance(cfg["dense"]["distance"]))},
                    sparse_vectors_config={"sparse": models.SparseVectorParams(modifier=models.Modifier.IDF)})
for field, kind in cfg.get("payload_indexes", {}).items():
    c.create_payload_index(name, field, models.PayloadSchemaType(kind))

batch, n = [], 0
with open(root / "points.jsonl", encoding="utf-8") as f:
    for line in f:
        p = json.loads(line)
        vec = {"dense": p["vector"]["dense"]}
        if p["vector"].get("sparse"):
            vec["sparse"] = models.SparseVector(**p["vector"]["sparse"])
        batch.append(models.PointStruct(id=p["id"], vector=vec, payload=p["payload"]))
        if len(batch) == 256:
            c.upsert(name, batch, wait=True)
            n, batch = n + len(batch), []
if batch:
    c.upsert(name, batch, wait=True)
    n += len(batch)
stored = c.count(name, exact=True).count
if stored != man["counts"]["points"]:
    raise SystemExit(f"imported {stored} points, expected {man['counts']['points']}")
print(f"imported {stored} points into {name!r} ({man['embedding']['model']}, {cfg['dense']['size']}-d)")
