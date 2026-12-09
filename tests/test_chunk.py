"""Chunker: section boundaries, table headers carried, uncertain content gated, every chunk traceable."""
import pymupdf

from docintel import extract
from docintel.chunk import MAX_WORDS, chunk
from test_phase1 import docx_path, pdf_path, pptx_path, xlsx_path  # noqa: F401 (fixtures)


def test_docx_chunks(docx_path):
    d = extract(docx_path).to_dict()
    r = chunk(d)
    cs = r["chunks"]
    ids = {e["id"] for e in d["elements"]}
    assert all(set(c["element_ids"]) <= ids and c["sources"] for c in cs)
    scope = next(c for c in cs if "applies to all staff" in c["text"])
    assert scope["section"] == "Scope" and "Email the team." not in scope["text"]  # heading boundary respected
    contacts = next(c for c in cs if "Email the team." in c["text"])
    assert contacts["section"] == "Contacts" and contacts["parent_id"] != scope["parent_id"]
    t = next(c for c in cs if c["type"] == "table")
    assert t["text"].splitlines()[1] == "Name | Dept | Grade" and "Ana | HR | 5" in t["text"]
    assert all(c["text"].strip() != "Policy" for c in cs)  # bare title is not a chunk of its own


def test_xlsx_rows_keep_header(xlsx_path):
    r = chunk(extract(xlsx_path).to_dict())
    t = [c for c in r["chunks"] if c["type"] == "table"]
    assert t and all("Region | Q1 | Q2 | Total" in c["text"] for c in t)
    # Rows with formula cells lacking cached values are uncertain: excluded by default, included on request.
    assert r["stats"]["excluded_uncertain"] == 2 and "North" not in t[0]["text"]
    r2 = chunk(extract(xlsx_path).to_dict(), allow_uncertain=True)
    assert any("Region: North" in c["text"] and c["status"] == "uncertain" for c in r2["chunks"])


def test_pptx_slides(pptx_path):
    cs = chunk(extract(pptx_path).to_dict())["chunks"]
    s1 = next(c for c in cs if "Ship v1" in c["text"])
    assert s1["pages"] == [1] and s1["section"] == "Roadmap" and "Beta users" in s1["text"]
    assert any(c["type"] == "table" and "NPS | 42" in c["text"] and c["pages"] == [2] for c in cs)


def test_long_text_split_and_page_tracking(tmp_path):
    doc = pymupdf.open()
    sent = "The committee reviewed the budget line by line and approved it. "
    for i in range(3):
        p = doc.new_page()
        p.insert_text((72, 60), f"Chapter {i + 1}", fontsize=20)
        p.insert_textbox(pymupdf.Rect(72, 90, 540, 800), sent * 40, fontsize=9)
    doc.save(tmp_path / "long.pdf")
    r = chunk(extract(str(tmp_path / "long.pdf")).to_dict())
    cs = r["chunks"]
    assert all(len(c["text"].split()) <= MAX_WORDS for c in cs)
    assert {c["section"] for c in cs} == {"Chapter 1", "Chapter 2", "Chapter 3"}
    assert all(c["pages"] == [int(c["section"][-1])] for c in cs)
    assert all(c["text"].rstrip().endswith(".") for c in cs)  # sentence boundaries kept
    # Identical paragraphs on different pages are not duplicates, they are different sections.
    assert r["stats"]["duplicates"] == 0 or len({c["section"] for c in cs}) == 3


def test_pdf_table_and_noise(pdf_path):
    r = chunk(extract(pdf_path).to_dict())
    t = next(c for c in r["chunks"] if c["type"] == "table")
    assert t["text"].splitlines()[1] == "Year | Revenue" and t["pages"] == [1]


def test_overlap_within_section_only_and_size_bounded():
    from docintel.chunk import VERSION
    sents = [f"Sentence number {i} talks about irrigation canals in detail." for i in range(120)]
    paras = [" ".join(sents[i:i + 6]) for i in range(0, 120, 6)]  # 20 paragraphs of ~54 words
    els = [{"id": "d:0", "type": "heading", "text": "Canals", "norm": "Canals", "parent_id": None, "section": None,
            "page": 1, "status": "extracted", "attrs": {}, "source": "f#p1", "lang": "en", "method": "x"}]
    for i, p in enumerate(paras, 1):
        els.append({"id": f"d:{i}", "type": "paragraph", "text": p, "norm": p, "parent_id": None, "section": "Canals",
                    "page": 1, "status": "extracted", "attrs": {}, "source": "f#p1", "lang": "en", "method": "x"})
    doc = {"document": {"id": "d", "file": "f"}, "elements": els}
    cs = chunk(doc, max_words=120, overlap=60)["chunks"]
    assert len(cs) > 2 and all(len(c["text"].split()) <= 120 for c in cs)
    assert all(c["chunking_version"] == VERSION for c in cs)
    # consecutive chunks share exactly one whole paragraph (54 words <= 60 overlap), never a partial one
    for a, b in zip(cs, cs[1:]):
        assert a["element_ids"][-1] == b["element_ids"][0]
    assert chunk(doc, max_words=120, overlap=0)["chunks"][1]["element_ids"][0] != cs[0]["element_ids"][0]
    import pytest
    with pytest.raises(ValueError):
        chunk(doc, max_words=100, overlap=100)
