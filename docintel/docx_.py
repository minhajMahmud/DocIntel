import re
import zipfile

import docx
from docx.oxml.ns import qn

from .model import Doc

M = "python-docx"
W_T, M_T = qn("w:t"), "{http://schemas.openxmlformats.org/officeDocument/2006/math}t"
M_OMATH = "{http://schemas.openxmlformats.org/officeDocument/2006/math}oMath"


def _xml_chars(path: str, parts: list[str]) -> int:
    """Independent ground truth: every w:t / m:t character in the raw XML parts."""
    n = 0
    with zipfile.ZipFile(path) as z:
        for p in parts:
            if p in z.namelist():
                xml = z.read(p).decode("utf8")
                for m in re.finditer(r"<(?:w|m):t(?:\s[^>]*)?>([^<]*)</(?:w|m):t>", xml):
                    n += len(re.sub(r"\s", "", _unescape(m.group(1))))
    return n


def _unescape(s):
    return s.replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", '"').replace("&apos;", "'").replace("&amp;", "&")


def _runs_text(el) -> str:
    """Text of a paragraph in document order, including math and hyperlinks (python-docx .text skips math)."""
    out = []
    for node in el.iter():
        if node.tag == W_T and not _inside(node, M_OMATH):
            out.append(node.text or "")
        elif node.tag == qn("w:tab"):
            out.append("\t")
        elif node.tag in (qn("w:br"), qn("w:cr")):
            out.append("\n")
        elif node.tag == M_OMATH:
            out.append("".join(t.text or "" for t in node.iter(M_T)))
    return "".join(out)


def _inside(node, tag) -> bool:
    p = node.getparent()
    while p is not None:
        if p.tag == tag:
            return True
        p = p.getparent()
    return False


def extract(path: str) -> Doc:
    d = Doc(path, "docx")
    r = d.report
    try:
        doc = docx.Document(path)
    except Exception as e:
        r.units_failed.append({"unit": "file", "error": repr(e)})
        d.finish(None)
        return d
    cp = doc.core_properties
    d.meta = {k: str(getattr(cp, k)) for k in ("title", "author", "subject", "created", "modified", "keywords")
              if getattr(cp, k)}
    r.units_total = 1
    r.warnings.append("DOCX has no fixed pagination: page is null, position.order is the body index")

    rels = doc.part.rels
    for order, child in enumerate(doc.element.body.iterchildren()):
        if child.tag == qn("w:p"):
            _para(d, child, order, rels)
        elif child.tag == qn("w:tbl"):
            _table(d, child, order, f"block={order}")
        elif child.tag == qn("w:sdt"):
            text = _runs_text(child)
            if text.strip():
                d.add("paragraph", text, position={"order": order}, method=M, locator=f"block={order}",
                      attrs={"content_control": True})

    d.section = None
    done = set()
    for si, sec in enumerate(doc.sections):
        for kind in ("header", "first_page_header", "even_page_header", "footer", "first_page_footer", "even_page_footer"):
            part = getattr(sec, kind)
            if part.is_linked_to_previous:
                continue
            name = str(part.part.partname)
            if name in done:
                continue
            done.add(name)
            text = "\n".join(_runs_text(p._p) for p in part.paragraphs)
            if text.strip():
                d.add("header" if "header" in kind else "footer", text, method=M,
                      locator=f"section={si}&{kind}", attrs={"part": name})

    parts = ["word/document.xml"]
    parts += _notes(d, path)
    with zipfile.ZipFile(path) as z:
        parts += [n for n in z.namelist() if re.match(r"word/(header|footer)\d*\.xml", n)]
    r.units_ok.append(1)
    d.finish(_xml_chars(path, parts))
    return d


def _para(d: Doc, p, order: int, rels):
    text = _runs_text(p)
    sid = p.pPr.pStyle.val if p.pPr is not None and p.pPr.pStyle is not None else ""
    numpr = p.pPr.numPr if p.pPr is not None else None
    loc = f"block={order}"
    images = p.findall(".//" + qn("a:blip"))
    for b in images:
        rid = b.get(qn("r:embed"))
        d.add("image", "", position={"order": order}, method=M, locator=f"{loc}&rid={rid}",
              attrs={"rid": rid, "target": rels[rid].target_ref if rid in rels else None})
    from lxml import etree
    # Math stays inline in the paragraph text; the original OMML is kept for exact reconstruction.
    eqs = [{"text": "".join(t.text or "" for t in m.iter(M_T)), "omml": etree.tostring(m, encoding="unicode")}
           for m in p.iter(M_OMATH)]
    if not text.strip():
        return
    lvl = None
    if re.match(r"(?i)heading\s?(\d)", sid) or sid.lower() == "title":
        typ = "title" if sid.lower() == "title" else "heading"
        lvl = 0 if typ == "title" else int(re.search(r"\d", sid).group())
    elif numpr is not None or "list" in sid.lower():
        typ = "list_item"
        ilvl = numpr.ilvl.val if numpr is not None and numpr.ilvl is not None else 0
        lvl = int(ilvl)
    elif eqs and len(eqs) == 1 and text.strip() == eqs[0]["text"].strip():
        typ = "equation"
    elif "caption" in sid.lower():
        typ = "caption"
    elif sid.lower() in ("code", "htmlpreformatted", "sourcecode"):
        typ = "code"
    else:
        typ = "paragraph"
    el = d.add(typ, text, position={"order": order}, method=M, locator=loc,
               attrs={"style": sid, "level": lvl, "equations": eqs or None})
    for h in p.iter(qn("w:hyperlink")):
        rid = h.get(qn("r:id"))
        url = rels[rid].target_ref if rid and rid in rels else None
        anchor = h.get(qn("w:anchor"))
        d.add("link", _runs_text(h), parent=el, position={"order": order}, method=M, locator=loc,
              attrs={"url": url, "anchor": anchor})


def _table(d: Doc, tbl, order: int, loc: str, parent=None):
    from docx.table import Table
    t = Table(tbl, None)
    rows = t.rows
    tl = d.add("table", "", parent=parent, position={"order": order}, method=M, locator=loc,
               attrs={"n_rows": len(rows), "n_cols": len(t.columns)})
    header = None
    lines = []
    for ri, row in enumerate(rows):
        seen = set()
        cells = []
        for ci, cell in enumerate(row.cells):
            # python-docx returns the same _tc for every grid slot of a merged cell.
            merged = id(cell._tc) in seen or _vmerge_continue(cell._tc)
            seen.add(id(cell._tc))
            cells.append((ci, cell, merged))
        texts = [_cell_text(c) for _, c, _ in cells]
        lines.append("| " + " | ".join(t.replace("\n", " ") for t in texts) + " |")
        if ri == 0:
            header = texts
        rl = d.add("row", " | ".join(texts), parent=tl, position={"row": ri}, method=M,
                   locator=f"{loc}&row={ri}", attrs={"is_header": ri == 0})
        for (ci, cell, merged), text in zip(cells, texts):
            if merged:
                continue
            cl = d.add("cell", text, parent=rl, position={"row": ri, "col": ci}, method=M,
                       locator=f"{loc}&row={ri}&col={ci}",
                       attrs={"column": header[ci] if ri > 0 and ci < len(header) else None,
                              "span": _span(cell._tc)})
            for ni, nested in enumerate(cell._tc.iterchildren(qn("w:tbl"))):
                _table(d, nested, order, f"{loc}&row={ri}&col={ci}&table={ni}", parent=cl)
    tl.text = "\n".join(lines)
    tl.norm = tl.text
    tl.attrs["header"] = header
    if not lines:
        d.report.warnings.append(f"{loc}: empty table")


def _cell_text(cell) -> str:
    # Only direct paragraphs; nested tables become their own elements.
    return "\n".join(_runs_text(p) for p in cell._tc.iterchildren(qn("w:p")))


def _vmerge_continue(tc) -> bool:
    v = tc.find(f"{qn('w:tcPr')}/{qn('w:vMerge')}")
    return v is not None and v.get(qn("w:val")) in (None, "continue")


def _span(tc):
    g = tc.find(f"{qn('w:tcPr')}/{qn('w:gridSpan')}")
    return int(g.get(qn("w:val"))) if g is not None else 1


def _notes(d: Doc, path: str) -> list[str]:
    from lxml import etree
    parts = []
    with zipfile.ZipFile(path) as z:
        for part, kind in (("word/footnotes.xml", "footnote"), ("word/endnotes.xml", "endnote")):
            if part not in z.namelist():
                continue
            parts.append(part)
            root = etree.fromstring(z.read(part))
            for n in root:
                nid = n.get(qn("w:id"))
                if n.get(qn("w:type")) in ("separator", "continuationSeparator", "continuationNotice"):
                    continue
                text = "\n".join(_runs_text(p) for p in n.iter(qn("w:p")))
                if text.strip():
                    d.add("footnote", text, method=M, locator=f"{kind}={nid}", attrs={"kind": kind, "note_id": nid})
    return parts
