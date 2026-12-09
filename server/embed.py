"""Dense (sentence-transformers) + sparse (hashed BM25-style term weights, IDF applied by Qdrant) encoders."""
import os
import re
import unicodedata
import zlib
from collections import Counter
from functools import lru_cache
from pathlib import Path

from .config import EMBED_DOC_PREFIX, EMBED_MODEL, EMBED_QUERY_PREFIX

# Whole Bengali block is a word char: Python's \w would split words at vowel signs (category Mc/Mn).
_TOKEN = re.compile(r"[\wঀ-৿]+")
K1 = 1.2


def tokens(text: str) -> list[str]:
    return [t for t in _TOKEN.findall(unicodedata.normalize("NFC", text).lower()) if t != "_"]


def sparse(text: str, query: bool = False) -> dict:
    tf = Counter(zlib.crc32(t.encode()) for t in tokens(text))
    # shortcut: no document-length normalisation (BM25 b=0); add avgdl tracking if long chunks dominate keyword hits.
    vals = {i: 1.0 if query else n * (K1 + 1) / (n + K1) for i, n in tf.items()}
    return {"indices": list(vals), "values": list(vals.values())}


def _snapshot() -> str | None:
    """Local HF snapshot dir for EMBED_MODEL. Loading by path works offline even when refs/main is absent."""
    from huggingface_hub.constants import HF_HUB_CACHE
    if os.path.isdir(EMBED_MODEL):
        return EMBED_MODEL
    snaps = Path(HF_HUB_CACHE) / f"models--{EMBED_MODEL.replace('/', '--')}" / "snapshots"
    found = sorted((p for p in snaps.glob("*") if (p / "modules.json").exists()), key=lambda p: p.stat().st_mtime)
    return str(found[-1]) if found else None


@lru_cache(maxsize=2)
def model(device: str):
    import torch
    from sentence_transformers import SentenceTransformer
    dev = ("cuda" if torch.cuda.is_available() else "cpu") if device == "auto" else device
    kw = {"model_kwargs": {"torch_dtype": torch.float16}} if dev == "cuda" else {}
    # Not cached yet: download once by repo id.
    return SentenceTransformer(_snapshot() or EMBED_MODEL, device=dev, **kw)


def version() -> str:
    """Model name + HF snapshot revision, stored on every vector so re-embedding needs are detectable."""
    snap = _snapshot()
    return f"{EMBED_MODEL}@{os.path.basename(snap)[:12]}" if snap and snap != EMBED_MODEL else EMBED_MODEL


def dim(device: str) -> int:
    return model(device).get_embedding_dimension()


def encode(texts: list[str], device: str, batch: int, query: bool = False) -> list[list[float]]:
    m = model(device)
    prefix = EMBED_QUERY_PREFIX if query else EMBED_DOC_PREFIX
    if prefix:
        texts = [prefix + t for t in texts]
    kw = {"prompt_name": "query"} if query and not prefix and "query" in (m.prompts or {}) else {}
    return m.encode(texts, batch_size=batch, normalize_embeddings=True, convert_to_numpy=True, **kw).tolist()
