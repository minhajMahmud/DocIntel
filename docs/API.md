# DocIntel integration API (v1)

DocIntel ingests documents and returns verified, RAG-ready chunks. It does not generate answers: your RAG
application retrieves chunks here and sends them, with their source references, to its own LLM.

Interactive reference (OpenAPI): `http://<host>:8000/docs`. Python client: `scripts/rag_client.py` (standard library only).

## Authentication

| Mode | How | Access |
|---|---|---|
| Local single-user (no `DOCINTEL_ADMIN_TOKEN`) | none | everything; bind to 127.0.0.1 only |
| Admin | `Authorization: Bearer <DOCINTEL_ADMIN_TOKEN>` | everything |
| API key | `Authorization: Bearer dik_...` or `X-API-Key: dik_...` | only the key's collections; `can_write` keys may also upload, process and delete vectors |

Create keys in the UI (Export & Share, then API keys). Keys need `DOCINTEL_ADMIN_TOKEN` and `DOCINTEL_SHARING=1`.
A key is shown once; only its SHA-256 is stored. Each key is rate-limited (`DOCINTEL_RATE_LIMIT` requests per minute).

Errors are JSON `{"detail": "..."}` with the HTTP status: 400 invalid input, 401 bad or missing key,
403 outside the key's scope or read-only key, 404 not found (also for documents outside the key's scope),
409 conflict, 429 rate limit.

## Document lifecycle

Upload, then poll `/status` until `stage` is final:

`UPLOADED → VALIDATING → CLASSIFYING → EXTRACTING | OCR_PROCESSING → VERIFYING_EXTRACTION → PREPROCESSING → NORMALIZING
→ CHUNKING → VALIDATING_CHUNKS → EMBEDDING → VECTOR_STORING → VERIFYING_INDEX → RAG_READY | NEEDS_REVIEW | PROCESSING_FAILED`

- `RAG_READY`: every index check passed against the live vector store (counts, read-back, test retrieval).
- `NEEDS_REVIEW`: indexed and searchable, but extraction was partial or uncertain content was left out; see `stage_reason`.
- `PROCESSING_FAILED`: see `stage_reason`; `POST /documents/{id}/process` resumes from the failed stage.

## Endpoints (prefix `/api/v1`)

| Method | Path | Purpose |
|---|---|---|
| POST | `/documents/upload` | multipart `files` (one or more) + optional `collection`; write access |
| POST | `/documents/{id}/process` | run what is still needed (reuses a good extraction); `?collection=` to move; write access |
| GET | `/documents` | `?collection=&stage=&page=&per_page=` |
| GET | `/documents/{id}` | metadata, profile (digital/scanned/image/office, languages), warnings |
| GET | `/documents/{id}/status` | stage, reason, jobs with steps, stage log, verification results |
| GET | `/documents/{id}/extraction` | `?representation=structured|raw|cleaned&page=&per_page=` |
| GET | `/documents/{id}/chunks` | final chunks (schema below), paginated |
| GET | `/documents/{id}/vectors` | stored points; `?limit=&offset=&with_vectors=true` |
| DELETE | `/documents/{id}/vectors` | remove the document from its collection; write access |
| GET | `/collections` | collections with model, dim, distance, vector and document counts |
| POST | `/collections` | `{"name": "..."}`; write access within scope |
| GET | `/collections/{name}` | one collection |
| POST | `/retrieve` | retrieval (below) |
| POST | `/search` | alias of `/retrieve` |
| GET | `/integration/config` | embedding model, dim, chunking config, versions, stages, your scope |

### Retrieve

Request:

```json
{"query": "How long is the warranty?", "collection": "documents", "top_k": 5,
 "document_ids": ["e44b8d271224cf8c"], "filters": {"type": "text", "lang": "en", "page_from": 1, "page_to": 10},
 "mode": "hybrid"}
```

`collection` may be omitted when the key covers one collection. `mode`: `hybrid` (dense + BM25, RRF), `dense`, `sparse`.

Response `results[]`:

```json
{"chunk_id": "e44b8d271224cf8c:c1", "document_id": "e44b8d271224cf8c", "filename": "manual.pdf",
 "text": "Every pump carries a warranty of 36 months ...", "score": 0.5, "similarity": 0.736, "keyword_score": 3.1,
 "evidence": true, "page_number": 2, "pages": [2], "section_title": "Warranty Terms", "element_type": "text",
 "source_reference": "manual.pdf#page=2", "source_references": ["manual.pdf#page=2"],
 "parent_chunk_id": "e44b8d271224cf8c:p1", "extraction_status": "verified", "embedding_model": "BAAI/bge-m3@5617a9f61b02"}
```

`evidence` is true when `similarity >= min_similarity` (0.45 by default). Treat other hits as weak matches.

### Chunk schema (`/documents/{id}/chunks`)

`chunk_id, document_id, collection, text, parent_chunk_id, page_number, pages, section_title, element_type,
source_reference, source_references, language, extraction_quality {status, methods, ocr_conf_min, reviewed},
chunking_version, embedding_model, processing_version`

## Python example (external RAG application)

```python
import sys; sys.path.insert(0, "scripts")
from rag_client import DocIntel

di = DocIntel("http://127.0.0.1:8000", api_key="dik_...")
doc = di.upload("contract.pdf", collection="legal")     # can_write key
di.wait_ready(doc["document_id"])                       # raises if PROCESSING_FAILED

hits = di.retrieve("What is the termination notice period?", collection="legal", top_k=5)["results"]
context = "\n\n".join(f"[{h['source_reference']}] {h['text']}" for h in hits if h["evidence"])
# prompt = f"Answer only from these passages and cite them:\n{context}\n\nQuestion: ..."  -> your LLM
```

Command line: `python scripts/rag_client.py http://127.0.0.1:8000 "warranty period" dik_... documents`

## Changing the embedding model

Set `DOCINTEL_EMBED_MODEL` (any sentence-transformers model) and, if its card requires instruction prefixes,
`DOCINTEL_EMBED_QUERY_PREFIX` / `DOCINTEL_EMBED_DOC_PREFIX` (multilingual-e5: `"query: "` / `"passage: "`).
Use a new collection: a collection is fixed to one dimension, and storing a different model into it is refused.
Re-embed documents with `POST /documents/{id}/process?collection=<new>`. Compare models first with
`scripts/bench_embed.py`.
