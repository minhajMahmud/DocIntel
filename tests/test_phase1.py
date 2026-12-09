"""Phase 1 gate: every fixture is built here with known content, so expected extraction is exact."""
import glob
import json

import docx
import openpyxl
import pymupdf
import pytest
from docx.oxml import parse_xml
from pptx import Presentation
from pptx.util import Inches

from docintel import extract

BN = "বাংলা ভাষা আমাদের মাতৃভাষা"
BN_FONT = (glob.glob("/usr/share/fonts/truetype/noto/NotoSansBengali-Regular.ttf")
           or glob.glob("/usr/share/fonts/**/*Bengali*Regular*.ttf", recursive=True) or [None])[0]


def by(d, typ):
    return [e for e in d.elements if e.type == typ]


def norms(d):
    return [e.norm for e in d.elements]


# ---------- PDF ----------

@pytest.fixture
def pdf_path(tmp_path):
    doc = pymupdf.open()
    p = doc.new_page()
    p.insert_text((72, 80), "Annual Report", fontsize=22)
    p.insert_text((72, 120), "Revenue grew by 12 percent in 2025.", fontsize=11)
    if BN_FONT:
        p.insert_font(fontname="bn", fontfile=BN_FONT)
        p.insert_text((72, 140), BN, fontsize=11, fontname="bn")
    # 3x2 ruled table
    x0, y0, cw, rh = 72, 200, 150, 24
    data = [["Year", "Revenue"], ["2024", "100"], ["2025", "112"]]
    for r in range(4):
        p.draw_line((x0, y0 + r * rh), (x0 + 2 * cw, y0 + r * rh))
    for c in range(3):
        p.draw_line((x0 + c * cw, y0), (x0 + c * cw, y0 + 3 * rh))
    for r, row in enumerate(data):
        for c, v in enumerate(row):
            p.insert_text((x0 + c * cw + 5, y0 + r * rh + 16), v, fontsize=11)
    p.insert_link({"kind": pymupdf.LINK_URI, "from": pymupdf.Rect(72, 108, 300, 124), "uri": "https://example.com"})
    # page 2: image only (scanned-like)
    p2 = doc.new_page()
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 200, 100), False)
    pix.clear_with(200)
    p2.insert_image(pymupdf.Rect(72, 72, 472, 272), pixmap=pix)
    path = tmp_path / "r.pdf"
    doc.save(path)
    return str(path)


def test_pdf(pdf_path):
    d = extract(pdf_path)
    r = d.report
    assert r.units_total == 2
    assert [h.norm for h in by(d, "heading")] == ["Annual Report"]
    assert "Revenue grew by 12 percent in 2025." in norms(d)
    para = next(e for e in d.elements if e.norm.startswith("Revenue grew"))
    assert para.section == "Annual Report" and para.page == 1 and "page=1" in para.source
    if BN_FONT:
        bn = next(e for e in d.elements if e.lang == "bn")
        assert bn.norm == BN and not bn.issues
    # table kept as structure, header attached to cells, not duplicated as paragraphs
    [t] = by(d, "table")
    assert t.attrs["n_rows"] == 3 and t.attrs["n_cols"] == 2
    cell = next(e for e in by(d, "cell") if e.norm == "112")
    assert cell.attrs["column"] == "Revenue" and cell.position == {"row": 2, "col": 1}
    assert not any(e.type == "paragraph" and e.norm in ("Year", "2024", "112") for e in d.elements)
    assert by(d, "link")[0].attrs["url"] == "https://example.com"
    # page 2 has no text: must be reported, not silently passed
    assert by(d, "image")[0].page == 2
    assert 2 in r.units_partial and any("OCR" in m for m in r.missing)
    assert r.status == "partial"
    assert r.coverage == pytest.approx(1.0, abs=0.01)


def test_pdf_text_only_is_complete(tmp_path):
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "Only text here.")
    doc.save(tmp_path / "t.pdf")
    r = extract(str(tmp_path / "t.pdf")).report
    assert r.status == "complete" and r.coverage == 1.0 and r.confidence == 1.0


def test_pdf_repeated_footer(tmp_path):
    doc = pymupdf.open()
    for i in range(4):
        p = doc.new_page()
        p.insert_text((72, 300), f"Body text {i}.")
        p.insert_text((72, p.rect.height - 20), f"Confidential - page {i + 1}")
    doc.save(tmp_path / "f.pdf")
    d = extract(str(tmp_path / "f.pdf"))
    assert len(by(d, "footer")) == 4  # kept, but typed so chunking can down-weight it
    assert d.report.status == "complete"


def test_corrupt_pdf(tmp_path):
    (tmp_path / "bad.pdf").write_bytes(b"not a pdf")
    r = extract(str(tmp_path / "bad.pdf")).report
    assert r.status == "failed" and r.units_failed


# ---------- DOCX ----------

OMML = ('<m:oMath xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math">'
        '<m:r><m:t>E=mc</m:t></m:r><m:sSup><m:e/><m:sup><m:r><m:t>2</m:t></m:r></m:sup></m:sSup></m:oMath>')


@pytest.fixture
def docx_path(tmp_path):
    doc = docx.Document()
    doc.core_properties.title = "Policy"
    doc.add_heading("Policy", 0)
    doc.add_heading("Scope", 1)
    doc.add_paragraph("This policy applies to all staff.")
    doc.add_paragraph(BN)
    doc.add_paragraph("First rule", style="List Number")
    doc.add_paragraph("Second rule", style="List Number")
    p = doc.add_paragraph("Energy: ")
    p._p.append(parse_xml(OMML))
    t = doc.add_table(rows=3, cols=3)
    for r, row in enumerate([["Name", "Dept", "Grade"], ["Ana", "HR", "5"], ["Bo", "IT", "6"]]):
        for c, v in enumerate(row):
            t.cell(r, c).text = v
    a = t.cell(2, 1).merge(t.cell(2, 2))
    a.text = "IT/6"
    doc.add_heading("Contacts", 1)
    doc.add_paragraph("Email the team.")
    doc.sections[0].header.paragraphs[0].text = "ACME internal"
    path = tmp_path / "p.docx"
    doc.save(path)
    return str(path)


def test_docx(docx_path):
    d = extract(docx_path)
    assert by(d, "title")[0].norm == "Policy"
    assert [(h.norm, h.attrs["level"]) for h in by(d, "heading")] == [("Scope", 1), ("Contacts", 1)]
    staff = next(e for e in d.elements if e.norm == "This policy applies to all staff.")
    assert staff.section == "Scope"
    assert next(e for e in d.elements if e.norm == "Email the team.").section == "Contacts"
    assert [e.norm for e in by(d, "list_item")] == ["First rule", "Second rule"]
    bn = next(e for e in d.elements if e.lang == "bn")
    assert bn.norm == BN and bn.status == "extracted"
    eq = next(e for e in d.elements if e.attrs.get("equations"))
    assert eq.norm == "Energy: E=mc2" and "oMath" in eq.attrs["equations"][0]["omml"]
    [t] = by(d, "table")
    assert t.attrs["header"] == ["Name", "Dept", "Grade"]
    cells = [(e.norm, e.attrs["column"], e.attrs["span"]) for e in by(d, "cell") if e.position["row"] == 2]
    assert cells == [("Bo", "Name", 1), ("IT/6", "Dept", 2)]  # merged cell captured once, with its span
    assert by(d, "header")[0].norm == "ACME internal"
    order = [e.position["order"] for e in d.elements if "order" in e.position]
    assert order == sorted(order)
    r = d.report
    assert r.status == "complete" and r.coverage == pytest.approx(1.0, abs=0.005)


# ---------- XLSX ----------

@pytest.fixture
def xlsx_path(tmp_path):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sales"
    ws.append(["Region", "Q1", "Q2", "Total"])
    ws.append(["North", 10, 20, "=B2+C2"])
    ws.append(["South", 5, 7, "=B3+C3"])
    ws.append(["ঢাকা", 1, 2, 3])
    ws.row_dimensions[3].hidden = True
    ws.merge_cells("A6:D6")
    ws["A6"] = "Note: provisional figures"
    wb.create_sheet("Empty")
    path = tmp_path / "s.xlsx"
    wb.save(path)
    return str(path)


def test_xlsx(xlsx_path):
    d = extract(xlsx_path)
    r = d.report
    assert d.meta["sheets"] == ["Sales", "Empty"] and r.units_ok == [1, 2]
    f = next(e for e in by(d, "cell") if e.attrs["coord"] == "D2")
    assert f.attrs["formula"] == "=B2+C2" and f.attrs["column"] == "Total"
    # openpyxl never calculates: no cached value must be flagged, not invented
    assert f.status == "uncertain" and f.text == ""
    assert any("no cached value" in w for w in r.warnings)
    south = next(e for e in by(d, "row") if e.position["row"] == 3)
    assert south.attrs["hidden"] and south.norm.startswith("Region: South | Q1: 5")
    assert next(e for e in by(d, "cell") if e.attrs["coord"] == "A6").attrs["merged_range"] == "A6:D6"
    assert next(e for e in by(d, "cell") if e.norm == "ঢাকা").lang == "bn"
    sheet = by(d, "sheet")[0]
    assert sheet.attrs["hidden_rows"] == [3] and sheet.attrs["merged"] == ["A6:D6"]


# ---------- PPTX ----------

@pytest.fixture
def pptx_path(tmp_path):
    prs = Presentation()
    s = prs.slides.add_slide(prs.slide_layouts[1])
    s.shapes.title.text = "Roadmap"
    tf = s.placeholders[1].text_frame
    tf.text = "Ship v1"
    p = tf.add_paragraph()
    p.text = "Beta users"
    p.level = 1
    s.notes_slide.notes_text_frame.text = "Mention the date."
    s2 = prs.slides.add_slide(prs.slide_layouts[5])
    s2.shapes.title.text = "Numbers"
    tbl = s2.shapes.add_table(2, 2, Inches(1), Inches(2), Inches(4), Inches(1)).table
    for r, row in enumerate([["KPI", "Value"], ["NPS", "42"]]):
        for c, v in enumerate(row):
            tbl.cell(r, c).text = v
    path = tmp_path / "d.pptx"
    prs.save(path)
    return str(path)


def test_pptx(pptx_path):
    d = extract(pptx_path)
    assert [(t.norm, t.page) for t in by(d, "title")] == [("Roadmap", 1), ("Numbers", 2)]
    items = [(e.norm, e.attrs["level"]) for e in d.elements if e.type in ("paragraph", "list_item") and e.page == 1]
    assert items == [("Ship v1", 0), ("Beta users", 1)]
    assert by(d, "note")[0].norm == "Mention the date."
    nps = next(e for e in by(d, "cell") if e.norm == "42")
    assert nps.attrs["column"] == "Value" and nps.page == 2 and "slide=2" in nps.source
    r = d.report
    assert r.status == "complete" and r.coverage == pytest.approx(1.0, abs=0.005)


# ---------- dispatcher / output ----------

def test_unsupported_reported(tmp_path):
    (tmp_path / "a.xyz").write_text("x")
    r = extract(str(tmp_path / "a.xyz")).report
    assert r.status == "failed" and "unsupported" in r.units_failed[0]["error"]


def test_json_roundtrip(docx_path):
    out = json.loads(json.dumps(extract(docx_path).to_dict(), ensure_ascii=False, default=str))
    assert out["report"]["status"] == "complete"
    ids = {e["id"] for e in out["elements"]}
    assert all(e["parent_id"] in ids for e in out["elements"] if e["parent_id"])
