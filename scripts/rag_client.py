"""Minimal client for the DocIntel integration API (/api/v1). Standard library only: copy it into any RAG app.

    from rag_client import DocIntel
    di = DocIntel("http://127.0.0.1:8000", api_key="dik_...")
    doc = di.upload("report.pdf", collection="documents")      # needs a can_write key (or admin)
    di.wait_ready(doc["document_id"])                           # RAG_READY / NEEDS_REVIEW, raises on failure
    for hit in di.retrieve("How long is the warranty?", collection="documents", top_k=5)["results"]:
        print(hit["filename"], hit["page_number"], hit["similarity"], hit["text"][:200])

Answer generation is the caller's job: pass the retrieved `text` with its `source_reference` to your LLM.
"""
import json
import mimetypes
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path


class DocIntelError(Exception):
    def __init__(self, status: int, detail):
        super().__init__(f"{status}: {detail}")
        self.status, self.detail = status, detail


class DocIntel:
    def __init__(self, base_url: str, api_key: str | None = None, timeout: float = 300):
        self.base, self.key, self.timeout = base_url.rstrip("/") + "/api/v1", api_key, timeout

    def _call(self, method: str, path: str, body=None, data: bytes | None = None, ctype: str | None = None):
        headers = {"Authorization": f"Bearer {self.key}"} if self.key else {}
        if body is not None:
            data, ctype = json.dumps(body).encode(), "application/json"
        if ctype:
            headers["Content-Type"] = ctype
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            raw = e.read().decode(errors="replace")
            try:
                raw = json.loads(raw).get("detail", raw)
            except ValueError:
                pass
            raise DocIntelError(e.code, raw) from None

    # ---- ingestion
    def upload(self, path: str | Path, collection: str | None = None) -> dict:
        path, boundary = Path(path), uuid.uuid4().hex
        parts = b""
        if collection:
            parts += f'--{boundary}\r\nContent-Disposition: form-data; name="collection"\r\n\r\n{collection}\r\n'.encode()
        ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        parts += (f'--{boundary}\r\nContent-Disposition: form-data; name="files"; filename="{path.name}"\r\n'
                  f"Content-Type: {ctype}\r\n\r\n").encode() + path.read_bytes() + f"\r\n--{boundary}--\r\n".encode()
        item = self._call("POST", "/documents/upload", data=parts, ctype=f"multipart/form-data; boundary={boundary}")["items"][0]
        if item.get("error"):
            raise DocIntelError(400, item["error"])
        return item

    def process(self, document_id: str, collection: str | None = None) -> dict:
        return self._call("POST", f"/documents/{document_id}/process" + (f"?collection={collection}" if collection else ""))

    def status(self, document_id: str) -> dict:
        return self._call("GET", f"/documents/{document_id}/status")

    def wait_ready(self, document_id: str, timeout: float = 1800, poll: float = 2) -> dict:
        """Waits for a final stage. RAG_READY and NEEDS_REVIEW are searchable; PROCESSING_FAILED raises."""
        t0 = time.time()
        while time.time() - t0 < timeout:
            s = self.status(document_id)
            busy = any(j["status"] in ("queued", "running") for j in s["jobs"])
            if not busy and s["stage"] in ("RAG_READY", "NEEDS_REVIEW"):
                return s
            if not busy and s["stage"] == "PROCESSING_FAILED":
                raise DocIntelError(422, s["stage_reason"])
            time.sleep(poll)
        raise TimeoutError(document_id)

    # ---- read
    def documents(self, **params) -> dict:
        q = "&".join(f"{k}={v}" for k, v in params.items() if v is not None)
        return self._call("GET", "/documents" + (f"?{q}" if q else ""))

    def document(self, document_id: str) -> dict:
        return self._call("GET", f"/documents/{document_id}")

    def chunks(self, document_id: str, page: int = 1, per_page: int = 100) -> dict:
        return self._call("GET", f"/documents/{document_id}/chunks?page={page}&per_page={per_page}")

    def extraction(self, document_id: str, representation: str = "structured", page: int = 1) -> dict:
        return self._call("GET", f"/documents/{document_id}/extraction?representation={representation}&page={page}")

    def vectors(self, document_id: str, limit: int = 100, offset: str | None = None, with_vectors: bool = False) -> dict:
        q = f"?limit={limit}&with_vectors={str(with_vectors).lower()}" + (f"&offset={offset}" if offset else "")
        return self._call("GET", f"/documents/{document_id}/vectors{q}")

    def delete_vectors(self, document_id: str) -> dict:
        return self._call("DELETE", f"/documents/{document_id}/vectors")

    def collections(self) -> dict:
        return self._call("GET", "/collections")

    def create_collection(self, name: str) -> dict:
        return self._call("POST", "/collections", {"name": name})

    def config(self) -> dict:
        return self._call("GET", "/integration/config")

    # ---- retrieval
    def retrieve(self, query: str, collection: str | None = None, top_k: int = 10, document_ids=None, filters=None,
                 mode: str = "hybrid") -> dict:
        return self._call("POST", "/retrieve", {"query": query, "collection": collection, "top_k": top_k,
                                                "document_ids": document_ids, "filters": filters, "mode": mode})

    def context(self, query: str, collection: str | None = None, top_k: int = 5) -> str:
        """Evidence-grade passages formatted for an LLM prompt, each with its citation."""
        hits = [h for h in self.retrieve(query, collection, top_k)["results"] if h["evidence"]]
        return "\n\n".join(f"[{h['chunk_id']}] ({h['filename']}, page {h['page_number']}, {h['section_title']})\n{h['text']}"
                           for h in hits)


if __name__ == "__main__":
    import sys
    if len(sys.argv) < 3:
        sys.exit("usage: rag_client.py BASE_URL QUERY [API_KEY] [COLLECTION]")
    di = DocIntel(sys.argv[1], sys.argv[3] if len(sys.argv) > 3 else None)
    for h in di.retrieve(sys.argv[2], sys.argv[4] if len(sys.argv) > 4 else None, 5)["results"]:
        print(f"{h['similarity']:.3f}  {h['filename']} p{h['page_number']}  {h['text'][:120]!r}")
