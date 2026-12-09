"""Celery worker: extraction and vectorization jobs. Progress is written to the jobs table step by step."""
import json
import math
import shutil
import time
import zipfile
from pathlib import Path

from celery import Celery
from celery.signals import worker_ready

import docintel
from docintel.chunk import chunk
from docintel.model import normalize, text_issues

from . import db, embed, vstore
from .config import (AUTO_VECTORIZE, CHUNK_OVERLAP, CHUNK_WORDS, DATA, DEFAULT_COLLECTION, EMBED_BATCH, EMBED_DEVICE,
                     MAX_UPLOAD_MB, PIPELINE_VERSION, REDIS_URL)

app = Celery("docintel", broker=REDIS_URL)
app.conf.update(task_acks_late=True, worker_prefetch_multiplier=1, task_reject_on_worker_lost=True)



@worker_ready.connect
def _recover(**_):
    """Jobs left 'running' by a killed worker would show progress forever: mark them failed so they can be retried.
    shortcut: assumes a single worker (solo pool); with several workers, track worker ids per job instead."""
    for j in db.q("UPDATE jobs SET status='failed', error='interrupted: the worker stopped mid-job; run it again', "
                  "finished_at=now() WHERE status='running' RETURNING doc_id, kind"):
        col = "extract_status" if j["kind"] == "extract" else "vector_status"
        db.q(f"UPDATE documents SET {col}='failed', updated_at=now() WHERE id=%s AND {col}='running'", j["doc_id"])
        db.set_stage(j["doc_id"], "PROCESSING_FAILED", f"{j['kind']} interrupted: the worker stopped mid-job; run it again")
    db.q("UPDATE transfers SET status='failed', error='interrupted: the worker stopped mid-job; run it again', "
         "finished_at=now() WHERE status='running'")


class Cancelled(BaseException):
    """BaseException on purpose: extractors catch Exception per page, and a cancel must not become a page error."""


def _check(job_id):
    if db.one("SELECT 1 FROM jobs WHERE id=%s AND status='cancelled'", job_id):
        raise Cancelled()


def _cancelled(job_id, doc_id, kind):
    col = "extract_status" if kind == "extract" else "vector_status"
    db.q(f"UPDATE documents SET {col}='failed', updated_at=now() WHERE id=%s", doc_id)
    db.q("UPDATE jobs SET finished_at=now(), error='cancelled by user' WHERE id=%s", job_id)
    db.set_stage(doc_id, "PROCESSING_FAILED", f"{kind} cancelled by user")


def _claim(job_id) -> bool:
    """False for a stale redelivery of a job that already finished or was failed by _recover."""
    return bool(db.q("UPDATE jobs SET status='running' WHERE id=%s AND status='queued' RETURNING id", job_id))


OFFICE = {"docx", "doc", "xlsx", "xls", "pptx", "ppt"}
MAGIC = {
    "pdf": lambda b: b"%PDF" in b[:1024],
    "png": lambda b: b.startswith(b"\x89PNG"),
    "jpg": lambda b: b.startswith(b"\xff\xd8\xff"), "jpeg": lambda b: b.startswith(b"\xff\xd8\xff"),
    "tif": lambda b: b[:4] in (b"II*\x00", b"MM\x00*"), "tiff": lambda b: b[:4] in (b"II*\x00", b"MM\x00*"),
    "bmp": lambda b: b.startswith(b"BM"),
    "webp": lambda b: b[:4] == b"RIFF" and b[8:12] == b"WEBP",
    "doc": lambda b: b.startswith(b"\xd0\xcf\x11\xe0"), "xls": lambda b: b.startswith(b"\xd0\xcf\x11\xe0"),
    "ppt": lambda b: b.startswith(b"\xd0\xcf\x11\xe0"),
}
OOXML = {"docx": "word/", "xlsx": "xl/", "xlsm": "xl/", "pptx": "ppt/"}
TEXT = {"txt", "md", "markdown", "csv", "tsv", "json", "xml", "html", "htm"}
SAME = {"jpeg": "jpg", "tiff": "tif", "xlsm": "xlsx", "htm": "html", "markdown": "md", "tsv": "csv"}


def sniff(path: Path) -> str | None:
    """Format from the file's bytes, not its name. None when the bytes don't decide it (OLE Office, plain text)."""
    head = path.read_bytes()[:8192] if path.stat().st_size else b""
    for fmt in ("pdf", "png", "jpg", "tif", "bmp", "webp"):
        if MAGIC[fmt](head):
            return fmt
    if head.startswith(b"PK\x03\x04"):
        try:
            with zipfile.ZipFile(path) as z:
                names = z.namelist()
        except zipfile.BadZipFile:
            return None
        if "[Content_Types].xml" in names:
            for fmt, prefix in (("docx", "word/"), ("xlsx", "xl/"), ("pptx", "ppt/")):
                if any(n.startswith(prefix) for n in names):
                    return fmt
        return "zip"
    return None


def detect_format(path: Path, ext: str) -> str:
    """The extension unless the content proves another format (e.g. a PDF saved as .bin or a JPEG named .png)."""
    found = sniff(path)
    if found and SAME.get(found, found) != SAME.get(ext, ext) and not (found == "zip" and ext in OOXML):
        return found
    return ext


def doc_dir(doc_id: str) -> Path:
    return DATA / "docs" / doc_id


def original(doc_id: str) -> Path:
    f = next(doc_dir(doc_id).glob("original.*"), None)
    if f is None:  # e.g. documents registered by a collection import
        raise FileNotFoundError(f"original file of document {doc_id} is not stored on this server")
    return f


def validate(path: Path, fmt: str) -> str:
    """Returns a human-readable detail; raises ValueError with the reason when the file is not what it claims."""
    size = path.stat().st_size
    if size == 0:
        raise ValueError("file is empty")
    if size > MAX_UPLOAD_MB * 2**20:
        raise ValueError(f"file is {size / 2**20:.1f} MB, limit is {MAX_UPLOAD_MB} MB")
    head = path.read_bytes()[:8192]
    if fmt in MAGIC and not MAGIC[fmt](head):
        raise ValueError(f"content does not look like .{fmt} (file signature mismatch)")
    if fmt in OOXML:
        try:
            with zipfile.ZipFile(path) as z:
                names = z.namelist()
        except zipfile.BadZipFile:
            raise ValueError(f".{fmt} must be a ZIP-based Office file; this one is not a valid ZIP")
        if "[Content_Types].xml" not in names or not any(n.startswith(OOXML[fmt]) for n in names):
            raise ValueError(f"ZIP is not a .{fmt} document")
    if fmt in TEXT and b"\x00" in head and not head.startswith((b"\xff\xfe", b"\xfe\xff")):
        raise ValueError("binary content in a text-format file")
    if fmt not in MAGIC and fmt not in OOXML and fmt not in TEXT:
        raise ValueError(f"unsupported format .{fmt}")
    return f".{fmt}, {size / 1024:.1f} KB, signature OK"


@app.task(name="extract")
def extract_task(job_id: str, doc_id: str):
    if not _claim(job_id):
        return
    db.q("UPDATE documents SET extract_status='running', updated_at=now() WHERE id=%s", doc_id)
    i = 1
    try:
        db.set_stage(doc_id, "VALIDATING")
        path = original(doc_id)
        fmt = path.suffix[1:].lower()
        db.step(job_id, 1, "processing")
        db.step(job_id, 1, "completed", validate(path, fmt))
        i = 2
        db.set_stage(doc_id, "CLASSIFYING")
        db.set_stage(doc_id, "OCR_PROCESSING" if _needs_ocr(path, fmt) else "EXTRACTING")
        db.step(job_id, 2, "processing")
        t0 = time.time()
        d = docintel.extract(str(path), progress=lambda i, n: (_check(job_id), n > 1 and db.step(job_id, 2, "processing", f"page {i}/{n}")))
        _check(job_id)
        data = d.to_dict()
        data["document"]["file"] = db.one("SELECT filename FROM documents WHERE id=%s", doc_id)["filename"]
        rep = data["report"]
        rep["file"] = data["document"]["file"]
        (doc_dir(doc_id) / "extraction.json").write_text(db.dumps(data))
        if rep["status"] == "failed":
            raise RuntimeError("; ".join(f"{u['unit']}: {u['error']}" for u in rep["units_failed"]) or "extraction failed")
        db.step(job_id, 2, "completed", f"{len(data['elements'])} elements from {rep['units_total']} "
                                        f"page/slide/sheet units in {time.time() - t0:.1f}s")
        i = 3
        db.set_stage(doc_id, "VERIFYING_EXTRACTION")
        db.step(job_id, 3, "processing")
        ocr_pages = len(rep["ocr"]["units"])
        detail = (f"status {rep['status']}, coverage {rep['coverage'] if rep['coverage'] is not None else 'n/a'}, "
                  f"confidence {rep['confidence']}, {len(rep['warnings'])} warnings, {len(rep['missing'])} missing"
                  + (f", {ocr_pages} OCR pages" if ocr_pages else ""))
        db.step(job_id, 3, "completed", detail)
        i = 4
        db.set_stage(doc_id, "PREPROCESSING")
        if not any(e["norm"] for e in data["elements"]):
            raise RuntimeError("extraction produced no text")
        db.set_stage(doc_id, "NORMALIZING")
        changed = sum(e["text"].strip() != e["norm"] for e in data["elements"])
        uncertain = sum(e["status"] != "extracted" for e in data["elements"])
        db.step(job_id, 4, "completed", f"NFC + whitespace only; {changed} elements normalized, "
                                        f"{uncertain} flagged uncertain (original text kept)")
        if fmt in OFFICE:
            _preview_pdf(doc_id, path)
        db.q("UPDATE documents SET extract_status=%s, report=%s, updated_at=now() WHERE id=%s", rep["status"], rep, doc_id)
        vjob = _queue_vectorize(job_id, doc_id)  # job row exists before extract finishes: pollers never see a gap
        db.finish_job(job_id, "completed")
    except Exception as e:
        db.step(job_id, i, "failed", str(e))
        db.q("UPDATE documents SET extract_status='failed', updated_at=now() WHERE id=%s", doc_id)
        db.finish_job(job_id, "failed", f"{db.EXTRACT_STEPS[i]}: {e}")
        db.set_stage(doc_id, "PROCESSING_FAILED", f"{db.EXTRACT_STEPS[i]}: {e}")
        return
    except Cancelled:
        db.step(job_id, i, "failed", "cancelled by user")
        _cancelled(job_id, doc_id, "extract")
        return
    if vjob:
        vectorize_task.delay(*vjob)


def _queue_vectorize(job_id: str, doc_id: str) -> tuple | None:
    if not AUTO_VECTORIZE:
        db.set_stage(doc_id, "EXTRACTED", "automatic vectorization is off (DOCINTEL_AUTO_VECTORIZE=0)")
        return None
    params = db.one("SELECT params FROM jobs WHERE id=%s", job_id)["params"] or {}
    coll = params.get("collection") or db.one("SELECT collection FROM documents WHERE id=%s", doc_id)["collection"] \
        or DEFAULT_COLLECTION
    db.set_stage(doc_id, "EXTRACTED", f"queued for vectorization into {coll!r}")
    vjob = db.new_job(doc_id, "vectorize", {"collection": coll, "allow_uncertain": False, "auto": True})
    return str(vjob), doc_id, coll, False


def _needs_ocr(path: Path, fmt: str) -> bool:
    """Classification before extraction, only to report the right stage; extraction decides per page itself."""
    if fmt in ("png", "jpg", "jpeg", "tif", "tiff", "bmp", "webp"):
        return True
    if fmt != "pdf":
        return False
    from docintel.pdf import _needs_ocr as page_needs_ocr
    import pymupdf
    try:
        with pymupdf.open(path) as d:
            return any(page_needs_ocr(p) for p in d)
    except Exception:
        return False  # extraction reports the real error


def _preview_pdf(doc_id, path):
    """Office files get a PDF rendering for the side-by-side preview; extraction never depends on it."""
    out = doc_dir(doc_id) / "preview.pdf"
    try:
        tmp = doc_dir(doc_id) / "tmp"
        tmp.mkdir(exist_ok=True)
        shutil.move(docintel.convert(str(path), "pdf", str(tmp)), out)
    except Exception as e:
        (doc_dir(doc_id) / "preview.err").write_text(str(e))
    finally:
        shutil.rmtree(doc_dir(doc_id) / "tmp", ignore_errors=True)


def reviewed(doc_id: str) -> dict:
    """Extraction with user corrections overlaid. The file on disk stays the immutable original."""
    data = json.loads((doc_dir(doc_id) / "extraction.json").read_text())
    fixes = {r["element_id"]: r["text"] for r in db.q("SELECT element_id, text FROM reviews WHERE doc_id=%s", doc_id)}
    for e in data["elements"]:
        if e["id"] in fixes:
            e["attrs"] = e["attrs"] | {"original_text": e["text"], "reviewed": True}
            e["text"], e["norm"] = fixes[e["id"]], normalize(fixes[e["id"]])
            e["issues"] = text_issues(e["text"])
            e["status"] = "extracted"  # a human verified it
    return data


@app.task(name="vectorize")
def vectorize_task(job_id: str, doc_id: str, collection: str, allow_uncertain: bool):
    if not _claim(job_id):
        return
    t0 = time.time()
    i = 0
    db.q("UPDATE documents SET vector_status='running', updated_at=now() WHERE id=%s", doc_id)
    try:
        db.set_stage(doc_id, "CHUNKING")
        db.step(job_id, 0, "processing")
        data = reviewed(doc_id)
        res = chunk(data, allow_uncertain=allow_uncertain, max_words=CHUNK_WORDS, overlap=CHUNK_OVERLAP)
        chunks = res["chunks"]
        (doc_dir(doc_id) / "chunks.json").write_text(db.dumps(res))
        st = res["stats"]
        db.step(job_id, 0, "completed", f"{len(chunks)} chunks, {len(res['parents'])} parent sections; excluded "
                                        f"{st['excluded_uncertain']} uncertain, {st['excluded_failed']} failed, {st['superseded']} replaced by OCR, "
                                        f"{st['noise']} noise, {st['duplicates']} duplicate")
        if not chunks:
            raise RuntimeError("no chunks to embed (all content empty, failed or excluded as uncertain)")
        db.set_stage(doc_id, "VALIDATING_CHUNKS")
        bad = validate_chunks(doc_id, data, chunks)
        if bad:
            raise RuntimeError(f"{len(bad)} invalid chunks: {bad[:3]}")
        _check(job_id)

        i = 1
        db.set_stage(doc_id, "EMBEDDING")
        db.step(job_id, 1, "processing", "loading model")
        version = embed.version()
        dim = embed.dim(EMBED_DEVICE)
        vectors, failed, device = {}, [], EMBED_DEVICE
        batches = [chunks[k:k + EMBED_BATCH] for k in range(0, len(chunks), EMBED_BATCH)]
        for bi, b in enumerate(batches, 1):
            _check(job_id)  # last cancel point: storing below is never interrupted halfway
            db.step(job_id, 1, "processing", f"batch {bi}/{len(batches)}" + (" (CPU fallback)" if device != EMBED_DEVICE else ""))
            try:
                got = embed.encode([c["embed_text"] for c in b], device, EMBED_BATCH)
            except Exception as e:
                if "out of memory" in str(e).lower() and device != "cpu":
                    device = "cpu"  # 4 GB GPUs run out on long batches: finish the document on the CPU
                got = []
                for c in b:  # isolate the bad chunk instead of losing the batch
                    try:
                        got.append(embed.encode([c["embed_text"]], device, 1)[0])
                    except Exception as e2:
                        got.append(None)
                        failed.append({"chunk_id": c["id"], "error": repr(e2)})
            for c, v in zip(b, got):
                if v is None:
                    continue
                if len(v) != dim or not all(math.isfinite(x) for x in v) or not any(v):
                    failed.append({"chunk_id": c["id"], "error": f"invalid embedding (len {len(v)}, expected {dim})"})
                    continue
                vectors[c["id"]] = v
        db.step(job_id, 1, "completed", f"{len(vectors)} embeddings ({dim}-d, {version}), {len(failed)} failed"
                                        + (", finished on CPU after GPU out of memory" if device != EMBED_DEVICE else ""))
        if not vectors:
            raise RuntimeError(f"no valid embeddings: {failed[:3]}")

        i = 2
        db.set_stage(doc_id, "VECTOR_STORING")
        db.step(job_id, 2, "processing")
        doc = db.one("SELECT filename, format, collection, extract_status FROM documents WHERE id=%s", doc_id)
        if doc["collection"] and doc["collection"] != collection:
            vstore.delete_doc(doc["collection"], doc_id)
        vstore.ensure(collection, dim)
        items = []
        for c in chunks:
            if c["id"] not in vectors:
                continue
            payload = {k: v for k, v in c.items() if k not in ("embed_text", "id")} | {
                "chunk_id": c["id"], "filename": doc["filename"], "format": doc["format"],
                "model": version.split("@")[0], "model_version": version, "extraction_status": doc["extract_status"],
                "processing_version": PIPELINE_VERSION}
            items.append((c["id"], vectors[c["id"]], embed.sparse(c["embed_text"]), payload))
        for k in range(0, len(items), 64):
            vstore.upsert(collection, items[k:k + 64])
        # Upsert first, then drop stale points: a failed re-embed never leaves the document with no vectors.
        vstore.delete_doc(collection, doc_id, keep=[cid for cid, *_ in items])
        stored = vstore.count(collection, doc_id)
        if stored != len(items):
            raise RuntimeError(f"stored {stored} points, expected {len(items)}")
        db.step(job_id, 2, "completed", f"{stored} points in collection {collection!r} (read back and counted)")
        db.q("INSERT INTO collections (name, model, dim) VALUES (%s,%s,%s) ON CONFLICT DO NOTHING",
             collection, version.split("@")[0], dim)
        db.store_chunks(doc_id, collection, [c for c in chunks if c["id"] in vectors], version, PIPELINE_VERSION)

        i = 3
        db.set_stage(doc_id, "VERIFYING_INDEX")
        db.step(job_id, 3, "processing")
        ver = verify_index(doc_id, collection, data, chunks, items, device)
        bad = [c for c in ver["checks"] if not c["ok"]]
        if bad:
            raise RuntimeError("; ".join(f"{c['check']}: {c['detail']}" for c in bad))
        db.step(job_id, 3, "completed", f"{len(ver['checks'])} checks passed; test queries retrieved "
                                        f"{ver['queries_ok']}/{len(ver['queries'])} own chunks")

        i = 4
        rep = {"collection": collection, "model": version.split("@")[0], "model_version": version, "dim": dim,
               "chunks": len(chunks), "embedded": len(vectors), "stored": stored, "failed": failed,
               "duration_s": round(time.time() - t0, 2), "stats": st, "allow_uncertain": allow_uncertain,
               "device": device, "verification": ver}
        db.q("UPDATE documents SET vector_status='stored', collection=%s, chunk_count=%s, vector_report=%s, updated_at=now() "
             "WHERE id=%s", collection, len(chunks), rep, doc_id)
        # Indexed and verified. Known gaps in what was indexed still need a human before the document counts as complete.
        review = []
        if data["report"]["status"] == "partial":
            review.append(f"extraction partial ({len(data['report']['missing'])} missing, "
                          f"{len(data['report']['units_partial'])} units low-confidence)")
        if st["excluded_uncertain"]:
            review.append(f"{st['excluded_uncertain']} uncertain elements not indexed (correct them in the preview)")
        if failed:
            review.append(f"{len(failed)} chunks failed to embed")
        db.set_stage(doc_id, "NEEDS_REVIEW" if review else "RAG_READY",
                     ("searchable, but: " + "; ".join(review)) if review else None)
        db.step(job_id, 4, "completed", f"done in {rep['duration_s']}s; " + ("needs review" if review else "RAG ready"))
        db.finish_job(job_id, "completed")
    except Exception as e:
        db.step(job_id, i, "failed", str(e))
        db.q("UPDATE documents SET vector_status='failed', updated_at=now() WHERE id=%s", doc_id)
        db.finish_job(job_id, "failed", f"{db.VECTOR_STEPS[i]}: {e}")
        db.set_stage(doc_id, "PROCESSING_FAILED", f"{db.VECTOR_STEPS[i]}: {e}")
    except Cancelled:
        db.step(job_id, i, "failed", "cancelled by user")
        _cancelled(job_id, doc_id, "vectorize")


def validate_chunks(doc_id: str, data: dict, chunks: list) -> list[str]:
    """Chunk validation before embedding: non-empty, unique, traceable to real extracted elements."""
    els = {e["id"] for e in data["elements"]}
    seen, bad = set(), []
    for c in chunks:
        why = ("empty text" if not c["text"].strip() or not c["embed_text"].strip() else
               "duplicate id" if c["id"] in seen else
               "wrong doc_id" if c.get("doc_id") != doc_id else
               "no provenance" if not c["element_ids"] or not c["sources"] else
               "unknown element" if any(x not in els for x in c["element_ids"]) else None)
        seen.add(c["id"])
        if why:
            bad.append(f"{c['id']}: {why}")
    return bad


def verify_index(doc_id: str, collection: str, data: dict, chunks: list, items: list, device: str) -> dict:
    """RAG-readiness checks against the live index, not against what we meant to write."""
    checks = []

    def check(name, ok, detail=""):
        checks.append({"check": name, "ok": bool(ok), "detail": detail})

    try:
        check("original file", original(doc_id).stat().st_size > 0, "stored and readable")
    except FileNotFoundError as e:
        check("original file", False, str(e))
    check("extraction", data["report"]["status"] != "failed" and any(e["norm"] for e in data["elements"]),
          f"status {data['report']['status']}, {len(data['elements'])} elements")
    bad = validate_chunks(doc_id, data, chunks)
    check("chunk provenance", not bad, f"{len(bad)} invalid chunks {bad[:3]}")
    ids = [cid for cid, *_ in items]
    rows = db.q("SELECT chunk_id, embedding_model FROM chunks WHERE doc_id=%s AND collection=%s", doc_id, collection)
    check("chunk metadata in Postgres", {r["chunk_id"] for r in rows} == set(ids),
          f"{len(rows)} rows for {len(ids)} points")
    models_ = {r["embedding_model"] for r in rows}
    check("embedding model recorded", len(models_) == 1 and db.one(
        "SELECT 1 FROM collections WHERE name=%s AND model=%s", collection, next(iter(models_)).split("@")[0]),
        f"{sorted(models_)}")
    got = {p["chunk_id"]: p for p in vstore.retrieve(collection, ids)}
    want = {c["id"]: c for c in chunks}
    mismatch = [cid for cid in ids if cid not in got or got[cid].get("text") != want[cid]["text"]
                or got[cid].get("doc_id") != doc_id]
    check("points retrievable by id", not mismatch and vstore.count(collection, doc_id) == len(ids),
          f"{len(ids) - len(mismatch)}/{len(ids)} points read back with matching text and doc_id")
    # Retrieval: a query made from a chunk's own words must find that chunk among this document's top 5.
    sample = sorted(set([0, len(ids) // 2, len(ids) - 1]))
    queries = []
    for k in sample:
        c = want[ids[k]]
        q = " ".join(c["text"].split()[:30])
        hits = vstore.search(collection, embed.encode([q], device, 1, query=True)[0], embed.sparse(q, query=True), 5,
                             vstore.doc_filter(doc_id))
        found = next((h for h in hits if h["payload"].get("chunk_id") == c["id"]), None)
        cited = found and found["payload"].get("filename") and found["payload"].get("sources")
        queries.append({"chunk_id": c["id"], "query": q[:120], "found": bool(found), "cited": bool(cited),
                        "similarity": found and round(found["similarity"] or 0, 3)})
    ok = sum(x["found"] and x["cited"] for x in queries)
    check("retrieval", ok >= 1, f"{ok}/{len(queries)} test queries returned their chunk with filename and source")
    return {"checks": checks, "queries": queries, "queries_ok": ok}


@app.task(name="export_document")
def export_document_task(tid: str, doc_id: str, formats: list, include_original: bool):
    from . import transfer
    if transfer.claim(tid):
        transfer.export_document(tid, doc_id, formats, include_original)


@app.task(name="export_collection")
def export_collection_task(tid: str, name: str, doc_id: str | None, snapshot: bool):
    from . import transfer
    if transfer.claim(tid):
        transfer.export_collection(tid, name, doc_id, snapshot)


@app.task(name="import_collection")
def import_collection_task(tid: str, path: str, target: str | None):
    from . import transfer
    if transfer.claim(tid):
        transfer.import_collection(tid, path, target)
