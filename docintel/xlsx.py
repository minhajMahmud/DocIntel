import openpyxl
from openpyxl.utils import get_column_letter

from .model import Doc

M = "openpyxl"


def extract(path: str) -> Doc:
    d = Doc(path, "xlsx")
    r = d.report
    try:
        wf = openpyxl.load_workbook(path, data_only=False)  # formulas
        wv = openpyxl.load_workbook(path, data_only=True)  # cached values Excel last calculated
    except Exception as e:
        r.units_failed.append({"unit": "file", "error": repr(e)})
        d.finish(None)
        return d
    p = wf.properties
    d.meta = {k: str(getattr(p, k)) for k in ("title", "creator", "created", "modified") if getattr(p, k)}
    d.meta["sheets"] = wf.sheetnames
    d.meta["defined_names"] = {n: str(v.attr_text) for n, v in wf.defined_names.items()}
    r.units_total = len(wf.sheetnames)

    source_chars = 0
    for si, name in enumerate(wf.sheetnames, 1):
        ws, vs = wf[name], wv[name]
        if not hasattr(ws, "iter_rows"):  # chartsheet
            d.add("sheet", name, page=si, method=M, locator=f"sheet={name}", attrs={"chartsheet": True})
            r.units_partial.append(si)
            r.missing.append(f"sheet {name!r}: chartsheet, chart data not extracted")
            continue
        try:
            source_chars += _sheet(d, ws, vs, si)
            r.units_ok.append(si)
        except Exception as e:
            r.units_failed.append({"unit": name, "error": repr(e)})
    d.finish(source_chars)
    return d


def _sheet(d: Doc, ws, vs, si: int) -> int:
    name = ws.title
    loc = f"sheet={name}"
    d.section = name
    merged = {}  # top-left coord -> range; other cells in range -> top-left
    for mr in ws.merged_cells.ranges:
        tl = mr.start_cell.coordinate
        for row in ws.iter_rows(min_row=mr.min_row, max_row=mr.max_row, min_col=mr.min_col, max_col=mr.max_col):
            for c in row:
                merged[c.coordinate] = tl
    hidden_rows = [i for i, dim in ws.row_dimensions.items() if dim.hidden]
    hidden_cols = [k for k, dim in ws.column_dimensions.items() if dim.hidden]
    sh = d.add("sheet", name, page=si, method=M, locator=loc,
               attrs={"state": ws.sheet_state, "dimensions": ws.dimensions, "merged": [str(m) for m in ws.merged_cells.ranges],
                      "hidden_rows": hidden_rows, "hidden_cols": hidden_cols, "freeze": str(ws.freeze_panes or "")})

    # Header = first non-empty row. Heuristic, so flagged as such in attrs.
    header, header_row = {}, None
    source = 0
    no_cache = []
    for row in ws.iter_rows():
        cells = [c for c in row if c.value is not None]
        if not cells:
            continue
        ri = cells[0].row
        if header_row is None:
            header_row = ri
            header = {c.column: str(c.value) for c in cells}
        vals = []
        for c in cells:
            v = vs[c.coordinate].value
            formula = c.value if c.data_type == "f" else None
            shown = v if formula else c.value
            vals.append((c, formula, shown))
            if formula and v is None:
                no_cache.append(c.coordinate)
        text = " | ".join(f"{header.get(c.column, get_column_letter(c.column))}: {s}" if ri != header_row else str(s)
                          for c, _, s in vals)
        rl = d.add("row", text, parent=sh, page=si, position={"row": ri}, method=M, locator=f"{loc}&row={ri}",
                   attrs={"is_header": ri == header_row, "header_heuristic": True, "hidden": ri in hidden_rows})
        for c, formula, shown in vals:
            col = get_column_letter(c.column)
            stext = "" if shown is None else str(shown)
            attrs = {"coord": c.coordinate, "value_type": type(shown).__name__, "number_format": c.number_format,
                     "column": header.get(c.column) if ri != header_row else None,
                     "hidden": ri in hidden_rows or col in hidden_cols}
            if formula:
                attrs["formula"] = str(formula)
            if c.coordinate in merged:
                attrs["merged_range"] = next(str(m) for m in ws.merged_cells.ranges if c.coordinate in m)
            if c.hyperlink:
                attrs["url"] = c.hyperlink.target
            if c.comment:
                attrs["comment"] = c.comment.text
            d.add("cell", stext, parent=rl, page=si, position={"row": ri, "col": c.column}, method=M,
                  locator=f"{loc}&cell={c.coordinate}", attrs=attrs,
                  status="uncertain" if formula and shown is None else "extracted")
            # Ground truth is the same string openpyxl reads; coverage here proves nothing was dropped en route.
            source += len("".join(stext.split()))
    if no_cache:
        d.report.warnings.append(f"sheet {name!r}: {len(no_cache)} formulas have no cached value "
                                 f"(file never recalculated): {no_cache[:10]}")
    if ws._images:
        for img in ws._images:
            a = img.anchor._from
            d.add("image", "", parent=sh, page=si, method=M, locator=f"{loc}&image@{get_column_letter(a.col + 1)}{a.row + 1}",
                  attrs={"anchor": f"{get_column_letter(a.col + 1)}{a.row + 1}"})
    if ws._charts:
        d.report.warnings.append(f"sheet {name!r}: {len(ws._charts)} charts present, chart rendering not extracted")
    return source
