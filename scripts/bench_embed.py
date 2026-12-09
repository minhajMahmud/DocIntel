"""Embedding model benchmark on the e2e fixtures (English + Bangla, digital + OCR, Office).

Usage: .venv/bin/python scripts/bench_embed.py [model ...] [--device cpu|cuda]
Each fixture plants one fact; a hit is a chunk of that document containing the fact. Reports Recall@1/@3, MRR,
encode speed, dimension and parameter count. Small (11 queries): use it to compare models, not as an absolute score.
"""
import sys
import tempfile
import time
from pathlib import Path

sys.path[:0] = [str(Path(__file__).parent), str(Path(__file__).parent.parent)]
import e2e  # noqa: E402

import numpy as np  # noqa: E402
from sentence_transformers import SentenceTransformer  # noqa: E402

import docintel  # noqa: E402
from docintel.chunk import chunk  # noqa: E402

# Models whose model card requires instruction prefixes (server: DOCINTEL_EMBED_QUERY_PREFIX / _DOC_PREFIX).
PREFIX = {"intfloat/multilingual-e5-small": ("query: ", "passage: "),
          "intfloat/multilingual-e5-base": ("query: ", "passage: ")}


# Harder queries on the same documents: paraphrases, cross-lingual (EN<->BN) and table cells.
EXTRA = [("Which pillar of the bridge has rust?", "scanned.pdf", "north pillar"),
         ("When does customer support work?", "digital.pdf", "Sunday to Thursday"),
         ("Is flood damage covered?", "digital.pdf", "flooding"),
         ("How many books are in the school library?", "bangla.pdf", "তিন হাজার"),
         ("How many villages are on the Padma riverbank?", "bangla_scan.pdf", "বারোটি গ্রাম"),
         ("Which hospital department closes on Monday?", "bangla_notice.png", "সোমবার"),
         ("বিদ্যালয়ে কতজন শিক্ষার্থী পড়ে?", "bangla.pdf", "পাঁচশত"),
         ("সিনিয়র কর্মীদের হোটেলের সীমা কত?", "policy.docx", "150 dollars"),
         ("Where is the battery stock kept?", "inventory.xlsx", "Khulna"),
         ("Who works as a driver?", "inventory.xlsx", "Rahim"),
         ("When does field work begin?", "kickoff.pptx", "January"),
         ("After what time must visitors use the east lot?", "parking.webp", "six in the evening")]


def corpus():
    from server.tasks import detect_format
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        fx = e2e.build(d)
        chunks = []
        for name in fx:
            path = d / name
            fmt = detect_format(path, path.suffix.lstrip("."))  # as the server does: bytes, not the name
            if path.suffix.lstrip(".") != fmt:
                path = path.rename(path.with_suffix("." + fmt))
            data = docintel.extract(str(path)).to_dict()
            data["document"]["file"] = name
            chunks += [c | {"file": name} for c in chunk(data)["chunks"]]
    return fx, chunks


def load(name: str, device: str) -> SentenceTransformer:
    if name == "BAAI/bge-m3":
        from server.embed import _snapshot  # offline cache path (no refs/main)
        return SentenceTransformer(_snapshot(), device=device)
    return SentenceTransformer(name, device=device)


def bench(name: str, device: str, fx: dict, chunks: list) -> dict:
    t0 = time.time()
    m = load(name, device)
    load_s = time.time() - t0
    qp, dp = PREFIX.get(name, ("", ""))
    t0 = time.time()
    docs = m.encode([dp + c["embed_text"] for c in chunks], batch_size=16, normalize_embeddings=True)
    enc_s = time.time() - t0
    kw = {"prompt_name": "query"} if not qp and "query" in (m.prompts or {}) else {}
    ranks = []
    queries = [(q, f, n) for f, (q, _p, n) in fx.items()] + EXTRA
    for query, name_, needle in queries:
        q = m.encode([qp + query], normalize_embeddings=True, **kw)[0]
        order = np.argsort(-(docs @ q))
        rel = [i for i in order if chunks[i]["file"] == name_ and needle in " ".join(chunks[i]["text"].split())]
        ranks.append(int(np.where(order == rel[0])[0][0]) + 1 if rel else None)
    n = len(ranks)
    return {"model": name, "dim": docs.shape[1], "params_m": round(sum(p.numel() for p in m.parameters()) / 1e6),
            "recall@1": sum(r == 1 for r in ranks) / n, "recall@3": sum(bool(r) and r <= 3 for r in ranks) / n,
            "mrr": round(sum(1 / r for r in ranks if r) / n, 3), "chunks_per_s": round(len(chunks) / enc_s, 1),
            "load_s": round(load_s, 1), "ranks": {q: r for (q, _f, _n), r in zip(queries, ranks)}}


def main():
    args = sys.argv[1:]
    device = "cpu"
    if "--device" in args:
        device = args[args.index("--device") + 1]
        args = [a for a in args if a not in ("--device", device)]
    models = args or ["BAAI/bge-m3", "intfloat/multilingual-e5-small", "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"]
    fx, chunks = corpus()
    print(f"{len(chunks)} chunks from {len(fx)} documents, {len(fx) + len(EXTRA)} queries, device {device}\n")
    print(f"{'model':62} {'dim':>5} {'params':>7} {'R@1':>5} {'R@3':>5} {'MRR':>6} {'chunks/s':>9}")
    for name in models:
        try:
            r = bench(name, device, fx, chunks)
        except Exception as e:
            print(f"{name:62} failed: {e}")
            continue
        print(f"{name:62} {r['dim']:>5} {r['params_m']:>6}M {r['recall@1']:>5.2f} {r['recall@3']:>5.2f} "
              f"{r['mrr']:>6.3f} {r['chunks_per_s']:>9}")
        misses = {k: v for k, v in r["ranks"].items() if v != 1}
        if misses:
            print(f"{'':62} not rank 1: {misses}")


if __name__ == "__main__":
    main()
