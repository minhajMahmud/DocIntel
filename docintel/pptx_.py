import re
import zipfile

from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE, PP_PLACEHOLDER

from .model import Doc

M = "python-pptx"
_TITLES = {PP_PLACEHOLDER.TITLE, PP_PLACEHOLDER.CENTER_TITLE}


def _xml_chars(path: str, parts) -> int:
    n = 0
    with zipfile.ZipFile(path) as z:
        for p in parts:
            xml = z.read(p).decode("utf8")
            for m in re.finditer(r"<a:t>([^<]*)</a:t>", xml):
                t = m.group(1).replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", '"').replace("&amp;", "&")
                n += len(re.sub(r"\s", "", t))
    return n


def extract(path: str) -> Doc:
    d = Doc(path, "pptx")
    r = d.report
    try:
        prs = Presentation(path)
    except Exception as e:
        r.units_failed.append({"unit": "file", "error": repr(e)})
        d.finish(None)
        return d
    cp = prs.core_properties
    d.meta = {k: str(getattr(cp, k)) for k in ("title", "author", "subject", "created", "modified") if getattr(cp, k)}
    r.units_total = len(prs.slides)
    parts = []
    for sno, slide in enumerate(prs.slides, 1):
        loc = f"slide={sno}"
        try:
            d.section = None
            hidden = slide._element.get("show") == "0"
            sl = d.add("slide", "", page=sno, method=M, locator=loc, attrs={"hidden": hidden, "layout": slide.slide_layout.name})
            title = slide.shapes.title
            if title is not None and title.has_text_frame and title.text_frame.text.strip():
                d.add("title", title.text_frame.text, parent=sl, page=sno, method=M, locator=f"{loc}&shape={title.shape_id}")
            _shapes(d, slide.shapes, sl, sno, loc, skip=title.shape_id if title is not None else None)
            if slide.has_notes_slide:
                nt = slide.notes_slide.notes_text_frame
                if nt is not None and nt.text.strip():
                    d.add("note", nt.text, parent=sl, page=sno, method=M, locator=f"{loc}&notes")
                parts.append(str(slide.notes_slide.part.partname).lstrip("/"))
            parts.append(str(slide.part.partname).lstrip("/"))
            r.units_ok.append(sno)
        except Exception as e:
            r.units_failed.append({"unit": sno, "error": repr(e)})
    if parts:
        # Notes slides also contain the slide-number placeholder text etc.; count only the notes body we extract.
        d.finish(_xml_chars(path, [p for p in parts if "notesSlide" not in p]) + _notes_chars(prs))
    else:
        d.finish(None)
    return d


def _notes_chars(prs) -> int:
    n = 0
    for s in prs.slides:
        if s.has_notes_slide and s.notes_slide.notes_text_frame is not None:
            n += len(re.sub(r"\s", "", s.notes_slide.notes_text_frame.text))
    return n


def _shapes(d: Doc, shapes, parent, sno: int, loc: str, skip=None):
    # Reading order: top-to-bottom, then left-to-right.
    ordered = sorted(shapes, key=lambda s: ((s.top or 0) // 100000, s.left or 0))
    for order, sh in enumerate(ordered):
        if sh.shape_id == skip:
            continue
        sloc = f"{loc}&shape={sh.shape_id}"
        pos = {"order": order, "bbox_emu": [sh.left, sh.top, sh.width, sh.height], "name": sh.name}
        if sh.shape_type == MSO_SHAPE_TYPE.GROUP:
            g = d.add("group", "", parent=parent, page=sno, position=pos, method=M, locator=sloc)
            _shapes(d, sh.shapes, g, sno, loc)
        elif getattr(sh, "has_table", False):
            _table(d, sh.table, parent, sno, pos, sloc)
        elif hasattr(sh, "image"):  # Picture and PlaceholderPicture
            d.add("image", sh.name, parent=parent, page=sno, position=pos, method=M, locator=sloc,
                  attrs={"alt": sh._element.xpath(".//p:cNvPr/@descr") or None})
        elif sh.has_text_frame and sh.text_frame.text.strip():
            for pi, para in enumerate(sh.text_frame.paragraphs):
                text = para.text
                if not text.strip():
                    continue
                links = [r.hyperlink.address for r in para.runs if r.hyperlink and r.hyperlink.address]
                typ = "list_item" if para.level > 0 or _bullet(para) else "paragraph"
                d.add(typ, text, parent=parent, page=sno, position=pos | {"para": pi}, method=M, locator=f"{sloc}&p={pi}",
                      attrs={"level": para.level, "urls": links or None})
        elif getattr(sh, "has_chart", False) and sh.has_chart:
            d.report.warnings.append(f"slide {sno}: chart {sh.name!r} present, chart data not extracted")


def _bullet(para) -> bool:
    ppr = para._p.pPr
    return ppr is not None and any(c.tag.endswith(("buChar", "buAutoNum")) for c in ppr)


def _table(d: Doc, tbl, parent, sno, pos, loc):
    rows = [[c.text for c in row.cells] for row in tbl.rows]
    header = rows[0] if rows else []
    tl = d.add("table", "\n".join("| " + " | ".join(r) + " |" for r in rows), parent=parent, page=sno, position=pos,
               method=M, locator=loc, attrs={"n_rows": len(rows), "n_cols": len(tbl.columns), "header": header})
    for ri, row in enumerate(tbl.rows):
        rl = d.add("row", " | ".join(rows[ri]), parent=tl, page=sno, position={"row": ri}, method=M,
                   locator=f"{loc}&row={ri}", attrs={"is_header": ri == 0})
        for ci, c in enumerate(row.cells):
            if c.is_spanned:
                continue
            d.add("cell", c.text, parent=rl, page=sno, position={"row": ri, "col": ci}, method=M,
                  locator=f"{loc}&row={ri}&col={ci}",
                  attrs={"column": header[ci] if ri > 0 else None, "span": [c.span_height, c.span_width] if c.is_merge_origin else None})
