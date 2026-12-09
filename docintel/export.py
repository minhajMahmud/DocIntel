"""Render a canonical extraction (Doc.to_dict(), optionally with chunks) into portable formats.

Every format is fed by blocks(): the same reading-order walk, so no format silently drops content.
Elements a readable format leaves out on purpose (e.g. a corrupted text layer superseded by OCR) are listed
in `omitted` and printed in each format's report section; JSON/JSONL/CSV always carry every element.
"""
import csv
import html
import json
from pathlib import Path

CONTAINER_PARENTS = {"slide", "group", "cell"}
SKIP = {"row", "cell", "link", "image_text", "slide", "group"}
FORMATS = ["json", "jsonl", "csv", "txt", "md", "html", "docx", "xlsx", "pdf"]
NOTES = {
    "json": "Complete: every element with hierarchy, metadata, reviews, report; chunks if vectorized.",
    "jsonl": "Complete: one element per line (elements.jsonl), one chunk per line (chunks.jsonl).",
    "csv": "Complete text and metadata, flat: one row per element (tables as row/cell rows) and per chunk.",
    "txt": "Readable text with page markers and report; no per-element metadata (see JSON).",
    "md": "Headings, lists, tables, image text, page markers, report; element metadata in JSON.",
    "html": "Readable; element ids, sources and status kept as attributes.",
    "docx": "Editable reconstruction: headings, lists, tables, page markers, report.",
    "xlsx": "Sheets: elements, chunks, every table as its own sheet, report.",
    "pdf": "Readable report with page references (Bangla glyphs render; copy-paste text may be imperfect).",
}


def blocks(data: dict) -> tuple[list[dict], list[dict]]:
    els = data["elements"]
    byid = {e["id"]: e for e in els}
    kids: dict = {}
    for e in els:
        if e["parent_id"]:
            kids.setdefault(e["parent_id"], []).append(e)
    out, omitted = [], []
    for e in els:
        parent = byid.get(e["parent_id"]) if e["parent_id"] else None
        if e["type"] in SKIP or (parent and parent["type"] not in CONTAINER_PARENTS):
            continue
        if e["attrs"].get("superseded_by_ocr"):
            omitted.append({"id": e["id"], "page": e["page"], "reason": "corrupted text layer, replaced by OCR text"})
            continue
        b = {"kind": e["type"], "id": e["id"], "text": e["text"].strip(), "page": e["page"], "section": e["section"],
             "source": e["source"], "status": e["status"], "issues": e["issues"], "attrs": e["attrs"],
             "links": [(k["text"], k["attrs"].get("url")) for k in kids.get(e["id"], []) if k["type"] == "link"]}
        if e["type"] in ("table", "sheet"):
            b["rows"] = [{"header": bool(r["attrs"].get("is_header")), "hidden": bool(r["attrs"].get("hidden")),
                          "cells": [c["text"] for c in sorted((c for c in kids.get(r["id"], []) if c["type"] == "cell"),
                                                              key=lambda c: c["position"].get("col", 0))] or [r["text"]]}
                         for r in kids.get(e["id"], []) if r["type"] == "row"]
            b["text"] = e["text"] if e["type"] == "sheet" else ""
        elif e["type"] == "image":
            b["image_text"] = "\n".join(k["text"] for k in kids.get(e["id"], []) if k["type"] == "image_text")
        elif not b["text"]:
            continue
        out.append(b)
    return out, omitted


def _report_lines(data: dict, omitted: list) -> list[str]:
    r = data["report"]
    lines = [f"Status: {r.get('status')}  Coverage: {r.get('coverage')}  Confidence: {r.get('confidence')}",
             f"Units: {r.get('units_total')}  OK: {len(r.get('units_ok', []))}  Partial: {r.get('units_partial')}"]
    lines += [f"Failed: {u}" for u in r.get("units_failed", [])]
    lines += [f"Missing: {m}" for m in r.get("missing", [])]
    lines += [f"Warning: {w}" for w in r.get("warnings", [])]
    lines += [f"Omitted from readable formats: {o['id']} (page {o['page']}): {o['reason']}" for o in omitted]
    return lines


def _flag(b) -> str:
    return f" [uncertain: {', '.join(b['issues']) or 'low OCR confidence'}]" if b["status"] == "uncertain" else ""


def _paged(bl):
    """Yield (new_page_or_None, block)."""
    page = None
    for b in bl:
        if b["page"] is not None and b["page"] != page:
            page = b["page"]
            yield page, b
        else:
            yield None, b


def to_txt(data: dict) -> str:
    bl, omitted = blocks(data)
    out = []
    for page, b in _paged(bl):
        if page:
            out.append(f"\n===== page {page} =====")
        if b.get("rows") is not None:
            out.append((f"[sheet {b['text']}]\n" if b["kind"] == "sheet" else "") +
                       "\n".join(" | ".join(r["cells"]) for r in b["rows"]))
        elif b["kind"] == "image":
            out.append(f"[image p.{b['page']}]" + (f"\n{b['image_text']}" if b["image_text"] else ""))
        else:
            prefix = {"title": "# ", "heading": "## ", "list_item": "- "}.get(b["kind"], "")
            out.append(prefix + b["text"] + _flag(b) + "".join(f"\n  link: {t} <{u}>" for t, u in b["links"]))
    out.append("\n===== extraction report =====\n" + "\n".join(_report_lines(data, omitted)))
    return "\n\n".join(out).strip() + "\n"


def _md_cell(s: str) -> str:
    return s.replace("|", "\\|").replace("\n", "<br>")


def to_md(data: dict) -> str:
    bl, omitted = blocks(data)
    out = [f"# {data['document']['file']}", f"*Document ID {data['document']['id']}, format {data['document']['format']}*"]
    for page, b in _paged(bl):
        if page:
            out.append(f"---\n*Page {page}*")
        k = b["kind"]
        if b.get("rows") is not None:
            rows = b["rows"]
            width = max(len(r["cells"]) for r in rows) if rows else 1
            head = rows[0]["cells"] if rows and rows[0]["header"] else [""] * width
            body = rows[1:] if rows and rows[0]["header"] else rows
            t = [("**Sheet: " + b["text"] + "**\n\n" if k == "sheet" else ""),
                 "| " + " | ".join(_md_cell(c) for c in head + [""] * (width - len(head))) + " |",
                 "|" + "---|" * width]
            t += ["| " + " | ".join(_md_cell(c) for c in r["cells"] + [""] * (width - len(r["cells"]))) + " |" for r in body]
            out.append("\n".join(t))
        elif k == "image":
            out.append(f"> **Image** (page {b['page']}, bbox {b['attrs'].get('bbox') or ''})"
                       + ("\n> " + b["image_text"].replace("\n", "\n> ") if b["image_text"] else ""))
        elif k == "title":
            out.append(f"# {b['text']}")
        elif k == "heading":
            out.append("#" * min(6, (b["attrs"].get("level") or 1) + 1) + " " + b["text"].replace("\n", " "))
        elif k == "list_item":
            out.append("  " * (b["attrs"].get("level") or 0) + "- " + b["text"].replace("\n", " ") + _flag(b))
        elif k == "code":
            out.append(f"```\n{b['text']}\n```")
        elif k in ("header", "footer"):
            out.append(f"<small>{k}: {html.escape(b['text'])}</small>")
        else:
            out.append(b["text"] + _flag(b))
        out += [f"[{t or u}]({u})" for t, u in b["links"] if u]
    out.append("---\n## Extraction report\n\n" + "\n".join(f"- {line}" for line in _report_lines(data, omitted)))
    return "\n\n".join(out) + "\n"


CSS = ("body{font-family:'Noto Sans Bengali','Noto Sans',sans-serif;max-width:900px;margin:2em auto;line-height:1.5}"
       "table{border-collapse:collapse;margin:.5em 0}td,th{border:1px solid #999;padding:2px 6px;vertical-align:top}"
       ".page{color:#666;border-top:1px solid #ccc;margin-top:1.5em;font-size:.85em}.uncertain{background:#fff3cd}"
       ".meta{color:#666;font-size:.8em}figure{border:1px dashed #aaa;padding:.5em;margin:.5em 0}")


def to_html(data: dict, for_pdf: bool = False) -> str:
    bl, omitted = blocks(data)
    e = html.escape
    out = [f"<h1>{e(data['document']['file'])}</h1><p class='meta'>Document ID {e(data['document']['id'])}</p>"]
    for page, b in _paged(bl):
        if page:
            out.append(f"<p class='page'>Page {page}</p>")
        attrs = f"id='{e(b['id'])}' title='{e(b['source'])}'" + (" class='uncertain'" if b["status"] == "uncertain" else "")
        k = b["kind"]
        if b.get("rows") is not None:
            rows = "".join("<tr>" + "".join(f"<{'th' if r['header'] else 'td'}>{e(c)}</{'th' if r['header'] else 'td'}>"
                                            for c in r["cells"]) + "</tr>" for r in b["rows"])
            cap = f"<caption>Sheet: {e(b['text'])}</caption>" if k == "sheet" else ""
            out.append(f"<table {attrs}>{cap}{rows}</table>")
        elif k == "image":
            out.append(f"<figure {attrs}><figcaption>Image, page {b['page']}</figcaption>"
                       f"<p>{e(b['image_text']).replace(chr(10), '<br>')}</p></figure>")
        elif k in ("title", "heading"):
            lvl = 1 if k == "title" else min(6, (b["attrs"].get("level") or 1) + 1)
            out.append(f"<h{lvl} {attrs}>{e(b['text'])}</h{lvl}>")
        elif k == "list_item":
            out.append(f"<ul><li {attrs}>{e(b['text'])}</li></ul>")
        elif k == "code":
            out.append(f"<pre {attrs}>{e(b['text'])}</pre>")
        else:
            out.append(f"<p {attrs}>{e(b['text']).replace(chr(10), '<br>')}{e(_flag(b))}</p>")
        out += [f"<p class='meta'>link: <a href='{e(u)}'>{e(t or u)}</a></p>" for t, u in b["links"] if u]
    out.append("<h2>Extraction report</h2><ul>" + "".join(f"<li>{e(x)}</li>" for x in _report_lines(data, omitted)) + "</ul>")
    style = "" if for_pdf else f"<style>{CSS}</style>"
    return f"<!doctype html><html><head><meta charset='utf-8'><title>{e(data['document']['file'])}</title>{style}</head><body>{''.join(out)}</body></html>"


def to_pdf(data: dict, path: Path):
    import pymupdf
    # Linux: fonts-noto-core package; Mac/Windows: models/fonts (see setup.md).
    local = Path(__file__).resolve().parent.parent / "models" / "fonts"
    fonts = str(local) if (local / "NotoSansBengali-Regular.ttf").exists() else "/usr/share/fonts/truetype/noto"
    css = ("@font-face {font-family: bn; src: url(NotoSansBengali-Regular.ttf);} "
           "body {font-family: bn, sans-serif; font-size: 10pt;} " + CSS.split("body{", 1)[1].split("}", 1)[1])
    story = pymupdf.Story(to_html(data, for_pdf=True), user_css=css, archive=pymupdf.Archive(fonts))
    writer = pymupdf.DocumentWriter(str(path))
    rect = pymupdf.paper_rect("a4")
    where = rect + (40, 40, -40, -40)
    more = True
    while more:
        dev = writer.begin_page(rect)
        more, _ = story.place(where)
        story.draw(dev)
        writer.end_page()
    writer.close()


def to_docx(data: dict, path: Path):
    import docx
    bl, omitted = blocks(data)
    d = docx.Document()
    d.core_properties.title = data["document"]["file"]
    d.add_heading(data["document"]["file"], 0)
    for page, b in _paged(bl):
        if page:
            d.add_paragraph().add_run(f"— page {page} —").italic = True
        k = b["kind"]
        if b.get("rows") is not None:
            if k == "sheet":
                d.add_paragraph().add_run(f"Sheet: {b['text']}").bold = True
            rows = b["rows"]
            if rows:
                t = d.add_table(rows=len(rows), cols=max(len(r["cells"]) for r in rows))
                t.style = "Table Grid"
                for ri, r in enumerate(rows):
                    for ci, c in enumerate(r["cells"]):
                        t.cell(ri, ci).text = c
                        if r["header"]:
                            for run in t.cell(ri, ci).paragraphs[0].runs:
                                run.bold = True
        elif k == "image":
            p = d.add_paragraph()
            p.add_run(f"[Image, page {b['page']}] ").italic = True
            p.add_run(b["image_text"])
        elif k == "title":
            d.add_heading(b["text"], 1)
        elif k == "heading":
            d.add_heading(b["text"], min(9, (b["attrs"].get("level") or 1) + 1))
        elif k == "list_item":
            d.add_paragraph(b["text"] + _flag(b), style="List Bullet")
        else:
            d.add_paragraph(b["text"] + _flag(b))
        for t_, u in b["links"]:
            if u:
                d.add_paragraph(f"link: {t_} <{u}>")
    d.add_heading("Extraction report", 1)
    for line in _report_lines(data, omitted):
        d.add_paragraph(line, style="List Bullet")
    d.save(str(path))


_ECOLS = ["id", "type", "page", "section", "status", "issues", "lang", "parent_id", "method", "source", "text"]
_CCOLS = ["id", "type", "pages", "section", "status", "lang", "parent_id", "element_ids", "sources", "text"]


def _erow(e):
    return [e["id"], e["type"], e["page"], e["section"], e["status"], ",".join(e["issues"]), e["lang"], e["parent_id"],
            e["method"], e["source"], e["text"]]


def _crow(c):
    return [c["id"], c["type"], ",".join(map(str, c["pages"])), c["section"], c["status"], c["lang"], c["parent_id"],
            ",".join(c["element_ids"]), " ".join(c["sources"]), c["text"]]


def to_xlsx(data: dict, chunks: list | None, path: Path):
    import openpyxl
    from openpyxl.utils.exceptions import IllegalCharacterError
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "elements"

    def put(sheet, row):
        try:
            sheet.append(row)
        except IllegalCharacterError:  # control chars Excel rejects: keep the row, escape the bad characters
            sheet.append([json.dumps(v, ensure_ascii=False)[1:-1] if isinstance(v, str) else v for v in row])

    put(ws, _ECOLS)
    for e in data["elements"]:
        put(ws, _erow(e))
    if chunks:
        cs = wb.create_sheet("chunks")
        put(cs, _CCOLS)
        for c in chunks:
            put(cs, _crow(c))
    bl, omitted = blocks(data)
    n = 0
    for b in bl:
        if b.get("rows") is not None:
            n += 1
            t = wb.create_sheet(f"table{n}_p{b['page'] or ''}"[:31])
            put(t, [f"source: {b['source']}", f"section: {b['section'] or ''}"])
            for r in b["rows"]:
                put(t, r["cells"])
    rep = wb.create_sheet("report")
    for line in _report_lines(data, omitted):
        put(rep, [line])
    wb.save(str(path))


def write(data: dict, chunks: dict | None, outdir: Path, formats: list[str]) -> list[dict]:
    """Write the requested formats into outdir. Returns [{name, format, note}] for the manifest."""
    outdir.mkdir(parents=True, exist_ok=True)
    files = []

    def add(name, fmt):
        files.append({"name": name, "format": fmt, "note": NOTES[fmt]})

    cl = (chunks or {}).get("chunks") or []
    for fmt in formats:
        if fmt == "json":
            (outdir / "extraction.json").write_text(json.dumps(data, ensure_ascii=False, indent=1, default=str))
            add("extraction.json", fmt)
            if chunks:
                (outdir / "chunks.json").write_text(json.dumps(chunks, ensure_ascii=False, indent=1, default=str))
                add("chunks.json", fmt)
        elif fmt == "jsonl":
            with open(outdir / "elements.jsonl", "w") as f:
                for e in data["elements"]:
                    f.write(json.dumps(e, ensure_ascii=False, default=str) + "\n")
            add("elements.jsonl", fmt)
            if cl:
                with open(outdir / "chunks.jsonl", "w") as f:
                    for c in cl:
                        f.write(json.dumps({k: v for k, v in c.items() if k != "embed_text"}, ensure_ascii=False) + "\n")
                add("chunks.jsonl", fmt)
        elif fmt == "csv":
            with open(outdir / "elements.csv", "w", newline="", encoding="utf-8-sig") as f:
                w = csv.writer(f)
                w.writerow(_ECOLS)
                w.writerows(_erow(e) for e in data["elements"])
            add("elements.csv", fmt)
            if cl:
                with open(outdir / "chunks.csv", "w", newline="", encoding="utf-8-sig") as f:
                    w = csv.writer(f)
                    w.writerow(_CCOLS)
                    w.writerows(_crow(c) for c in cl)
                add("chunks.csv", fmt)
        elif fmt == "txt":
            (outdir / "extraction.txt").write_text(to_txt(data))
            add("extraction.txt", fmt)
        elif fmt == "md":
            (outdir / "extraction.md").write_text(to_md(data))
            add("extraction.md", fmt)
        elif fmt == "html":
            (outdir / "extraction.html").write_text(to_html(data))
            add("extraction.html", fmt)
        elif fmt == "docx":
            to_docx(data, outdir / "extraction.docx")
            add("extraction.docx", fmt)
        elif fmt == "xlsx":
            to_xlsx(data, cl, outdir / "extraction.xlsx")
            add("extraction.xlsx", fmt)
        elif fmt == "pdf":
            to_pdf(data, outdir / "extraction.pdf")
            add("extraction.pdf", fmt)
        else:
            raise ValueError(f"unknown format {fmt!r}")
    return files
