"""Document export: every format written, and every element's text present in each readable format."""
import json
import unicodedata

import docx
import openpyxl
import pymupdf

from docintel import extract
from docintel.chunk import chunk
from docintel.export import FORMATS, blocks, write
from test_phase1 import docx_path, pdf_path, xlsx_path  # noqa: F401 (fixtures)


def _texts(data):
    """Normalized text of every element a readable format must show (cells included, containers excluded)."""
    bl, omitted = blocks(data)
    skip = {o["id"] for o in omitted}
    return [e["norm"] for e in data["elements"] if e["norm"] and e["id"] not in skip
            and e["type"] not in ("row", "table", "slide", "group", "link")]


def _readable(out):
    d = docx.Document(out / "extraction.docx")
    docx_text = "\n".join([p.text for p in d.paragraphs] + [c.text for t in d.tables for r in t.rows for c in r.cells])
    return {
        "txt": (out / "extraction.txt").read_text(),
        "md": (out / "extraction.md").read_text().replace("\\|", "|").replace("<br>", " "),
        "html": (out / "extraction.html").read_text(),
        "docx": docx_text,
        "pdf": "".join(p.get_text() for p in pymupdf.open(out / "extraction.pdf")),
    }


def _norm(s):
    return " ".join(s.split())


def test_all_formats_docx(docx_path, tmp_path):
    data = extract(docx_path).to_dict()
    ch = chunk(data)
    files = write(data, ch, tmp_path, FORMATS)
    names = {f["name"] for f in files}
    assert {"extraction.json", "chunks.json", "elements.jsonl", "chunks.jsonl", "elements.csv", "chunks.csv",
            "extraction.txt", "extraction.md", "extraction.html", "extraction.docx", "extraction.xlsx",
            "extraction.pdf"} <= names
    assert json.loads((tmp_path / "extraction.json").read_text())["elements"] == json.loads(json.dumps(data["elements"], default=str))
    assert len((tmp_path / "elements.jsonl").read_text().splitlines()) == len(data["elements"])
    readable = _readable(tmp_path)
    # PDF text layers use ligatures and an unreliable Bengali ToUnicode map: verify what the PDF *shows* by
    # re-extracting it (our corrupted-layer detector falls back to OCR on those pages).
    readable["pdf"] = unicodedata.normalize("NFKC", " ".join(e.norm for e in extract(str(tmp_path / "extraction.pdf")).elements
                                                             if not e.attrs.get("superseded_by_ocr")))
    for fmt, text in readable.items():
        flat = _norm(text)
        for t in _texts(data):
            # html escapes, so compare escaped too
            assert t in flat or _norm(t.replace("&", "&amp;")) in flat, (fmt, t)


def test_xlsx_export_tables_and_formulas(xlsx_path, tmp_path):
    data = extract(xlsx_path).to_dict()
    write(data, None, tmp_path, ["xlsx", "md"])
    wb = openpyxl.load_workbook(tmp_path / "extraction.xlsx")
    assert {"elements", "report"} <= set(wb.sheetnames) and any(s.startswith("table") for s in wb.sheetnames)
    tbl = wb[next(s for s in wb.sheetnames if s.startswith("table"))]
    rows = [[c for c in r if c is not None] for r in tbl.iter_rows(values_only=True)]
    assert ["Region", "Q1", "Q2", "Total"] in rows and ["ঢাকা", 1, 2, 3] in [[int(x) if str(x).isdigit() else x for x in r] for r in rows]
    md = (tmp_path / "extraction.md").read_text()
    assert "| Region | Q1 | Q2 | Total |" in md and "no cached value" in md  # warning carried into report


def test_pdf_pages_and_report(pdf_path, tmp_path):
    data = extract(pdf_path).to_dict()
    write(data, None, tmp_path, ["pdf", "txt"])
    txt = (tmp_path / "extraction.txt").read_text()
    assert "===== page 1 =====" in txt and "===== page 2 =====" in txt and "image-only page" not in txt
    assert "extraction report" in txt and "Status:" in txt
    pdf = "".join(p.get_text() for p in pymupdf.open(tmp_path / "extraction.pdf"))
    assert "Page 1" in pdf and "Revenue grew by 12 percent" in pdf and "Extraction report" in pdf


def test_superseded_text_listed_not_dropped(tmp_path):
    data = {"document": {"id": "x", "file": "f.pdf", "format": "pdf"}, "report": {"status": "complete_ocr"},
            "elements": [
                {"id": "x:0", "type": "paragraph", "text": "garbled", "norm": "garbled", "parent_id": None, "section": None,
                 "page": 1, "position": {}, "method": "pymupdf", "status": "uncertain", "source": "f.pdf#page=1",
                 "attrs": {"superseded_by_ocr": True}, "issues": ["orphan_bengali_sign"], "lang": "bn"},
                {"id": "x:1", "type": "paragraph", "text": "clean", "norm": "clean", "parent_id": None, "section": None,
                 "page": 1, "position": {}, "method": "tesseract", "status": "extracted", "source": "f.pdf#page=1",
                 "attrs": {}, "issues": [], "lang": "en"}]}
    write(data, None, tmp_path, ["txt", "jsonl"])
    txt = (tmp_path / "extraction.txt").read_text()
    assert "clean" in txt and "garbled" not in txt.split("extraction report")[0]
    assert "Omitted from readable formats: x:0" in txt
    assert "garbled" in (tmp_path / "elements.jsonl").read_text()  # complete formats keep it
