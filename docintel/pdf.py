import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from difflib import SequenceMatcher
from statistics import median

import pymupdf

from . import ocr
from .model import Doc, normalize

M = "pymupdf"
_EDGE = 0.07  # top/bottom fraction of the page where headers/footers live


def _furniture_keys(doc):
    """Lines repeated at the page edges on >=50% of pages (digits masked) are headers/footers."""
    if len(doc) < 3:
        return set()
    seen = Counter()
    for page in doc:
        h = page.rect.height
        keys = set()
        for b in page.get_text("blocks"):
            if b[6] == 0 and (b[3] < h * _EDGE or b[1] > h * (1 - _EDGE)):
                keys.add(re.sub(r"\d+", "#", normalize(b[4])))
        seen.update(keys)
    return {k for k, n in seen.items() if k and n >= len(doc) / 2}


def extract(path: str, fmt: str = "pdf", progress=None) -> Doc:
    """PDFs and raster images (PyMuPDF opens PNG/JPEG/TIFF as documents, one page per frame)."""
    d = Doc(path, fmt)
    r = d.report
    try:
        doc = pymupdf.open(path) if fmt != "webp" else pymupdf.open("png", _webp_to_png(path))
    except Exception as e:
        r.units_failed.append({"unit": "file", "error": repr(e)})
        d.finish(None)
        return d
    if doc.needs_pass:
        r.units_failed.append({"unit": "file", "error": "encrypted"})
        d.finish(None)
        return d

    d.meta = {k: v for k, v in doc.metadata.items() if v} | {"pages": len(doc), "toc": doc.get_toc()}
    r.units_total = len(doc)
    furniture = _furniture_keys(doc)

    # Body font size = most common span size; noticeably larger lines are headings.
    sizes = Counter()
    for page in doc:
        for b in page.get_text("dict")["blocks"]:
            for ln in b.get("lines", []):
                for s in ln["spans"]:
                    sizes[round(s["size"])] += len(s["text"])
    body = sizes.most_common(1)[0][0] if sizes else 0

    source_chars = 0
    w = ocr.WORKERS
    for start in range(0, len(doc), w):
        batch = range(start + 1, min(start + w, len(doc)) + 1)
        if progress:
            progress(batch[0], len(doc))  # before the OCR batch, which is the slow part
        # Pages needing full-page OCR are rendered here (PyMuPDF is not thread-safe), recognized in parallel.
        todo = [(pno, ocr.render(doc[pno - 1])) for pno in batch if _needs_ocr(doc[pno - 1])]
        pre = {}
        if len(todo) > 1:
            with ThreadPoolExecutor(len(todo)) as ex:
                futs = {pno: ex.submit(ocr.recognize, png, True, True) for pno, png in todo}
            for pno, f in futs.items():
                try:
                    pre[pno] = f.result()
                except Exception:
                    pass  # _page retries this page serially and records the error if it fails again
        del todo
        for pno in batch:
            if progress:
                progress(pno, len(doc))
            try:
                source_chars += _page(d, doc[pno - 1], pno, body, furniture, pre.pop(pno, None))
            except Exception as e:
                r.units_failed.append({"unit": pno, "error": repr(e)})
    _ocr_furniture(d, doc)
    d.finish(source_chars)
    return d


_OCR_EDGE = 0.1  # OCR boxes are looser than text-layer boxes


def _ocr_furniture(d: Doc, doc):
    """Running headers/footers and page numbers on OCR'd pages. _furniture_keys only sees text layers, so scanned
    books leaked their running titles into every chunk. OCR varies a little page to page: match fuzzily."""
    els = [e for e in d.elements if e.method == ocr.M and e.type in ("paragraph", "heading") and e.page
           and e.position.get("unit") == "pt" and len(e.norm) < 150]
    pages = {e.page for e in d.elements if e.method == ocr.M and e.page}
    if len(pages) < 3:
        return
    groups: list[tuple[str, list]] = []  # (representative key, elements)
    for e in els:
        h = doc[e.page - 1].rect.height
        y0, y1 = e.position["bbox"][1], e.position["bbox"][3]
        if not (y0 < h * _OCR_EDGE or y1 > h * (1 - _OCR_EDGE)):
            continue
        k = re.sub(r"\d+", "#", e.norm)  # \d covers Bengali digits: page numbers differ, the header does not
        g = next((g for g in groups if g[0] == k or SequenceMatcher(None, g[0], k).ratio() >= 0.85), None)
        if g is None:
            g = (k, [])
            groups.append(g)
        g[1].append(e)
    changed = 0
    for _, g in groups:
        if len({e.page for e in g}) >= max(3, 0.25 * len(pages)):
            for e in g:
                h = doc[e.page - 1].rect.height
                e.attrs["ocr_type"], e.attrs["running"] = e.type, True
                e.type = "header" if e.position["bbox"][1] < h / 2 else "footer"
                changed += 1
    if changed:
        # Headings that were really running titles set wrong sections: rebuild section context in reading order.
        cur = None
        for e in d.elements:
            e.section = cur
            if e.type in ("title", "heading") and not e.attrs.get("superseded_by_ocr"):
                cur = e.norm
        d.report.warnings.append(f"{changed} OCR lines repeated at page edges marked as running headers/footers "
                                 f"(kept, excluded from chunks)")


def _webp_to_png(path: str) -> bytes:
    """MuPDF has no WEBP decoder; OpenCV does. The Doc keeps the original file's hash and name."""
    import cv2
    import numpy as np
    img = cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError("unreadable WEBP image")
    return cv2.imencode(".png", img)[1].tobytes()


def _needs_ocr(page) -> bool:
    # No text layer: OCR if anything is drawn. Text converted to vector outlines has no images and no text.
    return not page.get_text("text").strip() and (bool(page.get_image_info()) or _has_ink(page))


def _page(d: Doc, page, pno: int, body: float, furniture: set, pre=None) -> int:
    r = d.report
    raw = page.get_text("text")
    raw_chars = len(re.sub(r"\s", "", raw))
    images = page.get_image_info(xrefs=True)
    loc = f"page={pno}"

    tables = []
    try:
        tables = list(page.find_tables())
    except Exception as e:
        r.warnings.append(f"page {pno}: table detection failed: {e!r}")
    tboxes = [pymupdf.Rect(t.bbox) for t in tables]

    blocks = page.get_text("dict", sort=True)["blocks"]
    native_lines = [pymupdf.Rect(ln["bbox"]) for b in blocks if b["type"] == 0 for ln in b["lines"]]
    scanned = raw_chars == 0 and (bool(images) or _has_ink(page))  # same test as _needs_ocr
    items = []  # (y, x, kind, payload) so tables interleave with text in reading order
    for b in blocks:
        if b["type"] != 0:
            continue
        # Line-level filter: a block can straddle a table edge; lines inside a table are captured cell-by-cell.
        lines = [ln for ln in b["lines"] if not any(pymupdf.Rect(ln["bbox"]).intersect(tb).get_area()
                                                     > 0.5 * pymupdf.Rect(ln["bbox"]).get_area() for tb in tboxes)]
        if not lines:
            continue
        box = pymupdf.Rect(lines[0]["bbox"])
        for ln in lines[1:]:
            box |= ln["bbox"]
        b = b | {"lines": lines, "bbox": tuple(box)}
        items.append((b["bbox"][1], b["bbox"][0], "text", b))
    for t in tables:
        items.append((t.bbox[1], t.bbox[0], "table", t))
    for im in images:
        items.append((im["bbox"][1], im["bbox"][0], "image", im))
    items.sort(key=lambda i: (round(i[0]), i[1]))

    h = page.rect.height
    captured = 0
    first = len(d.elements)
    for order, (_, _, kind, p) in enumerate(items):
        if kind == "text":
            text = "\n".join("".join(s["text"] for s in ln["spans"]) for ln in p["lines"])
            if not text.strip():
                continue
            spans = [s for ln in p["lines"] for s in ln["spans"] if s["text"].strip()]
            size = max(s["size"] for s in spans)
            bold = all(s["flags"] & 16 for s in spans)
            n = normalize(text)
            y0, y1 = p["bbox"][1], p["bbox"][3]
            if (y0 < h * _EDGE or y1 > h * (1 - _EDGE)) and re.sub(r"\d+", "#", n) in furniture:
                typ = "header" if y0 < h / 2 else "footer"
            elif body and (size >= body * 1.2 or (bold and size >= body)) and len(n) < 200:
                typ = "heading"
            else:
                typ = "paragraph"
            d.add(typ, text, page=pno, position={"bbox": list(p["bbox"]), "order": order},
                  method=M, locator=loc, attrs={"font_size": round(size, 1), "bold": bold})
            captured += len(re.sub(r"\s", "", text))
        elif kind == "table":
            captured += _table(d, p, pno, order, loc)
        else:
            ib = pymupdf.Rect(p["bbox"]) & page.rect
            iloc = f"{loc}&xref={p.get('xref', 0)}"
            im = d.add("image", "", page=pno, position={"bbox": list(p["bbox"]), "order": order}, method=M,
                       locator=iloc, attrs={"xref": p.get("xref"), "width": p.get("width"), "height": p.get("height")})
            if scanned or ib.is_empty or ib.get_area() < 0.05 * page.rect.get_area():
                continue
            if any(ib.contains((ln.tl + ln.br) / 2) for ln in native_lines):
                # Text layer over the image (e.g. scanner OCR): already captured natively, not re-OCRed.
                im.attrs["text_layer"] = True
                continue
            st = ocr.ocr_region(d, page, pno, iloc, clip=ib, parent=im, etype="image_text")
            im.attrs["ocr"] = {k: st[k] for k in ("chars", "conf", "low_words")}
            if st["chars"] and st["conf"] < ocr.PAGE_OK:
                r.warnings.append(f"page {pno}: text inside image xref={p.get('xref')} read with low confidence {st['conf']}")

    for ln in page.get_links():
        if ln.get("uri"):
            anchor = page.get_textbox(ln["from"]) if ln.get("from") else ""
            d.add("link", anchor, page=pno, position={"bbox": list(ln["from"])}, method=M, locator=loc,
                  attrs={"url": ln["uri"]})

    # Garbled text layer (broken font ToUnicode maps are common in Bangla PDFs): re-read the page with OCR.
    native = [e for e in d.elements[first:] if e.method == M and e.text.strip()]
    bad_chars = sum(len(e.text) for e in native if e.issues)
    garbled = native and bad_chars > 0.2 * sum(len(e.text) for e in native)
    if not garbled:
        # A few corrupted lines: re-read just their boxes and put the OCR text in their place in reading order.
        for e in [e for e in native if e.issues and e.position.get("bbox")]:
            n0 = len(d.elements)
            st = ocr.ocr_region(d, page, pno, loc, clip=pymupdf.Rect(e.position["bbox"]) & page.rect, etype=e.type)
            new = d.elements[n0:]
            if not new:
                continue
            del d.elements[n0:]
            at = d.elements.index(e) + 1
            for x in new:
                x.section, x.position["order"] = e.section, e.position.get("order")
            d.elements[at:at] = new
            e.status = "uncertain"
            e.attrs["superseded_by_ocr"] = True
            r.warnings.append(f"page {pno}: {e.id} has corrupted text; its region was re-read with OCR (conf {st['conf']})")

    # Evidence-based page verdict.
    if garbled:
        for e in native:
            e.status = "uncertain"
            e.attrs["superseded_by_ocr"] = True  # kept as the original extraction, excluded from chunking
        r.warnings.append(f"page {pno}: text layer is corrupted ({bad_chars} chars with encoding issues); "
                          f"page re-read with OCR")
        st = ocr.ocr_region(d, page, pno, loc)
        (r.units_ok if ocr.verdict(d, pno, st) else r.units_partial).append(pno)
        r.ocr["units"][-1]["reason"] = "corrupted text layer"
    elif scanned:
        st = ocr.ocr_region(d, page, pno, loc, pre=pre)
        if not st["chars"] and not st["review_regions"]:
            r.units_ok.append(pno)
            r.warnings.append(f"page {pno}: blank scanned page")
            r.ocr["units"].append({"unit": pno, **{k: v for k, v in st.items() if k != "elements"}})
        else:
            (r.units_ok if ocr.verdict(d, pno, st) else r.units_partial).append(pno)
        r.ocr["units"][-1]["reason"] = "no text layer"
    elif raw_chars == 0:
        r.units_ok.append(pno)
        r.warnings.append(f"page {pno}: blank page")
    else:
        if captured < raw_chars * 0.99:
            r.units_partial.append(pno)
            r.missing.append(f"page {pno}: captured {captured}/{raw_chars} chars")
        elif captured > raw_chars * 1.01:
            r.units_partial.append(pno)
            r.warnings.append(f"page {pno}: captured {captured}/{raw_chars} chars, text duplicated")
        else:
            r.units_ok.append(pno)
    return raw_chars


def _has_ink(page) -> bool:
    """Low-res render check: a page with no text and no images is only blank if nothing is drawn on it."""
    pix = page.get_pixmap(dpi=36, colorspace=pymupdf.csGRAY)
    return min(pix.samples) < 200


def _table(d: Doc, t, pno: int, order: int, loc: str) -> int:
    rows = t.extract()
    # The detector emits phantom columns that are empty in every row; drop them so headers line up with values.
    keep = [ci for ci in range(t.col_count) if any(row[ci] for row in rows)]
    rows = [[row[ci] for ci in keep] for row in rows]
    header = rows[0] if rows and t.header and not t.header.external else None
    md = "\n".join("| " + " | ".join((c or "").replace("\n", " ") for c in row) + " |" for row in rows)
    tl = d.add("table", md, page=pno, position={"bbox": list(t.bbox), "order": order}, method=M + ".find_tables",
               locator=f"{loc}&table={order}",
               attrs={"n_rows": len(rows), "n_cols": len(keep), "header": header,
                      "dropped_empty_cols": [ci for ci in range(t.col_count) if ci not in keep] or None})
    chars = 0
    for ri, row in enumerate(rows):
        cells = ["" if c is None else c for c in row]
        rl = d.add("row", " | ".join(cells), parent=tl, page=pno, position={"row": ri}, method=M,
                   locator=f"{loc}&table={order}&row={ri}", attrs={"is_header": header is not None and ri == 0})
        for ci, c in enumerate(row):
            if c is None:  # merged into a neighbour
                continue
            d.add("cell", c, parent=rl, page=pno, position={"row": ri, "col": ci}, method=M,
                  locator=f"{loc}&table={order}&row={ri}&col={ci}",
                  attrs={"column": header[ci] if header and ri > 0 and ci < len(header) else None})
            chars += len(re.sub(r"\s", "", c))
    return chars
