# Running DocIntel

All commands run from the project root: `cd /data2/AI_Vector`.

## One-time setup

```sh
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt   # backend deps
sh scripts/get_tessdata.sh                                            # Bangla + English OCR models
(cd web && npm install)                                               # frontend deps
```

Needs Docker (Postgres, Redis, Qdrant), `tesseract`, and LibreOffice (`soffice`) for DOC/XLS/PPT and Office previews.

## Option A: backend + built frontend (one terminal)

```sh
(cd web && npm run build)   # rebuild the UI after frontend changes
scripts/run.sh
```

Open http://127.0.0.1:8000. `run.sh` starts Docker infra, the Celery worker and the API (which serves the built UI).
Stop with Ctrl+C.

## Option B: backend + frontend dev server with hot reload (three terminals)

```sh
# 1. infra
docker compose up -d

# 2. worker (extraction, OCR, embedding)
.venv/bin/celery -A server.tasks worker --pool=solo --loglevel=info

# 3. API
.venv/bin/uvicorn server.api:app --host 127.0.0.1 --port 8000

# 4. frontend (proxies /api to :8000)
cd web && npm run dev
```

Open http://127.0.0.1:5173.

After backend code changes, restart the worker and the API (Ctrl+C, then run again). The frontend reloads by itself.

## Optional settings (environment variables)

| Variable | Default | Effect |
|---|---|---|
| `DOCINTEL_ADMIN_TOKEN` | empty | Set it to require an admin login for the UI and API. |
| `DOCINTEL_SHARING` | `0` | `1` enables share links and API keys (needs `DOCINTEL_ADMIN_TOKEN`). |
| `DOCINTEL_AUTO_VECTORIZE` | `1` | `0` stops after extraction; vectorize manually from the document page. |
| `DOCINTEL_DEFAULT_COLLECTION` | `documents` | Qdrant collection for uploads. |
| `DOCINTEL_EMBED_DEVICE` | `auto` | Worker embedding device (`cuda` if available). |
| `DOCINTEL_CHUNK_WORDS` / `DOCINTEL_CHUNK_OVERLAP` | `300` / `40` | Chunk size and overlap in words. |
| `DOCINTEL_EMBED_MODEL` | `BAAI/bge-m3` | Any sentence-transformers model; see model.md. |

Example: `DOCINTEL_ADMIN_TOKEN=change-me DOCINTEL_SHARING=1 scripts/run.sh`

## Tests

```sh
.venv/bin/python -m pytest -q tests                 # unit + OCR tests
.venv/bin/python scripts/e2e.py                     # full pipeline on 11 fixtures (needs the stack running)
.venv/bin/python scripts/e2e_export.py http://127.0.0.1:8000   # export/import/share/API keys (needs DOCINTEL_SHARING=1 and token)
.venv/bin/python scripts/bench_embed.py                        # compare embedding models (downloads models not cached)
```

With an admin token set, prefix the e2e commands with `DOCINTEL_ADMIN_TOKEN=<token>`.

## External RAG integration

API reference: [docs/API.md](docs/API.md) and http://127.0.0.1:8000/docs. Python client: `scripts/rag_client.py`.
