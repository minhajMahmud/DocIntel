"""All settings come from env vars (DOCINTEL_*) with local-dev defaults matching docker-compose.yml."""
import os
from pathlib import Path


def env(key, default):
    return os.environ.get(f"DOCINTEL_{key}", default)


ROOT = Path(__file__).resolve().parent.parent
DATA = Path(env("DATA_DIR", ROOT / "data"))
PG_DSN = env("PG_DSN", "postgresql://docintel:docintel@127.0.0.1:5432/docintel")
REDIS_URL = env("REDIS_URL", "redis://127.0.0.1:6379/0")
QDRANT_URL = env("QDRANT_URL", "http://127.0.0.1:6333")

# bge-m3: multilingual (Bangla + English), 1024-d, 8k context, already in the local HF cache.
# Qwen3-Embedding-0.6B works too: set DOCINTEL_EMBED_MODEL=Qwen/Qwen3-Embedding-0.6B.
EMBED_MODEL = env("EMBED_MODEL", "BAAI/bge-m3")
EMBED_BATCH = int(env("EMBED_BATCH", 16))
# Models whose card requires instruction prefixes (e.g. multilingual-e5: "query: " / "passage: "); bge-m3 needs none.
EMBED_QUERY_PREFIX = env("EMBED_QUERY_PREFIX", "")
EMBED_DOC_PREFIX = env("EMBED_DOC_PREFIX", "")
EMBED_DEVICE = env("EMBED_DEVICE", "auto")  # worker: auto = cuda if available
QUERY_DEVICE = env("QUERY_DEVICE", "cpu")  # API process: keeps the 4 GB GPU for the worker
DEFAULT_COLLECTION = env("DEFAULT_COLLECTION", "documents")

MAX_UPLOAD_MB = int(env("MAX_UPLOAD_MB", 200))
# verified_only: uncertain/failed elements are never embedded. user_choice: the user may opt in per document.
VECTOR_POLICY = env("VECTOR_POLICY", "user_choice")
# Upload runs the whole pipeline (extract -> chunk -> embed -> store -> verify). 0: stop after extraction.
AUTO_VECTORIZE = env("AUTO_VECTORIZE", "1") == "1"
CHUNK_WORDS = int(env("CHUNK_WORDS", 300))  # max words per chunk
CHUNK_OVERLAP = int(env("CHUNK_OVERLAP", 40))  # words carried over when a section is split by size
PIPELINE_VERSION = "docintel-4"  # stored on every vector; bump when extraction/preprocessing output changes
MIN_SIMILARITY = float(env("MIN_SIMILARITY", 0.45))  # below this a hit is not treated as evidence

# Access control. With ADMIN_TOKEN set, every management endpoint needs it (cookie via /api/auth/login, or Bearer).
# Sharing (links, API keys) stays off unless SHARING=1 AND an admin token is set: shared data must never sit next to
# an unauthenticated management API.
ADMIN_TOKEN = env("ADMIN_TOKEN", "")
SHARING = env("SHARING", "0") == "1" and bool(ADMIN_TOKEN)
RATE_LIMIT = int(env("RATE_LIMIT", 60))  # requests per minute per share link / API key / client IP
