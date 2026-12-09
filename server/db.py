import json

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .config import PG_DSN

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
  id text PRIMARY KEY,               -- docintel content hash: identical uploads dedupe
  filename text NOT NULL,
  format text NOT NULL,
  size bigint NOT NULL,
  parent_id text REFERENCES documents(id) ON DELETE CASCADE,  -- ZIP member -> archive
  extract_status text NOT NULL DEFAULT 'pending',   -- pending|running|complete|complete_ocr|partial|failed
  vector_status text NOT NULL DEFAULT 'none',       -- none|running|stored|failed
  collection text,
  chunk_count int,
  report jsonb,
  vector_report jsonb,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS jobs (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  doc_id text NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  kind text NOT NULL,                -- extract|vectorize
  status text NOT NULL DEFAULT 'queued',  -- queued|running|completed|failed
  steps jsonb NOT NULL,
  error text,
  params jsonb,
  created_at timestamptz NOT NULL DEFAULT now(),
  finished_at timestamptz
);
CREATE INDEX IF NOT EXISTS jobs_doc ON jobs(doc_id, created_at DESC);
CREATE TABLE IF NOT EXISTS collections (
  name text PRIMARY KEY,
  model text NOT NULL,
  dim int NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);
-- User corrections live here; the extraction JSON on disk is never modified.
CREATE TABLE IF NOT EXISTS reviews (
  doc_id text NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  element_id text NOT NULL,
  text text NOT NULL,
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (doc_id, element_id)
);
-- Project knowledge base: a project references collections; documents reach it through their collection.
CREATE TABLE IF NOT EXISTS projects (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  name text NOT NULL UNIQUE,
  description text,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS project_collections (
  project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  collection text NOT NULL REFERENCES collections(name) ON DELETE CASCADE,
  added_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (project_id, collection)
);
-- Exports and imports (background jobs). files: [{name, size, sha256}] verified before status=completed.
CREATE TABLE IF NOT EXISTS transfers (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  kind text NOT NULL,                -- export_document|export_collection|import_collection
  target text NOT NULL,              -- document id or collection name
  params jsonb NOT NULL DEFAULT '{}',
  status text NOT NULL DEFAULT 'queued',  -- queued|running|completed|failed
  detail text,
  error text,
  files jsonb,
  size bigint,
  result jsonb,
  created_at timestamptz NOT NULL DEFAULT now(),
  finished_at timestamptz
);
-- Read-only share links. The id is an unguessable token; password optional (scrypt hash).
CREATE TABLE IF NOT EXISTS shares (
  id text PRIMARY KEY,
  collection text NOT NULL REFERENCES collections(name) ON DELETE CASCADE,
  password_hash text,
  expires_at timestamptz,
  revoked_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(),
  last_used_at timestamptz,
  uses int NOT NULL DEFAULT 0
);
-- API keys: only the SHA-256 of the key is stored; the key is shown once at creation.
CREATE TABLE IF NOT EXISTS api_keys (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  name text NOT NULL,
  prefix text NOT NULL,
  key_hash text NOT NULL UNIQUE,
  collections text[] NOT NULL,
  expires_at timestamptz,
  revoked_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(),
  last_used_at timestamptz,
  uses int NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS audit_log (
  id bigserial PRIMARY KEY,
  at timestamptz NOT NULL DEFAULT now(),
  action text NOT NULL,
  target text,
  detail jsonb,
  ip text
);
-- Final chunks as stored in the vector index (one row per Qdrant point); replaced as a whole on every re-embed.
CREATE TABLE IF NOT EXISTS chunks (
  chunk_id text PRIMARY KEY,
  doc_id text NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  collection text NOT NULL,
  seq int NOT NULL,
  type text NOT NULL,
  text text NOT NULL,
  section text,
  pages int[] NOT NULL DEFAULT '{}',
  lang text,
  status text NOT NULL,
  parent_id text,
  element_ids text[] NOT NULL,
  sources text[] NOT NULL,
  quality jsonb,
  chunking_version text NOT NULL,
  embedding_model text NOT NULL,
  processing_version text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS chunks_doc ON chunks(doc_id, seq);
ALTER TABLE api_keys ADD COLUMN IF NOT EXISTS can_write boolean NOT NULL DEFAULT false;
ALTER TABLE documents ADD COLUMN IF NOT EXISTS uploaded_by_key uuid;  -- lets a scoped key follow its own uploads
-- Migration: explicit pipeline stage per document (UPLOADED ... RAG_READY | NEEDS_REVIEW | PROCESSING_FAILED).
ALTER TABLE documents ADD COLUMN IF NOT EXISTS stage text;
ALTER TABLE documents ADD COLUMN IF NOT EXISTS stage_reason text;
ALTER TABLE documents ADD COLUMN IF NOT EXISTS stage_log jsonb NOT NULL DEFAULT '[]';
UPDATE documents SET stage = CASE
    WHEN extract_status = 'failed' OR vector_status = 'failed' THEN 'PROCESSING_FAILED'
    WHEN vector_status = 'stored' THEN 'NEEDS_REVIEW'
    WHEN vector_status = 'running' THEN 'EMBEDDING'
    WHEN extract_status = 'running' THEN 'EXTRACTING'
    WHEN extract_status = 'pending' THEN 'UPLOADED'
    ELSE 'EXTRACTED' END,
  stage_reason = CASE WHEN vector_status = 'stored'
    THEN 'indexed before RAG-readiness verification existed: run Generate Embeddings again to verify' END
  WHERE stage IS NULL;
"""


def conn():
    return psycopg.connect(PG_DSN, autocommit=True, row_factory=dict_row)


def q(sql, *args):
    with conn() as c:
        # dicts are JSONB; lists stay Postgres arrays (pass Jsonb(list) explicitly for JSON arrays).
        cur = c.execute(sql, [Jsonb(a) if isinstance(a, dict) else a for a in args])
        return cur.fetchall() if cur.description else []


def one(sql, *args):
    rows = q(sql, *args)
    return rows[0] if rows else None


def init():
    with conn() as c:
        c.execute(SCHEMA)


EXTRACT_STEPS = ["File uploaded", "File validation", "Content extraction", "Extraction quality verification",
                 "Content normalization"]
VECTOR_STEPS = ["Intelligent chunking", "Embedding generation", "Vector database storage", "Index verification",
                "Processing completed"]
# EXTRACTED: extraction done, vectorization not requested (auto-vectorize off).
STAGES = ["UPLOADED", "VALIDATING", "CLASSIFYING", "EXTRACTING", "OCR_PROCESSING", "VERIFYING_EXTRACTION",
          "PREPROCESSING", "NORMALIZING", "EXTRACTED", "CHUNKING", "VALIDATING_CHUNKS", "EMBEDDING", "VECTOR_STORING",
          "VERIFYING_INDEX", "RAG_READY", "NEEDS_REVIEW", "PROCESSING_FAILED"]


def store_chunks(doc_id: str, collection: str, chunks: list[dict], model: str, version: str):
    """Replace the document's chunk rows in one transaction: readers never see a mix of old and new chunks."""
    rows = [(c["id"], doc_id, collection, i, c["type"], c["text"], c["section"], c["pages"], c["lang"], c["status"],
             c["parent_id"], c["element_ids"], c["sources"], Jsonb(c.get("quality")), c["chunking_version"], model, version)
            for i, c in enumerate(chunks)]
    with conn() as c, c.transaction():
        c.execute("DELETE FROM chunks WHERE doc_id=%s", (doc_id,))
        with c.cursor() as cur:
            cur.executemany("INSERT INTO chunks (chunk_id, doc_id, collection, seq, type, text, section, pages, lang, status, "
                            "parent_id, element_ids, sources, quality, chunking_version, embedding_model, processing_version) "
                            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)", rows)


def set_stage(doc_id: str, stage: str, reason: str | None = None):
    """Persist the pipeline stage and append it to the document's processing log."""
    assert stage in STAGES, stage
    q("UPDATE documents SET stage=%s, stage_reason=%s, updated_at=now(), "
      "stage_log = stage_log || jsonb_build_array(jsonb_build_object('stage', %s::text, 'reason', %s::text, 'at', now())) "
      "WHERE id=%s", stage, reason, stage, reason, doc_id)


def new_job(doc_id, kind, params=None):
    names = EXTRACT_STEPS if kind == "extract" else VECTOR_STEPS
    steps = [{"name": n, "status": "pending", "detail": None} for n in names]
    if kind == "extract":
        steps[0] |= {"status": "completed"}
    return one("INSERT INTO jobs (doc_id, kind, steps, params) VALUES (%s,%s,%s,%s) RETURNING id",
               doc_id, kind, Jsonb(steps), params or {})["id"]


def step(job_id, idx, status, detail=None):
    """Update one step atomically; the frontend polls this row, so it is the single source of progress."""
    q("UPDATE jobs SET steps = jsonb_set(steps, ARRAY[%s], (steps->%s) || %s), "
      "status = CASE WHEN status='queued' THEN 'running' ELSE status END WHERE id=%s",
      str(idx), idx, {"status": status, "detail": detail}, job_id)


def finish_job(job_id, status, error=None):
    q("UPDATE jobs SET status=%s, error=%s, finished_at=now() WHERE id=%s", status, error, job_id)


def dumps(o):
    return json.dumps(o, ensure_ascii=False, default=str)


def audit(action: str, target: str | None = None, detail: dict | None = None, ip: str | None = None):
    q("INSERT INTO audit_log (action, target, detail, ip) VALUES (%s,%s,%s,%s)", action, target, detail or {}, ip)
