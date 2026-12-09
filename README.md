# DocIntel

DocIntel turns documents into verified, RAG-ready data. It takes PDFs, scans, photos and Office files, and runs:

1. extraction, with OCR where needed;
2. cleaning;
3. structure-aware chunking;
4. embedding;
5. storage in Qdrant.

It then checks that every chunk can be retrieved before it marks the document **RAG_READY**.

DocIntel is an ingestion and preparation platform. It does **not** generate answers with an LLM. External RAG applications use its retrieval API to get the chunks and do the answering themselves.

It is accuracy-first:
- No silent loss: every character of the source is either extracted, or reported as missing or uncertain.
- Every chunk traces back to its page and source elements.
- Every stage is recorded.

It reads Bangla and English, including scanned Bangla.

---

## Contents

- [Features](#features)
- [Supported formats](#supported-formats)
- [How it works](#how-it-works)
- [Architecture](#architecture)
- [Quick start](#quick-start)
- [Web app](#web-app)
- [External API for RAG applications](#external-api-for-rag-applications)
- [Export, import and sharing](#export-import-and-sharing)
- [Configuration](#configuration)
- [Command-line extraction](#command-line-extraction)
- [Testing](#testing)
- [Project structure](#project-structure)
- [Models](#models)
- [Security](#security)
- [Limitations](#limitations)

---

## Features

- **Extraction**
  - Native PDF text, with a check that rejects corrupted text layers.
  - OCR for scanned pages and images. OCR retries on a binarized image when confidence is low.
  - Office documents: Word, Excel, PowerPoint and the legacy formats.
  - Text formats.
- **Format detection by content.** The file's bytes decide the format, not its extension. A PDF named `report.bin` is processed as a PDF.
- **Completeness report.** It shows:
  - coverage per page;
  - OCR confidence;
  - uncertain regions;
  - running headers and footers removed;
  - a document profile: digital, scanned, mixed, image, office or text.
- **Structure-aware chunking.**
  - Chunks follow sections, paragraphs, lists and tables.
  - Size and overlap are configurable.
  - Each chunk keeps its pages, section title, language, element IDs and extraction quality.
- **Embedding.** BAAI/bge-m3 (1024 dimensions, multilingual) by default. Any sentence-transformers model can replace it, and a benchmark script compares models.
- **Vector storage.** Qdrant holds the vectors. Every chunk's metadata is mirrored in PostgreSQL.
- **RAG-readiness verification.** Seven checks run before a document is marked ready (see [How it works](#how-it-works)).
- **Automatic pipeline.** Upload starts extraction, then vectorization. Every stage is stored with a timestamp. You can cancel a job, and retry only the stages after the one that failed.
- **Human review.** Uncertain text is excluded from the index until someone reviews it.
- **Web app.** Upload, documents, extraction viewer, search, vector collections, projects, export and share, processing history, settings.
- **External REST API** at `/api/v1` with API keys scoped to collections, rate limiting, OpenAPI docs and a Python client.
- **Export and import.**
  - One document exports to 9 formats.
  - Whole collections export as portable packages, with integrity verification on import.
- **Sharing.** Off by default. When enabled you get revocable share links, API keys and an audit log.

## Supported formats

| Type | Extensions |
|---|---|
| PDF | `pdf` (digital, scanned, or mixed) |
| Images | `png`, `jpg`, `jpeg`, `tif`, `tiff`, `bmp`, `webp` |
| Word | `docx`, `doc` |
| Excel | `xlsx`, `xlsm`, `xls` |
| PowerPoint | `pptx`, `ppt` |
| Text | `txt`, `md`, `markdown`, `csv`, `tsv`, `json`, `xml`, `html`, `htm` |
| Archives | `zip` (each file inside is processed as its own document) |

Legacy `doc`, `xls` and `ppt` files are converted with LibreOffice first.

Audio and video files are recognised but rejected, because they are not supported yet.

## How it works

Each document moves through these stages. All of them are stored in `documents.stage` and `stage_log`.

```
UPLOADED → VALIDATING → CLASSIFYING → EXTRACTING / OCR_PROCESSING → VERIFYING_EXTRACTION
        → PREPROCESSING → NORMALIZING → EXTRACTED
        → CHUNKING → VALIDATING_CHUNKS → EMBEDDING → VECTOR_STORING → VERIFYING_INDEX
        → RAG_READY | NEEDS_REVIEW | PROCESSING_FAILED
```

1. **Validate and classify.**
   - Check the file.
   - Detect the format from its content.
   - Profile the document as digital, scanned, mixed, image, office or text.
2. **Extract.**
   - Read native text where it is trustworthy.
   - OCR everything else with Tesseract 5 (`ben+eng`).
   - Detect page orientation automatically.
   - Retry on a binarized image when page confidence is below 85.
3. **Verify the extraction.**
   - Measure coverage and confidence.
   - Mark low-confidence regions as *uncertain*.
4. **Preprocess and normalize.**
   - Remove running headers and footers.
   - Normalize Unicode.
   - Rebuild sections.
5. **Chunk.**
   - Split by structure, 300 words per chunk by default.
   - Overlap is 40 words by default, made of whole sentences or elements, inside one section only.
   - Uncertain text is excluded.
6. **Validate the chunks.** Every chunk must be non-empty and have a unique ID. Its text must also trace back to extracted elements.
7. **Embed.**
   - Batch the chunks on the GPU, falling back to the CPU if GPU memory runs out.
   - Reject invalid vectors: wrong length, NaN or all zeros.
8. **Store.**
   - Write the vectors and their payloads to Qdrant.
   - Remove stale points.
   - Write chunk rows to PostgreSQL in one transaction.
9. **Verify the index.** Seven checks:
   - the original file exists;
   - the extraction is present;
   - chunk provenance is valid;
   - the chunk rows match the vectors;
   - the embedding model is recorded;
   - every point can be read back by ID;
   - test queries built from the document's own text find it.

The result:
- **RAG_READY:** everything passed.
- **NEEDS_REVIEW:** partial extraction, uncertain content excluded, or failed embeddings.
- **PROCESSING_FAILED:** an error, with its reason.

## Architecture

```
                ┌──────────────────────── Browser (React 19 + Vite + Tailwind) ─────────────────────────┐
                └───────────────────────────────────────────┬──────────────────────────────────────────┘
External RAG app ── /api/v1 (API key) ──┐                    │ /api
                                        ▼                    ▼
                               ┌─────────────────── FastAPI (server/api.py) ──────────────────┐
                               │  v1_api · share_api · transfer · kb (retrieval only)          │
                               └───────┬───────────────────────┬────────────────────┬─────────┘
                                       │ jobs (Redis)          │ metadata           │ search
                                       ▼                       ▼                    ▼
                           Celery worker (tasks.py)       PostgreSQL 16         Qdrant 1.15
                           docintel/ extraction + OCR     documents, jobs,      vectors + payload
                           chunking · bge-m3 embedding    chunks, keys, audit
```

- **API:** FastAPI, served by uvicorn. It also serves the built web app.
- **Worker:** one Celery worker with `--pool=solo`, so a single process owns the GPU model and runs one job at a time.
- **Infrastructure:** PostgreSQL, Redis and Qdrant in Docker (`docker-compose.yml`), listening on 127.0.0.1 only.
- **Storage:** uploaded files and extraction JSON live in `data/`.

## Quick start

Full instructions for Linux, macOS and Windows are in **[setup.md](setup.md)**. Short version for Linux:

```sh
# system: Python 3.14, Node 20+, Docker, tesseract-ocr, libreoffice, fonts-noto-core
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
sh scripts/get_tessdata.sh                  # Bangla + English OCR models
(cd web && npm install && npm run build)    # web app
scripts/run.sh                              # starts Docker infra, worker and API
```

Open **http://127.0.0.1:8000**.

To develop the frontend with hot reload, see [RUN.md](RUN.md).

## Web app

| Page | What it does |
|---|---|
| Upload | Drag and drop files. Live progress per stage. Choose the target collection. |
| Documents | All documents with their stage, status and coverage. |
| Document | Page previews, extraction, completeness report, verification checks, processing log, review editor, export, and the Cancel and Retry buttons. |
| Search | Semantic search over a collection, with page and section for each hit. |
| Vector Collections | Collections, their models and point counts, and the documents in them. |
| Knowledge Base | Projects that group collections. |
| Export & Share | Document and collection exports, imports, share links, API keys and the audit log. |
| Processing History | All jobs, with their steps and timings. |
| Settings | Models, devices, chunking, OCR engine, access and logout. |

## External API for RAG applications

The base path is `/api/v1`. Authenticate with `Authorization: Bearer <api-key>` or a logged-in admin session. Interactive docs are at `/docs`. The full reference is in **[docs/API.md](docs/API.md)**.

| Method | Path | Purpose |
|---|---|---|
| POST | `/documents/upload` | Upload files. Needs a write key. |
| POST | `/documents/{id}/process` | Re-run processing. |
| GET | `/documents` | List the documents the key can see. |
| GET | `/documents/{id}` | Document details. |
| GET | `/documents/{id}/status` | Stage, reason and stage log. |
| GET | `/documents/{id}/extraction` | `structured`, `raw` or `cleaned` text, paginated. |
| GET | `/documents/{id}/chunks` | Chunks with full metadata. |
| GET | `/documents/{id}/vectors` | Stored points, optionally with the vectors. |
| DELETE | `/documents/{id}/vectors` | Remove the document from the index. |
| GET / POST | `/collections` | List or create collections. |
| GET | `/collections/{name}` | Collection details. |
| POST | `/retrieve` | Top-k chunks for a query. `/search` is an alias. |
| GET | `/integration/config` | The embedding model, dimension and distance metric a client needs. |

Each chunk carries these fields: `chunk_id`, `document_id`, `text`, `page_number`, `section_title`, `element_type`, `source_reference`, `language`, `extraction_quality`, `chunking_version`, `embedding_model`.

Python client (standard library only): `scripts/rag_client.py`

```python
from rag_client import DocIntel

di = DocIntel("http://127.0.0.1:8000", api_key="dk_...")
for hit in di.retrieve("parking permit fee", collection="documents", top_k=5)["results"]:
    print(hit["score"], hit["page_number"], hit["text"][:80])
```

An API key sees only its own collections. A document outside its scope returns `404`, so a key can't tell whether the document exists. Only keys created with `can_write` can upload, process or delete.

## Export, import and sharing

- **Document export:** JSON, JSONL, CSV, TXT, Markdown, HTML, DOCX, XLSX and PDF. All formats come from the same reading-order walk, so none of them silently drops content.
- **Collection export:** a package containing the vectors, chunk text, metadata, manifest and checksums. Embeddings are never exported without their text.
  - An export is reported as successful only after its integrity has been verified.
  - Import verifies the checksums. Tampered packages are rejected.
- **Sharing** needs `DOCINTEL_SHARING=1` and an admin token. Share links and API keys can be revoked. Requests are rate-limited. Every share and export is recorded in the audit log.
- **Standalone import into another Qdrant:** `server/import_to_qdrant.py`.

## Configuration

All settings are environment variables with the `DOCINTEL_` prefix.

| Variable | Default | Meaning |
|---|---|---|
| `DOCINTEL_ADMIN_TOKEN` | empty | Requires an admin login for the UI and the API. |
| `DOCINTEL_SHARING` | `0` | `1` enables share links and API keys. Needs an admin token. |
| `DOCINTEL_AUTO_VECTORIZE` | `1` | `0` stops after extraction. |
| `DOCINTEL_DEFAULT_COLLECTION` | `documents` | Target collection for uploads. |
| `DOCINTEL_EMBED_MODEL` | `BAAI/bge-m3` | Any sentence-transformers model. |
| `DOCINTEL_EMBED_DEVICE` | `auto` | Embedding device for the worker: `cuda` or `cpu`. |
| `DOCINTEL_EMBED_QUERY_PREFIX` / `DOCINTEL_EMBED_DOC_PREFIX` | empty | Prefixes for e5-style models. |
| `DOCINTEL_CHUNK_WORDS` / `DOCINTEL_CHUNK_OVERLAP` | `300` / `40` | Chunk size and overlap, in words. |
| `DOCINTEL_PG_DSN` | `postgresql://docintel:docintel@127.0.0.1:5432/docintel` | PostgreSQL connection. |
| `DOCINTEL_REDIS_URL` | `redis://127.0.0.1:6379/0` | Celery broker. |
| `DOCINTEL_QDRANT_URL` | `http://127.0.0.1:6333` | Qdrant. |
| `DOCINTEL_DATA_DIR` | `./data` | Uploaded files and extraction results. |
| `DOCINTEL_TESSDATA` | `models/tessdata` | Folder with the Tesseract language data. |

Example:

```sh
DOCINTEL_ADMIN_TOKEN=change-me DOCINTEL_SHARING=1 scripts/run.sh
```

## Command-line extraction

The extractor also works without the server:

```sh
.venv/bin/python -m docintel file.pdf -o out.json      # full canonical JSON
.venv/bin/python -m docintel *.pdf --report-only       # completeness reports only
```

## Testing

```sh
.venv/bin/python -m pytest -q tests                              # unit and OCR tests
.venv/bin/python scripts/e2e.py                                  # full pipeline on 11 fixtures (stack running)
.venv/bin/python scripts/e2e_export.py http://127.0.0.1:8000     # export, import, share, API keys
.venv/bin/python scripts/bench_embed.py                          # compare embedding models
```

Last verified results:
- **Unit and OCR tests:** 31 passed.
- **End-to-end pipeline:** all 11 fixtures reached RAG_READY with 7/7 checks.
  - The fixtures are digital, scanned and Bangla PDFs, PNG, WEBP, a PDF without its extension, DOCX, XLSX and PPTX.
  - OCR character error rate was 0.000 on the 5 OCR fixtures.
  - Every retrieval found the right chunk at rank 1 (MRR 1.000).
- **Export suite:** passed.

## Project structure

```
docintel/            extraction library (no server dependencies)
  __init__.py        format dispatch, LibreOffice conversion, ZIP handling
  pdf.py             native PDF + OCR, corrupted-text detection, header/footer removal
  ocr.py             Tesseract wrapper: confidence, retry, orientation
  docx_.py xlsx.py pptx_.py text.py    per-format extractors
  model.py           canonical Doc/Element model, completeness report, profile
  chunk.py           structure-aware chunking with overlap
  export.py          JSON/CSV/MD/HTML/DOCX/XLSX/PDF renderers
server/
  api.py             FastAPI app, upload, documents, collections, search
  tasks.py           Celery pipeline: extract, vectorize, verify
  v1_api.py          external /api/v1 for RAG applications
  share_api.py       auth, projects, shares, API keys, audit log
  transfer.py        collection/document export and import
  db.py              PostgreSQL schema, migrations, stages
  embed.py vstore.py kb.py config.py
  import_to_qdrant.py  standalone package importer
web/                 React frontend (src/pages/*)
scripts/             run.sh, get_tessdata.sh, e2e tests, benchmark, rag_client.py
tests/               pytest suite
docs/API.md          external API reference
docker-compose.yml   PostgreSQL, Redis, Qdrant
```

## Models

| Purpose | Model |
|---|---|
| OCR | Tesseract 5, `tessdata_best` `ben` and `eng`, plus `osd` for orientation |
| Embedding | `BAAI/bge-m3`: 1024 dimensions, cosine distance, multilingual, 8192-token context |

In a benchmark of 23 queries, bge-m3 and multilingual-e5-small both scored MRR 1.000. MiniLM scored 0.957. bge-m3 stays the default because 300-word Bangla chunks are longer than e5-small's 512-token limit. See [model.md](model.md).

## Security

- Sharing is disabled by default. Only admins can enable sharing and create keys.
- API keys are scoped to collections. A document outside a key's scope returns `404`.
- Links and keys can be revoked. Requests are rate-limited, and shares and exports are audit-logged.
- Exports and API responses never include database credentials, filesystem paths or server secrets.
- PostgreSQL, Redis and Qdrant listen only on 127.0.0.1. The PostgreSQL password `docintel` is for local use only: change it in `docker-compose.yml` and `DOCINTEL_PG_DSN` before exposing the machine.

## Limitations

- There is no LLM answer generation, by design. Use the retrieval API from your own RAG app.
- Audio and video are not supported yet.
- Handwriting OCR has not been evaluated.
- Tables in scanned pages come out as paragraphs.
- WEBP files have no page preview.
- The rate limiter keeps its counts in memory, per process, and resets on restart.
- There is no time limit for a whole job. Cancelled jobs are not recovered if the worker dies mid-job.
- Only Linux has been tested. The macOS and Windows steps in setup.md are untested.

## Documentation

- [setup.md](setup.md): installation on Linux, macOS and Windows
- [RUN.md](RUN.md): running, hot reload, settings, tests
- [docs/API.md](docs/API.md): external API reference
- [model.md](model.md): models and benchmark
