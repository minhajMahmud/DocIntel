"""End-to-end: knowledge base, document export, collection export -> restore into a SEPARATE Qdrant -> search,
server-side import, share links, API keys, admin auth.

Usage: DOCINTEL_ADMIN_TOKEN=... .venv/bin/python scripts/e2e_export.py http://127.0.0.1:8001
Needs docker (starts a throwaway Qdrant on 127.0.0.1:6334) and the server started with DOCINTEL_SHARING=1.
"""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import e2e  # noqa: E402  (reuses its fixtures and upload helper)

API = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8001"
TOKEN = os.environ.get("DOCINTEL_ADMIN_TOKEN", "")
COLL = f"exp_{int(time.time())}"
RESTORE_PORT = 6334
fails = []


def call(method, path, body=None, files=None, headers=None, admin=True, raw=False, form=None):
    e2e.API = API
    h = dict(headers or {})
    if admin and TOKEN:
        h["Authorization"] = f"Bearer {TOKEN}"
    if files:
        boundary = "x9boundary"
        data = b""
        for k, v in (form or {}).items():
            data += f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode()
        for field, f in files:
            data += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{field}\"; filename=\"{f.name}\"\r\n"
                     f"Content-Type: application/octet-stream\r\n\r\n").encode() + f.read_bytes() + b"\r\n"
        data += f"--{boundary}--\r\n".encode()
        h["Content-Type"] = f"multipart/form-data; boundary={boundary}"
    else:
        data = json.dumps(body).encode() if body is not None else None
        if body is not None:
            h["Content-Type"] = "application/json"
    req = urllib.request.Request(API + path, data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=600) as r:
            out = r.read()
            return (r.status, out) if raw else (r.status, json.loads(out))
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def ok(cond, msg):
    print(("  ok   " if cond else "  FAIL ") + msg)
    if not cond:
        fails.append(msg)


def wait(path, key="status", done=("completed", "failed"), timeout=900):
    t0 = time.time()
    while time.time() - t0 < timeout:
        st, j = call("GET", path)
        if st == 200 and j[key] in done:
            return j
        time.sleep(1)
    raise TimeoutError(path)


def wait_doc(doc_id, kind):
    t0 = time.time()
    while time.time() - t0 < 900:
        st, d = call("GET", f"/api/documents/{doc_id}")
        j = d["jobs"][kind]
        if j and j["status"] in ("completed", "failed"):
            return d, j
        time.sleep(1)
    raise TimeoutError(doc_id)


def e2e_wait_stage(doc_id):
    t0 = time.time()
    while time.time() - t0 < 900:
        st, d = call("GET", f"/api/documents/{doc_id}")
        if d["stage"] in ("RAG_READY", "NEEDS_REVIEW", "PROCESSING_FAILED") and not any(
                j and j["status"] in ("queued", "running") for j in d["jobs"].values()):
            return d
        time.sleep(1)
    raise TimeoutError(doc_id)


def verify_pkg(path: Path) -> dict:
    with zipfile.ZipFile(path) as z:
        man = json.loads(z.read("manifest.json"))
        for f in man["files"]:
            if hashlib.sha256(z.read(f["name"])).hexdigest() != f["sha256"]:
                raise ValueError(f"bad checksum {f['name']}")
    return man


def main():
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        fx = e2e.build(d)

        print("auth")
        st, _ = call("GET", "/api/documents", admin=False)
        ok(st == 401 if TOKEN else st == 200, f"management API without admin token -> {st}")

        print("knowledge base")
        st, proj = call("POST", "/api/projects", {"name": COLL})
        ok(st == 200, "create project")
        ids = {}
        for name in ("digital.pdf", "bangla.pdf", "inventory.xlsx"):
            st, r = call("POST", "/api/documents/upload", files=[("files", d / name)], form={"collection": COLL})
            ids[name] = r[0]["id"]
        for name, i in ids.items():
            doc = e2e_wait_stage(i)
            ok(doc["stage"] in ("RAG_READY", "NEEDS_REVIEW"), f"auto pipeline {name} -> {doc['stage']}")
            # Re-embed into the same collection via "Add to Project Knowledge Base": must not duplicate vectors.
            before = doc["vector_report"]["stored"]
            st, _ = call("POST", f"/api/documents/{i}/vectorize", {"collection": COLL, "project_id": proj["id"]})
            doc, j = wait_doc(i, "vectorize")
            st, pts = call("GET", f"/api/collections/{COLL}/points?doc_id={i}&limit=500")
            ok(j["status"] == "completed" and len(pts["points"]) == before,
               f"re-embed {name} into project: {len(pts['points'])} points (was {before}), no duplicates")
        st, p = call("GET", f"/api/projects/{proj['id']}")
        ok(set(p["collections"]) == {COLL} and len(p["documents"]) == 3, "project lists collection and 3 documents")
        st, r = call("POST", "/api/search", {"query": "How long is the pump warranty?", "project_id": proj["id"]})
        ok(st == 200 and r["results"][0]["doc_id"] == ids["digital.pdf"] and 2 in r["results"][0]["pages"],
           "project-scoped search finds warranty on page 2")
        st, c = call("POST", "/api/context", {"query": "How long is the pump warranty?", "project_id": proj["id"]})
        ok(st == 200 and "36 months" in c["context"] and c["citations"], "RAG context block with citations")

        print("document export")
        st, r = call("POST", f"/api/exports/documents/{ids['digital.pdf']}", {})
        ex = wait(f"/api/exports/{r['export_id']}")
        ok(ex["status"] == "completed" and ex["download"], f"document export {ex['status']} {ex.get('error') or ''}")
        st, blob = call("GET", f"/api/exports/{r['export_id']}/download", raw=True)
        (d / "doc.zip").write_bytes(blob)
        man = verify_pkg(d / "doc.zip")
        names = {f["name"] for f in man["files"]}
        want = {"extraction.json", "chunks.json", "elements.jsonl", "chunks.jsonl", "elements.csv", "chunks.csv",
                "extraction.txt", "extraction.md", "extraction.html", "extraction.docx", "extraction.xlsx", "extraction.pdf"}
        ok(want <= names and any(n.startswith("original/") for n in names), f"document package has all formats ({len(names)} files)")
        with zipfile.ZipFile(d / "doc.zip") as z:
            ok("36 months" in z.read("extraction.md").decode(), "markdown carries the extracted fact")

        print("collection export -> separate Qdrant")
        st, r = call("POST", f"/api/exports/collections/{COLL}", {"snapshot": True})
        ex = wait(f"/api/exports/{r['export_id']}")
        ok(ex["status"] == "completed", f"collection export {ex['status']} {ex.get('error') or ''}")
        st, blob = call("GET", f"/api/exports/{r['export_id']}/download", raw=True)
        pkg = d / "coll.zip"
        pkg.write_bytes(blob)
        man = verify_pkg(pkg)
        ok(man["embedding"]["dim"] == 1024 and man["embedding"]["distance"] == "Cosine" and man["chunking"]["max_words"]
           and man["counts"]["documents"] == 3 and "qdrant.snapshot" in {f["name"] for f in man["files"]},
           f"manifest: model {man['embedding']['model']}, {man['counts']['points']} points, snapshot included")
        unz = d / "pkg"
        zipfile.ZipFile(pkg).extractall(unz)
        subprocess.run(["docker", "rm", "-f", "docintel-restore-test"], capture_output=True)
        subprocess.run(["docker", "run", "-d", "--name", "docintel-restore-test", "-p", f"127.0.0.1:{RESTORE_PORT}:6333",
                        "qdrant/qdrant:v1.15.4"], check=True, capture_output=True)
        try:
            for _ in range(60):
                try:
                    urllib.request.urlopen(f"http://127.0.0.1:{RESTORE_PORT}/readyz", timeout=1)
                    break
                except Exception:
                    time.sleep(1)
            out = subprocess.run([sys.executable, str(unz / "import_to_qdrant.py"), "--url",
                                  f"http://127.0.0.1:{RESTORE_PORT}"], capture_output=True, text=True)
            ok(out.returncode == 0, f"standalone import: {out.stdout.strip() or out.stderr.strip()[-300:]}")
            from qdrant_client import QdrantClient
            from sentence_transformers import SentenceTransformer
            snap = sorted((Path.home() / ".cache/huggingface/hub/models--BAAI--bge-m3/snapshots").glob("*"))[-1]
            import torch  # fp16 on CPU: half the RAM of a second full model next to the running API and worker
            q = SentenceTransformer(str(snap), device="cpu", model_kwargs={"torch_dtype": torch.float16}).encode(
                "How long is the pump warranty?", normalize_embeddings=True).astype("float32")
            hits = QdrantClient(f"http://127.0.0.1:{RESTORE_PORT}").query_points(COLL, query=q.tolist(), using="dense", limit=3).points
            top = hits[0].payload if hits else {}
            ok("36 months" in top.get("text", "") and top.get("doc_id") == ids["digital.pdf"] and 2 in top.get("pages", []),
               f"search in restored Qdrant -> {top.get('filename')} p{top.get('pages')} score {hits and round(hits[0].score, 3)}")
        finally:
            subprocess.run(["docker", "rm", "-f", "docintel-restore-test"], capture_output=True)

        print("server-side import")
        st, r = call("POST", "/api/imports/collections", files=[("file", pkg)], form={"target": COLL + "_restored"})
        im = wait(f"/api/imports/{r['import_id']}")
        ok(im["status"] == "completed", f"import {im['status']} {im.get('error') or ''} {im.get('result')}")
        st, r2 = call("POST", "/api/imports/collections", files=[("file", pkg)], form={"target": COLL + "_restored"})
        im2 = wait(f"/api/imports/{r2['import_id']}")
        ok(im2["status"] == "failed" and "already exists" in (im2["error"] or ""), "import refuses to overwrite")
        bad = d / "bad.zip"
        with zipfile.ZipFile(pkg) as zin, zipfile.ZipFile(bad, "w") as zout:
            for n in zin.namelist():
                data = zin.read(n)
                zout.writestr(n, data.replace(b"36 months", b"99 months") if n == "points.jsonl" else data)
        st, r3 = call("POST", "/api/imports/collections", files=[("file", bad)], form={"target": COLL + "_tampered"})
        im3 = wait(f"/api/imports/{r3['import_id']}")
        ok(im3["status"] == "failed" and "checksum" in (im3["error"] or ""), "tampered package rejected by checksum")
        st, r = call("POST", "/api/search", {"query": "গ্রন্থাগারে কতটি বই আছে?", "collection": COLL + "_restored"})
        ok(st == 200 and r["results"] and "তিন হাজার" in " ".join(r["results"][0]["text"].split()), "search restored collection via API (Bangla)")

        print("share link")
        st, s = call("POST", f"/api/shares/collections/{COLL}", {"password": "secret-pass", "expires_days": 1})
        ok(st == 200 and s["id"], f"create share -> {st}")
        st, info = call("GET", f"/api/shares/{s['id']}/info", admin=False)
        ok(st == 200 and info["password_required"], "share info public, password required")
        q = {"query": "How many solar panels are in stock?"}
        st, _ = call("POST", f"/api/shares/{s['id']}/search", q, admin=False)
        ok(st == 401, f"share search without password -> {st}")
        st, r = call("POST", f"/api/shares/{s['id']}/search", q | {"password": "secret-pass"}, admin=False)
        ok(st == 200 and "420" in r["results"][0]["text"] and "model_version" not in r["results"][0], "share search with password")
        st, _ = call("DELETE", f"/api/shares/{s['id']}")
        st, _ = call("POST", f"/api/shares/{s['id']}/search", q | {"password": "secret-pass"}, admin=False)
        ok(st == 404, f"revoked share -> {st}")

        print("API key")
        st, k = call("POST", "/api/api-keys", {"name": "e2e", "collections": [COLL]})
        ok(st == 200 and k["key"].startswith("dik_"), "create API key")
        hk = {"Authorization": f"Bearer {k['key']}"}
        st, r = call("POST", "/api/v1/search", q, headers=hk, admin=False)
        ok(st == 200 and r["collection"] == COLL and r["results"], "v1 search with key")
        st, _ = call("POST", "/api/v1/search", q | {"collection": COLL + "_restored"}, headers=hk, admin=False)
        ok(st == 403, f"key outside its scope -> {st}")
        st, _ = call("POST", "/api/v1/search", q, headers={"Authorization": "Bearer dik_wrong"}, admin=False)
        ok(st == 401, f"wrong key -> {st}")
        st, keys = call("GET", "/api/api-keys")
        ok(all("key_hash" not in x and "key" not in x for x in keys), "key list never returns secrets")
        call("DELETE", f"/api/api-keys/{k['id']}")
        st, _ = call("POST", "/api/v1/search", q, headers=hk, admin=False)
        ok(st == 401, f"revoked key -> {st}")
        print("external client with scoped keys")
        from rag_client import DocIntel, DocIntelError
        st, wk = call("POST", "/api/api-keys", {"name": "e2e-write", "collections": [COLL], "can_write": True})
        st, rk = call("POST", "/api/api-keys", {"name": "e2e-read", "collections": [COLL]})
        w, r = DocIntel(API, wk["key"]), DocIntel(API, rk["key"])

        def status_of(fn):
            try:
                fn()
                return 200
            except DocIntelError as e:
                return e.status
        ok(status_of(lambda: r.upload(d / "policy.docx", COLL)) == 403, "read-only key cannot upload")
        ok(status_of(lambda: w.upload(d / "policy.docx", "documents")) == 403, "write key cannot upload outside its scope")
        up = w.upload(d / "policy.docx", COLL)
        ids["policy.docx"] = up["document_id"]
        s = w.wait_ready(up["document_id"])
        hits = r.retrieve("What is the daily meal allowance abroad?", top_k=3)["results"]
        ok(s["stage"] == "RAG_READY" and hits and hits[0]["document_id"] == up["document_id"] and "80 dollars" in hits[0]["text"],
           f"write key uploads -> {s['stage']}; read key retrieves it (sim {hits and hits[0]['similarity']})")
        docs = r.documents()["items"]
        ok(docs and all(x["collection"] == COLL for x in docs), f"key lists only its collection ({len(docs)} documents)")
        other = next(iter(x["id"] for x in call("GET", "/api/documents?per_page=200")[1]["items"] if x["collection"] != COLL), None)
        ok(other is None or status_of(lambda: r.document(other)) == 404, "document outside the key's scope -> 404")
        for key in (wk, rk):
            call("DELETE", f"/api/api-keys/{key['id']}")
        st, log = call("GET", "/api/audit")
        acts = {a["action"] for a in log}
        ok({"export.download", "share.created", "share.revoked", "api_key.created", "api_key.revoked",
            "import.collection.completed"} <= acts, "audit log records exports, imports, shares, keys")

        print("cleanup")
        for i in ids.values():
            call("DELETE", f"/api/documents/{i}")
        for c in (COLL, COLL + "_restored"):
            call("DELETE", f"/api/collections/{c}")
        call("DELETE", f"/api/projects/{proj['id']}")
    print("\nPASS" if not fails else "\nFAIL\n- " + "\n- ".join(fails))
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
