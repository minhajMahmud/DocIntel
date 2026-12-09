"""Tesseract OCR with word-level confidence and an ink-coverage check for unreadable regions."""
import csv
import io
import os
import re
import subprocess
from pathlib import Path
from statistics import median

import cv2
import numpy as np
import pymupdf

LANG = "ben+eng"
DPI = 300
LOW_WORD = 60  # word confidence below this is flagged for review
PAGE_OK = 85  # char-weighted mean confidence a page needs to count as reliably read
ELEMENT_OK = 80  # paragraph-level gate for embedding; single low words are listed for review, not disqualifying
LOW_SHARE = 0.10  # ...unless low-confidence words make up more than this share of the paragraph's characters
M = "tesseract"
# Project-local tessdata_best (scripts/get_tessdata.sh): the distro Bengali model returns no text.
_LOCAL = Path(__file__).resolve().parent.parent / "models" / "tessdata"
TESSDATA = os.environ.get("DOCINTEL_TESSDATA") or (str(_LOCAL) if (_LOCAL / "ben.traineddata").exists() else None)
_ENV = os.environ | ({"TESSDATA_PREFIX": TESSDATA} if TESSDATA else {})
# Parallel page OCR: one Tesseract thread per process beats one process with OpenMP threads.
WORKERS = int(os.environ.get("DOCINTEL_OCR_WORKERS", max(1, (os.cpu_count() or 2) // 2)))
_ENV1 = _ENV | {"OMP_THREAD_LIMIT": "1"}


def _run(png: bytes, *args, single=False) -> str:
    p = subprocess.run(["tesseract", "stdin", "stdout", *args], input=png, capture_output=True, timeout=300,
                       env=_ENV1 if single else _ENV)
    if p.returncode:
        raise RuntimeError(p.stderr.decode(errors="replace").strip())
    return p.stdout.decode()


def orientation(png: bytes, single=False) -> int:
    """Clockwise degrees the image is rotated by; 0 when OSD is unsure or the page is too sparse."""
    try:
        out = _run(png, "--psm", "0", single=single)
    except RuntimeError:
        return 0
    rot = re.search(r"Rotate: (\d+)", out)
    conf = re.search(r"Orientation confidence: ([\d.]+)", out)
    return int(rot.group(1)) if rot and conf and float(conf.group(1)) >= 2 else 0


def words(png: bytes, lang: str = LANG, single=False) -> list[dict]:
    rows = csv.DictReader(io.StringIO(_run(png, "-l", lang, "--psm", "3", "tsv", single=single)), delimiter="\t",
                          quoting=csv.QUOTE_NONE)
    out = []
    for r in rows:
        # Table rules and column borders come back as "|" tokens: drawing artifacts, not text.
        if r["level"] == "5" and r["text"].strip() and not re.fullmatch(r"[|¦]+", r["text"].strip()):
            x, y, w, h = (int(r[k]) for k in ("left", "top", "width", "height"))
            out.append({"text": r["text"], "conf": float(r["conf"]), "bbox": [x, y, x + w, y + h],
                        "key": (int(r["block_num"]), int(r["par_num"]), int(r["line_num"]))})
    return out


def uncovered_ink(pix: pymupdf.Pixmap, ws: list[dict], min_area_px: int = 400) -> tuple[float, list[list[int]]]:
    """Share of ink that falls inside OCR word boxes, plus boxes of ink regions OCR produced no words for."""
    img = np.frombuffer(pix.samples, np.uint8).reshape(pix.h, pix.w, pix.n)
    gray = cv2.cvtColor(img, cv2.COLOR_RGB2GRAY) if pix.n >= 3 else img[:, :, 0]
    _, ink = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    if gray.std() < 2:  # blank page: Otsu on a flat image marks noise as ink
        return 1.0, []
    covered = np.zeros_like(ink)
    for w in ws:
        x0, y0, x1, y1 = w["bbox"]
        # Bengali vowel signs and Latin accents reach past Tesseract's word box: pad relative to text height.
        py, px = max(3, int((y1 - y0) * 0.35)), max(3, int((y1 - y0) * 0.15))
        covered[max(y0 - py, 0):y1 + py, max(x0 - px, 0):x1 + px] = 255
    total = int(np.count_nonzero(ink))
    if not total:
        return 1.0, []
    rest = cv2.bitwise_and(ink, cv2.bitwise_not(covered))
    share = 1 - np.count_nonzero(rest) / total
    # Merge nearby leftover ink into regions; tiny specks are scanner noise.
    blob = cv2.dilate(rest, np.ones((15, 15), np.uint8))
    n, _, stats, _ = cv2.connectedComponentsWithStats(blob)
    regions = [[int(x), int(y), int(x + w), int(y + h)] for x, y, w, h, a in stats[1:] if a >= min_area_px * 4]
    return round(float(share), 4), regions


def render(page, clip=None) -> bytes:
    return page.get_pixmap(dpi=DPI, clip=clip, alpha=False).tobytes("png")


def mean_conf(ws: list[dict]) -> float:
    n = sum(len(w["text"]) for w in ws)
    return round(sum(len(w["text"]) * w["conf"] for w in ws) / n, 1) if n else 0.0


def binarize(png: bytes) -> bytes:
    """Alternative OCR input for weak scans: denoise, then adaptive threshold (uneven lighting, faint print)."""
    g = cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_GRAYSCALE)
    g = cv2.medianBlur(g, 3)
    g = cv2.adaptiveThreshold(g, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 31, 15)
    return cv2.imencode(".png", g)[1].tobytes()


def recognize(png: bytes, full_page: bool = True, single: bool = False) -> tuple[bytes, int, list[dict], list[dict]]:
    """Thread-safe (subprocess + OpenCV only, no PyMuPDF): orientation fix, then word-level OCR.
    Low confidence triggers one retry on a binarized image; the better-scoring pass wins and both are recorded."""
    rot = orientation(png, single) if full_page else 0
    if rot:
        arr = cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_COLOR)
        arr = np.ascontiguousarray(np.rot90(arr, k=-(rot // 90)))  # OSD "Rotate: N" = turn N° clockwise to fix
        png = cv2.imencode(".png", arr)[1].tobytes()
    ws = words(png, single=single)
    attempts = [{"config": "psm3", "conf": mean_conf(ws), "words": len(ws)}]
    if ws and attempts[0]["conf"] < PAGE_OK:
        try:
            alt = words(binarize(png), single=single)
            attempts.append({"config": "psm3+binarized", "conf": mean_conf(alt), "words": len(alt)})
            # Must read at least 90% as much text: a cleaner but emptier pass is not better.
            if attempts[1]["conf"] > attempts[0]["conf"] and sum(len(w["text"]) for w in alt) >= \
                    0.9 * sum(len(w["text"]) for w in ws):
                ws = alt
                attempts[1]["chosen"] = True
        except RuntimeError as e:
            attempts.append({"config": "psm3+binarized", "error": str(e)})
    if not any(a.get("chosen") for a in attempts):
        attempts[0]["chosen"] = True
    return png, rot, ws, attempts


def ocr_region(d, page, pno: int, loc: str, clip=None, parent=None, etype=None, pre=None) -> dict:
    """OCR a page (or a clip of it), add elements to d, return stats for the page verdict.
    pre: result of recognize() computed ahead (parallel batch); otherwise OCR runs here."""
    png, rot, ws, attempts = pre or recognize(render(page, clip), full_page=clip is None)
    pix = pymupdf.Pixmap(png)
    d.report.ocr.setdefault("engine", engine())
    share, regions = uncovered_ink(pix, ws)
    # Pixel -> PDF point transform (only valid unrotated; rotated pages keep pixel boxes and say so).
    s = 72 / DPI
    ox, oy = (clip.x0, clip.y0) if clip is not None else (0, 0)
    to_pt = (lambda b: [round(ox + b[0] * s, 1), round(oy + b[1] * s, 1), round(ox + b[2] * s, 1), round(oy + b[3] * s, 1)]) \
        if not rot else (lambda b: b)
    unit = "pt" if not rot else f"px@{DPI}dpi,rotated{rot}"

    paras: dict = {}
    for w in ws:
        paras.setdefault(w["key"][:2], {}).setdefault(w["key"][2], []).append(w)
    heights = [w["bbox"][3] - w["bbox"][1] for w in ws]
    med_h = median(heights) if heights else 0
    added = 0
    for (blk, par), lines in paras.items():
        lws = [w for ln in lines.values() for w in ln]
        text = "\n".join(" ".join(w["text"] for w in ln) for ln in lines.values())
        chars = [(len(w["text"]), w["conf"]) for w in lws]
        mean = sum(n * c for n, c in chars) / sum(n for n, _ in chars)
        low = [{"text": w["text"], "conf": w["conf"], "bbox": to_pt(w["bbox"])} for w in lws if w["conf"] < LOW_WORD]
        box = [min(w["bbox"][0] for w in lws), min(w["bbox"][1] for w in lws),
               max(w["bbox"][2] for w in lws), max(w["bbox"][3] for w in lws)]
        h = median(w["bbox"][3] - w["bbox"][1] for w in lws)
        typ = etype or ("heading" if med_h and h >= med_h * 1.4 and len(text) < 200 and len(lines) <= 2 else "paragraph")
        d.add(typ, text, parent=parent, page=pno, position={"bbox": to_pt(box), "unit": unit, "block": blk, "par": par},
              method=M, locator=loc,
              status="uncertain" if mean < ELEMENT_OK or sum(len(w["text"]) for w in low) > LOW_SHARE * len(text) else "extracted",
              attrs={"ocr_conf": round(mean, 1), "ocr_low_words": low or None, "ocr_lang": LANG, "rotation": rot,
                     "ocr_config": next(a["config"] for a in attempts if a.get("chosen"))})
        added += 1
    return {"chars": sum(len(w["text"]) for w in ws), "conf": mean_conf(ws), "low_words": sum(w["conf"] < LOW_WORD for w in ws),
            "ink_covered": share, "review_regions": [to_pt(r) for r in regions], "rotation": rot, "attempts": attempts,
            "elements": added}


def engine() -> dict:
    v = subprocess.run(["tesseract", "--version"], capture_output=True, text=True).stdout.split("\n")[0]
    return {"engine": v, "lang": LANG, "tessdata": TESSDATA or "system default", "dpi": DPI}


def verdict(d, pno: int, st: dict, what: str = "page"):
    """Record OCR evidence; a page counts as read only with high confidence and no unexplained ink."""
    r = d.report
    r.ocr["units"].append({"unit": pno, **{k: v for k, v in st.items() if k != "elements"}})
    if st["rotation"]:
        r.warnings.append(f"{what} {pno}: rotated {st['rotation']}°, corrected before OCR; bboxes in pixels")
    if len(st.get("attempts", [])) > 1:
        r.warnings.append(f"{what} {pno}: low OCR confidence, retried: " + ", ".join(
            f"{x['config']} {x.get('conf', x.get('error'))}{' (kept)' if x.get('chosen') else ''}" for x in st["attempts"]))
    if not st["chars"]:
        r.missing.append(f"{what} {pno}: OCR found no text")
        return False
    ok = st["conf"] >= PAGE_OK and not st["review_regions"]
    if st["conf"] < PAGE_OK:
        r.warnings.append(f"{what} {pno}: OCR confidence {st['conf']} < {PAGE_OK}, review needed")
    if st["review_regions"]:
        r.warnings.append(f"{what} {pno}: {len(st['review_regions'])} ink regions without OCR text "
                          f"(figures or unreadable text): {st['review_regions'][:5]}")
    return ok
