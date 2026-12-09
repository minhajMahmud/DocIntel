"""Phase 2 gate: scanned pages are rendered here from known text, so OCR output is scored against truth."""
import glob

import numpy as np
import pymupdf
import pytest

from docintel import extract

BN_FONT = glob.glob("/usr/share/fonts/truetype/noto/NotoSansBengali-Regular.ttf")[0]
EN_TITLE = "Quarterly Safety Review"
EN_BODY = ("All field teams completed the safety training before March. "
           "Two incidents were reported and both were resolved within five days.")
BN_BODY = "আমাদের বিদ্যালয়ে মোট পাঁচশত ছাত্র ছাত্রী পড়াশোনা করে।"


def cer(ref: str, hyp: str) -> float:
    ref, hyp = " ".join(ref.split()), " ".join(hyp.split())
    prev = list(range(len(hyp) + 1))
    for i, a in enumerate(ref, 1):
        cur = [i]
        for j, b in enumerate(hyp, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (a != b)))
        prev = cur
    return prev[-1] / max(len(ref), 1)


def text_page(doc, bangla=False, figure=False):
    p = doc.new_page()
    p.insert_text((72, 90), EN_TITLE, fontsize=24)
    p.insert_textbox(pymupdf.Rect(72, 120, 520, 260), EN_BODY, fontsize=12)
    if bangla:
        # insert_htmlbox shapes Bengali (HarfBuzz); insert_textbox would misorder vowel signs.
        css = "@font-face {font-family: bn; src: url(%s);} body {font-family: bn; font-size: 14pt}" % BN_FONT.rsplit("/", 1)[1]
        p.insert_htmlbox(pymupdf.Rect(72, 280, 520, 340), BN_BODY, css=css, archive=pymupdf.Archive(BN_FONT.rsplit("/", 1)[0]))
    if figure:
        p.draw_circle((300, 600), 80, color=(0, 0, 0), fill=(0.2, 0.2, 0.2))
    return p


def scan(src_page, dpi=200, rotate=0, degrade=False) -> pymupdf.Pixmap:
    pix = src_page.get_pixmap(dpi=dpi)
    a = np.frombuffer(pix.samples, np.uint8).reshape(pix.h, pix.w, pix.n).copy()
    if degrade:
        rng = np.random.default_rng(0)
        a = a[::4, ::4].repeat(4, 0).repeat(4, 1)[: pix.h, : pix.w]  # crush resolution
        a = np.clip(a.astype(int) + rng.normal(0, 90, a.shape), 0, 255).astype(np.uint8)
    if rotate:
        a = np.ascontiguousarray(np.rot90(a, k=rotate // 90))  # counter-clockwise
    return pymupdf.Pixmap(pymupdf.csRGB, a.shape[1], a.shape[0], a.tobytes(), False)


def scanned_pdf(path, pixes):
    out = pymupdf.open()
    for pix in pixes:
        pg = out.new_page(width=pix.w * 72 / 200, height=pix.h * 72 / 200)
        pg.insert_image(pg.rect, pixmap=pix)
    out.save(path)
    return str(path)


def body(d, page=1):
    return " ".join(e.norm for e in d.elements if e.method == "tesseract" and e.page == page)


def test_scanned_english(tmp_path):
    src = pymupdf.open()
    text_page(src)
    d = extract(scanned_pdf(tmp_path / "s.pdf", [scan(src[0])]))
    r = d.report
    assert cer(EN_TITLE + " " + EN_BODY, body(d)) < 0.02
    h = [e for e in d.elements if e.type == "heading"]
    assert [e.norm for e in h] == [EN_TITLE]
    para = next(e for e in d.elements if e.norm.startswith("All field"))
    assert para.section == EN_TITLE and para.attrs["ocr_conf"] > 85 and para.position["unit"] == "pt"
    # bbox maps back into page points
    assert 60 < para.position["bbox"][0] < 90
    assert r.status == "complete_ocr" and r.ocr["units"][0]["conf"] > 85 and r.confidence > 0.85


def test_scanned_bangla_mixed(tmp_path):
    src = pymupdf.open()
    text_page(src, bangla=True)
    d = extract(scanned_pdf(tmp_path / "b.pdf", [scan(src[0], dpi=300)]))
    bn = " ".join(e.norm for e in d.elements if e.lang in ("bn", "mixed"))
    assert cer(BN_BODY, bn) < 0.1, bn
    assert cer(EN_BODY, body(d).split(BN_BODY[:3])[0].replace(EN_TITLE, "")) < 0.05


def test_rotated_scan_corrected(tmp_path):
    src = pymupdf.open()
    text_page(src)
    d = extract(scanned_pdf(tmp_path / "r.pdf", [scan(src[0], rotate=90)]))
    assert d.report.ocr["units"][0]["rotation"] in (90, 270)
    assert cer(EN_TITLE + " " + EN_BODY, body(d)) < 0.03
    assert any("rotated" in w for w in d.report.warnings)


def test_degraded_scan_flagged(tmp_path):
    src = pymupdf.open()
    text_page(src)
    d = extract(scanned_pdf(tmp_path / "x.pdf", [scan(src[0], degrade=True)]))
    r = d.report
    assert r.status == "partial" and 1 in r.units_partial
    assert r.missing or any("review" in w for w in r.warnings)
    assert all(e.status == "uncertain" for e in d.elements if e.method == "tesseract")


def test_figure_region_reported(tmp_path):
    src = pymupdf.open()
    text_page(src, figure=True)
    d = extract(scanned_pdf(tmp_path / "f.pdf", [scan(src[0])]))
    regions = d.report.ocr["units"][0]["review_regions"]
    assert any(r[0] < 300 < r[2] and r[1] < 600 < r[3] for r in regions)  # the circle, in page points
    assert d.report.status == "partial"


def test_png_and_multipage_tiff(tmp_path):
    src = pymupdf.open()
    text_page(src)
    text_page(src)
    pix = scan(src[0])
    pix.save(tmp_path / "a.png")
    d = extract(str(tmp_path / "a.png"))
    assert d.fmt == "png" and cer(EN_TITLE + " " + EN_BODY, body(d)) < 0.02

    from PIL import Image  # noqa: only to write a multi-frame TIFF fixture
    imgs = [Image.frombytes("RGB", (p.w, p.h), p.samples) for p in (scan(src[0]), scan(src[1]))]
    imgs[0].save(tmp_path / "m.tiff", save_all=True, append_images=imgs[1:], dpi=(200, 200))
    d = extract(str(tmp_path / "m.tiff"))
    assert d.report.units_total == 2 and d.report.units_ok == [1, 2]
    assert cer(EN_BODY, body(d, 2).replace(EN_TITLE, "")) < 0.03


def test_text_inside_image_on_native_page(tmp_path):
    src = pymupdf.open()
    text_page(src)
    pix = src[0].get_pixmap(dpi=200, clip=pymupdf.Rect(60, 60, 540, 260))
    doc = pymupdf.open()
    p = doc.new_page()
    p.insert_text((72, 60), "Figure 1 shows the summary.", fontsize=11)
    p.insert_image(pymupdf.Rect(60, 100, 540, 300), pixmap=pix)
    doc.save(tmp_path / "m.pdf")
    d = extract(str(tmp_path / "m.pdf"))
    [img] = [e for e in d.elements if e.type == "image"]
    inside = [e for e in d.elements if e.type == "image_text"]
    assert inside and all(e.parent_id == img.id for e in inside)
    assert cer(EN_TITLE + " " + EN_BODY, " ".join(e.norm for e in inside)) < 0.03
    assert d.report.coverage == 1.0  # OCR text is not counted against the native text layer


def test_garbled_bangla_text_layer_falls_back_to_ocr(tmp_path):
    # PyMuPDF's htmlbox writes shaped Bengali glyphs with a broken ToUnicode map: the native text is garbage.
    doc = pymupdf.open()
    css = "@font-face {font-family: bn; src: url(%s);} body {font-family: bn; font-size: 14pt}" % BN_FONT.rsplit("/", 1)[1]
    doc.new_page().insert_htmlbox(pymupdf.Rect(72, 72, 520, 200), BN_BODY, css=css,
                                  archive=pymupdf.Archive(BN_FONT.rsplit("/", 1)[0]))
    doc.save(tmp_path / "g.pdf")
    d = extract(str(tmp_path / "g.pdf"))
    native = [e for e in d.elements if e.method == "pymupdf"]
    assert native and all(e.issues and e.attrs["superseded_by_ocr"] and e.status == "uncertain" for e in native)
    assert cer(BN_BODY, body(d)) < 0.05
    assert d.report.status == "complete_ocr" and any("corrupted" in w for w in d.report.warnings)


def test_vector_outline_text_is_ocred_not_blank(tmp_path):
    # Print-ready PDFs often carry text as vector paths: no text layer, no images, but not blank.
    src = pymupdf.open()
    text_page(src)
    svg = src[0].get_svg_image(text_as_path=True)
    outlined = pymupdf.open("pdf", pymupdf.open("svg", svg.encode()).convert_to_pdf())
    assert not outlined[0].get_text().strip() and not outlined[0].get_image_info()
    outlined.save(tmp_path / "o.pdf")
    pages = []
    d = extract(str(tmp_path / "o.pdf"), progress=lambda i, n: pages.append((i, n)))
    assert set(pages) == {(1, 1)}  # reported at OCR batch start and per page
    assert cer(EN_TITLE + " " + EN_BODY, body(d)) < 0.03
    assert d.report.status == "complete_ocr" and not any("blank" in w for w in d.report.warnings)


def test_truly_blank_page_still_blank(tmp_path):
    doc = pymupdf.open()
    doc.new_page()
    doc.save(tmp_path / "b.pdf")
    r = extract(str(tmp_path / "b.pdf")).report
    assert any("blank page" in w for w in r.warnings) and not r.ocr["units"]


def _scan(src, path, dpi=200):
    out = pymupdf.open()
    for p in src:
        pix = p.get_pixmap(dpi=dpi)
        out.new_page(width=p.rect.width, height=p.rect.height).insert_image(p.rect, pixmap=pix)
    out.save(path)


def test_scanned_running_headers_excluded_and_profiled(tmp_path):
    """Scanned book pages repeat a running title and page number; they must not become content or sections."""
    from docintel.chunk import chunk
    src = pymupdf.open()
    bodies = ["The river delta supports rice farming across the region.",
              "Fishing cooperatives share boats and nets between villages.",
              "Cyclone shelters were built near every school building.",
              "Mangrove forests protect the coast from storm surges."]
    for i, body in enumerate(bodies, 1):
        p = src.new_page()
        p.insert_text((200, 40), "Coastal Livelihoods Handbook", fontsize=11)
        p.insert_text((72, 120), f"Chapter {i}", fontsize=22)
        p.insert_textbox(pymupdf.Rect(72, 150, 520, 300), body, fontsize=12)
        p.insert_text((290, 815), str(i + 10), fontsize=10)
    _scan(src, tmp_path / "book.pdf")
    data = extract(str(tmp_path / "book.pdf")).to_dict()
    run = [e for e in data["elements"] if e["attrs"].get("running")]
    assert {e["type"] for e in run} <= {"header", "footer"}
    assert len([e for e in run if "Handbook" in e["norm"]]) == 4  # every page's running title caught
    assert not any("Handbook" in (e["section"] or "") for e in data["elements"])
    chunks = chunk(data)["chunks"]
    assert chunks and not any("Handbook" in c["text"] for c in chunks)
    assert any("Mangrove" in c["text"] and c["section"] == "Chapter 4" for c in chunks)
    prof = data["report"]["profile"]
    assert prof["kind"] == "scanned_pdf" and prof["units"] == prof["ocr_units"] == 4
    assert prof["languages"].get("en", 0) > 0.9
    assert all(c["quality"]["methods"] == ["tesseract"] and c["quality"]["ocr_conf_min"] for c in chunks)


def test_low_confidence_scan_is_retried_and_recorded(tmp_path):
    """A faint, noisy low-resolution scan triggers the binarized retry; both attempts are kept in the report."""
    src = pymupdf.open()
    text_page(src)
    pix = src[0].get_pixmap(dpi=70)
    arr = np.frombuffer(pix.samples, np.uint8).reshape(pix.h, pix.w, pix.n).astype(np.int16)
    rng = np.random.default_rng(0)
    arr = np.clip(arr * 0.35 + 150 + rng.normal(0, 25, arr.shape), 0, 255).astype(np.uint8)  # faint + noisy
    noisy = pymupdf.Pixmap(pymupdf.csRGB, pix.w, pix.h, arr.tobytes(), False)
    out = pymupdf.open()
    out.new_page(width=src[0].rect.width, height=src[0].rect.height).insert_image(src[0].rect, pixmap=noisy)
    out.save(tmp_path / "faint.pdf")
    rep = extract(str(tmp_path / "faint.pdf")).to_dict()["report"]
    unit = rep["ocr"]["units"][0]
    assert unit["attempts"][0]["config"] == "psm3"
    assert unit["attempts"][0]["conf"] < 85  # the fixture must be weak enough to trigger the retry
    assert len(unit["attempts"]) == 2 and sum(bool(a.get("chosen")) for a in unit["attempts"]) == 1
    assert any("retried" in w for w in rep["warnings"])
