"""Structure-aware chunking over canonical elements (the dicts produced by Doc.to_dict)."""
import hashlib
import re

from .model import normalize

MAX_WORDS = 300  # fine-grained retrieval unit
OVERLAP_WORDS = 40  # carried into the next chunk when one section is split by size (never across sections)
PARENT_WORDS = 1500  # section context returned alongside a hit
VERSION = "chunk-2"  # bump when chunk boundaries or fields change: stored on every chunk and vector
TEXT_TYPES = {"title", "heading", "paragraph", "list_item", "equation", "caption", "footnote", "note", "code"}
_SENT = re.compile(r"(?<=[.!?।])\s+")
_ALNUM = re.compile(r"[^\W_]", re.UNICODE)


def _words(s: str) -> int:
    return len(s.split())


def _meaningful(text: str) -> bool:
    return len(_ALNUM.findall(text)) >= 2  # drops OCR line noise like "|" or "J"


def _quality(members: list) -> dict:
    """Extraction provenance quality: how the text was read and the weakest OCR confidence in the chunk."""
    confs = [e["attrs"]["ocr_conf"] for e in members if e["attrs"].get("ocr_conf") is not None]
    return {"methods": sorted({e["method"] for e in members}), "ocr_conf_min": min(confs) if confs else None,
            "reviewed": any(e["attrs"].get("reviewed") for e in members)}


def _tail(items: list, size, overlap: int) -> list:
    """Trailing items (elements or sentences, kept whole so text stays verbatim) worth at most `overlap` words."""
    out, n = [], 0
    for it in reversed(items):
        n += size(it)
        if n > overlap:
            break
        out.insert(0, it)
    return out if len(out) < len(items) else []  # never repeat a whole chunk


def chunk(doc: dict, allow_uncertain: bool = False, max_words: int = MAX_WORDS, overlap: int = OVERLAP_WORDS) -> dict:
    if not 0 <= overlap < max_words:
        raise ValueError(f"overlap ({overlap}) must be >= 0 and < max_words ({max_words})")
    els = doc["elements"]
    name = doc["document"]["file"]
    doc_id = doc["document"]["id"]
    byid = {e["id"]: e for e in els}
    kids: dict = {}
    for e in els:
        if e["parent_id"]:
            kids.setdefault(e["parent_id"], []).append(e)

    chunks, parents, seen = [], {}, set()
    stats = {"excluded_uncertain": 0, "excluded_failed": 0, "superseded": 0, "noise": 0, "duplicates": 0, "split_elements": 0}

    def usable(e) -> bool:
        if e["status"] == "failed":
            stats["excluded_failed"] += 1
            return False
        if e["attrs"].get("superseded_by_ocr"):  # corrupted original, replaced in place by its OCR re-read
            stats["superseded"] += 1
            return False
        if e["status"] == "uncertain" and not allow_uncertain:
            stats["excluded_uncertain"] += 1
            return False
        if not _meaningful(e["text"]):
            stats["noise"] += 1
            return False
        return True

    def emit(ctype, parts: list[tuple[str, dict]], section, extra=None, header=None):
        """parts: (text, element) pairs in order; header is repeated table header text."""
        body = "\n".join(t for t, _ in parts)
        text = f"{header}\n{body}" if header else body
        # Same text under another section/page is legitimate repetition, not a duplicate.
        key = hashlib.sha1(f"{section}\x00{normalize(text)}".encode()).hexdigest()
        if key in seen:
            stats["duplicates"] += 1
            return
        seen.add(key)
        members = [e for _, e in parts]
        pages = sorted({e["page"] for e in members if e["page"] is not None})
        ctx = " > ".join(x for x in (name, section) if x)
        chunks.append({
            "id": f"{doc_id}:c{len(chunks)}",
            "doc_id": doc_id,
            "type": ctype,
            "text": text,
            "embed_text": f"{ctx}\n{text}",  # section context improves recall; `text` stays verbatim
            "section": section,
            "pages": pages,
            "page": pages[0] if pages else None,
            "element_ids": [e["id"] for e in members],
            "sources": list(dict.fromkeys(e["source"] for e in members)),
            "lang": _lang(members),
            "status": "uncertain" if any(e["status"] == "uncertain" for e in members) else "verified",
            "quality": _quality(members),
            "chunking_version": VERSION,
            "parent_id": None,
            **(extra or {}),
        })

    # --- text runs, broken at headings, tables, images and size limit
    buf: list = []
    buf_section = None

    def flush(carry: bool = False):
        nonlocal buf
        # A heading with no body (e.g. right before a table) lives on as the next chunk's section.
        if buf and any(e["type"] not in ("title", "heading") for _, e in buf):
            emit("text", buf, buf_section)
        buf = _tail(buf, lambda x: _words(x[0]), overlap) if carry else []

    for e in els:
        t = e["type"]
        if t in TEXT_TYPES and not e["parent_id"]:
            if not usable(e):
                continue
            if t in ("title", "heading") or e["section"] != buf_section:
                flush()
                buf_section = e["norm"] if t in ("title", "heading") else e["section"]
            text = e["text"].strip()
            if _words(text) > max_words:  # one huge element: split at sentence boundaries
                flush()
                stats["split_elements"] += 1
                piece = []
                for s in _SENT.split(text):
                    if piece and _words(" ".join(piece + [s])) > max_words:
                        emit("text", [(" ".join(piece), e)], buf_section, {"partial_element": True})
                        piece = _tail(piece, _words, overlap)
                        if _words(" ".join(piece + [s])) > max_words:
                            piece = []  # overlap must never push a chunk over the size limit
                    piece.append(s)
                if piece:
                    emit("text", [(" ".join(piece), e)], buf_section, {"partial_element": True})
                continue
            if buf and _words("\n".join(x for x, _ in buf) + " " + text) > max_words:
                flush(carry=True)
                if _words("\n".join(x for x, _ in buf) + " " + text) > max_words:
                    buf = []  # overlap must never push a chunk over the size limit
            buf.append((text, e))
        elif t in ("table", "sheet"):
            flush()
            _table(e, kids, usable, emit, stats, allow_uncertain, max_words)
        elif t == "image":
            inside = [k for k in kids.get(e["id"], []) if k["type"] == "image_text" and usable(k)]
            if inside:
                flush()
                emit("image", [(k["text"].strip(), k) for k in inside], e["section"],
                     {"image": {"element_id": e["id"], "page": e["page"], "bbox": e["position"].get("bbox"),
                                "source": e["source"]}})
        elif t in TEXT_TYPES and e["parent_id"]:
            # Text nested in slides/groups (PPTX) or table cells handled by its container; slides are flat runs.
            parent = byid.get(e["parent_id"])
            if parent and parent["type"] in ("slide", "group") and usable(e):
                if e["page"] != (buf[-1][1]["page"] if buf else None) or t == "title":
                    flush()
                    buf_section = e["norm"] if t == "title" else e["section"]
                buf.append((e["text"].strip(), e))
    flush()

    # --- parent chunks: consecutive chunks of one section share a context window
    pid, run_section, words = None, object(), 0
    for c in chunks:
        if c["section"] != run_section or words + _words(c["text"]) > PARENT_WORDS:
            pid = f"{doc_id}:p{len(parents)}"
            parents[pid] = {"id": pid, "section": c["section"], "text": "", "pages": []}
            run_section, words = c["section"], 0
        p = parents[pid]
        p["text"] = (p["text"] + "\n\n" + c["text"]).strip()
        p["pages"] = sorted(set(p["pages"]) | set(c["pages"]))
        words += _words(c["text"])
        c["parent_id"] = pid
    return {"chunks": chunks, "parents": parents, "stats": stats | {"chunks": len(chunks)},
            "config": {"version": VERSION, "max_words": max_words, "overlap_words": overlap, "parent_words": PARENT_WORDS}}


def _table(t, kids, usable, emit, stats, allow_uncertain, max_words):
    rows = [r for r in kids.get(t["id"], []) if r["type"] == "row"]
    if not rows:
        return
    head = next((r for r in rows if r["attrs"].get("is_header")), None)
    header = head["norm"] if head else None  # norm: cell line-wraps collapsed so each row is one line
    label = "Sheet" if t["type"] == "sheet" else "Table"
    title = f"{label}: {t['text']}" if t["type"] == "sheet" else label
    hdr = f"{title}\n{header}" if header else title
    extra = {"table": {"element_id": t["id"], "source": t["source"], "header": header}}
    part, words = [], _words(hdr)
    for r in rows:
        if r is head:
            continue
        # A row is the unit: one failed cell drops it, one uncertain cell needs allow_uncertain.
        statuses = {c["status"] for c in kids.get(r["id"], []) if c["type"] == "cell"} | {r["status"]}
        if "failed" in statuses:
            stats["excluded_failed"] += 1
            continue
        if "uncertain" in statuses and not allow_uncertain:
            stats["excluded_uncertain"] += 1
            continue
        if not _meaningful(r["text"]):
            stats["noise"] += 1
            continue
        w = _words(r["norm"])
        if part and words + w > max_words:
            emit("table", part, t["section"], extra, header=hdr)
            part, words = [], _words(hdr)
        # The row carries its worst cell status so the chunk is labelled uncertain when it includes one.
        part.append((r["norm"], {**r, "status": "uncertain"} if "uncertain" in statuses else r))
        words += w
    if part:
        emit("table", part, t["section"], extra, header=hdr)
    elif head and usable(head):
        emit("table", [(header, head)], t["section"], extra, header=title)


def _lang(members) -> str:
    langs = {e["lang"] for e in members if e["lang"] != "none"}
    return langs.pop() if len(langs) == 1 else "mixed" if langs else "none"
