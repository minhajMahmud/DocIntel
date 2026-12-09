#!/bin/sh
# Start infra, Celery worker and API (serves the built UI at http://127.0.0.1:8000).
# Frontend dev with hot reload instead: (cd web && npm run dev) -> http://127.0.0.1:5173
set -e
cd "$(dirname "$0")/.."
docker compose up -d
[ -d web/dist ] || (cd web && npm run build)
# solo pool: one process owns the GPU model; extraction and embedding run one job at a time.
.venv/bin/celery -A server.tasks worker --pool=solo --loglevel=info &
WORKER=$!
trap 'kill $WORKER' EXIT INT TERM
.venv/bin/uvicorn server.api:app --host 127.0.0.1 --port 8000
