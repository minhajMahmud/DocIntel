"""Plain-text family: TXT, Markdown, CSV, JSON, XML, HTML. Source chars = decoded file text."""
import csv
import io
import json
import re

from lxml import etree, html

from .model import Doc

M = "docintel.text"


def _read(d: Doc) -> str | None:
    raw = open(d.path, "rb").read()
    for enc in ("utf-8-sig", "utf-16"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    d.report.warnings.append("not valid UTF-8/UTF-16; decoded with replacement characters")
    return raw.decode("utf-8", errors="replace")


def _nows(s: str) -> int:
    return len(re.sub(r"\s", "", s))


def extract(path: str, fmt: str) -> Doc:
    d = Doc(path, fmt)
    if d.report.units_failed:
        d.finish(None)
        return d
    try:
        text = _read(d)
        d.report.units_total = 1
        source = {"txt": _txt, "md": _md, "markdown": _md, "csv": _csv, "tsv": _csv, "json": _json,
                  "xml": _xml, "html": _html, "htm": _html}[fmt](d, text)
        d.report.units_ok.append(1)
        d.finish(source)
    except Exception as e:
        d.report.units_failed.append({"unit": "file", "error": repr(e)})
        d.finish(None)
    return d


def _paragraphs(text: str):
    """Yield (first_line_no, block) for blank-line separated blocks."""
    start, lines = None, []
    for i, ln in enumerate(text.splitlines(), 1):
        if ln.strip():
            start = start or i
            lines.append(ln)
        elif lines:
            yield start, "\n".join(lines)
            start, lines = None, []
    if lines:
        yield start, "\n".join(lines)


def _txt(d: Doc, text: str) -> int:
    for i, (ln, block) in enumerate(_paragraphs(text)):
        d.add("paragraph", block, position={"line": ln, "order": i}, method=M, locator=f"line={ln}")
    return _nows(text)


def _md(d: Doc, text: str) -> int:
    lines = text.splitlines()
    i, order, markup = 0, 0, 0
    para: list = []
    pstart = 0

    def flush():
        nonlocal para, order
        if para:
            d.add("paragraph", "\n".join(para), position={"line": pstart, "order": order}, method=M, locator=f"line={pstart}")
            order += 1
            para = []

    while i < len(lines):
        ln = lines[i]
        n = i + 1
        if m := re.match(r"^(#{1,6})\s+(.*?)\s*#*\s*$", ln):
            flush()
            markup += _nows(ln) - _nows(m.group(2))
            d.add("heading" if len(m.group(1)) > 1 or order else "title", m.group(2), position={"line": n, "order": order},
                  method=M, locator=f"line={n}", attrs={"level": len(m.group(1))})
            order += 1
        elif m := re.match(r"^(```|~~~)(.*)$", ln):
            flush()
            fence, lang, body = m.group(1), m.group(2).strip(), []
            i += 1
            while i < len(lines) and not lines[i].startswith(fence):
                body.append(lines[i])
                i += 1
            markup += _nows(ln) + (_nows(lines[i]) if i < len(lines) else 0)
            if body:
                d.add("code", "\n".join(body), position={"line": n, "order": order}, method=M, locator=f"line={n}",
                      attrs={"lang": lang or None})
                order += 1
        elif re.match(r"^\s*\|.*\|\s*$", ln):
            flush()
            rows = []
            while i < len(lines) and re.match(r"^\s*\|.*\|\s*$", lines[i]):
                rows.append(lines[i])
                i += 1
            i -= 1
            markup += _md_table(d, rows, n, order)
            order += 1
        elif m := re.match(r"^(\s*)([-*+]|\d+[.)])\s+(.*)$", ln):
            flush()
            markup += _nows(m.group(2))
            d.add("list_item", m.group(3), position={"line": n, "order": order}, method=M, locator=f"line={n}",
                  attrs={"level": len(m.group(1)) // 2, "marker": m.group(2)})
            order += 1
        elif not ln.strip():
            flush()
        else:
            if not para:
                pstart = n
            para.append(ln)
        i += 1
    flush()
    return _nows(text) - markup


def _md_table(d: Doc, rows: list[str], line: int, order: int) -> int:
    cells = [[c.strip() for c in r.strip().strip("|").split("|")] for r in rows]
    sep = [i for i, r in enumerate(cells) if all(re.fullmatch(r":?-{2,}:?", c) for c in r if c)]
    markup = sum(_nows(r) - sum(_nows(c) for c in rc) for r, rc in zip(rows, cells))
    markup += sum(sum(_nows(c) for c in cells[i]) for i in sep)
    cells = [r for i, r in enumerate(cells) if i not in sep]
    header = cells[0] if sep else None
    t = d.add("table", "\n".join(rows), position={"line": line, "order": order}, method=M, locator=f"line={line}",
              attrs={"n_rows": len(cells), "n_cols": max(map(len, cells)), "header": header})
    for ri, row in enumerate(cells):
        r = d.add("row", " | ".join(row), parent=t, position={"row": ri}, method=M, locator=f"line={line}&row={ri}",
                  attrs={"is_header": header is not None and ri == 0})
        for ci, c in enumerate(row):
            d.add("cell", c, parent=r, position={"row": ri, "col": ci}, method=M, locator=f"line={line}&row={ri}&col={ci}",
                  attrs={"column": header[ci] if header and ri and ci < len(header) else None})
    return markup


def _csv(d: Doc, text: str) -> int:
    try:
        dialect = csv.Sniffer().sniff(text[:20000], delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel_tab if d.fmt == "tsv" else csv.excel
    rows = list(csv.reader(io.StringIO(text), dialect))
    header = rows[0] if rows else []
    t = d.add("sheet", d.name, page=1, method=M, locator="table", attrs={"n_rows": len(rows), "delimiter": dialect.delimiter})
    source = 0
    for ri, row in enumerate(rows, 1):
        if not any(c.strip() for c in row):
            continue
        txt = " | ".join(row) if ri == 1 else " | ".join(
            f"{header[ci] if ci < len(header) else ci + 1}: {c}" for ci, c in enumerate(row) if c.strip())
        r = d.add("row", txt, parent=t, page=1, position={"row": ri}, method=M, locator=f"row={ri}",
                  attrs={"is_header": ri == 1})
        for ci, c in enumerate(row):
            if c.strip():
                d.add("cell", c, parent=r, page=1, position={"row": ri, "col": ci + 1}, method=M,
                      locator=f"row={ri}&col={ci + 1}", attrs={"column": header[ci] if ri > 1 and ci < len(header) else None})
                source += _nows(c)
    return source  # field contents only: delimiters and quotes are syntax


def _json(d: Doc, text: str) -> int:
    data = json.loads(text)
    n = 0

    def walk(v, path):
        nonlocal n
        if isinstance(v, dict):
            for k, x in v.items():
                walk(x, f"{path}.{k}" if path else k)
        elif isinstance(v, list):
            for i, x in enumerate(v):
                walk(x, f"{path}[{i}]")
        elif v is not None and str(v).strip():
            s = str(v)
            d.add("paragraph", f"{path}: {s}", position={"path": path}, method=M, locator=f"path={path}",
                  attrs={"path": path, "value_type": type(v).__name__})
            n += _nows(f"{path}: {s}")
    walk(data, "")
    return n  # leaf values with their key path; structure punctuation is syntax


def _xml(d: Doc, text: str) -> int:
    root = etree.fromstring(text.encode())
    tree = root.getroottree()
    n = 0
    for el in root.iter():
        if not isinstance(el.tag, str):
            continue
        path = tree.getpath(el)
        for k, v in el.attrib.items():
            if v.strip():
                d.add("paragraph", f"{path}/@{k}: {v}", method=M, locator=f"xpath={path}/@{k}", attrs={"path": f"{path}/@{k}"})
                n += _nows(f"{path}/@{k}: {v}")
        if el.text and el.text.strip():
            d.add("paragraph", f"{path}: {el.text.strip()}", method=M, locator=f"xpath={path}", attrs={"path": path})
            n += _nows(f"{path}: {el.text.strip()}")
        if el.tail and el.tail.strip() and el.getparent() is not None:
            p = tree.getpath(el.getparent())
            d.add("paragraph", f"{p}: {el.tail.strip()}", method=M, locator=f"xpath={p}", attrs={"path": p, "tail": True})
            n += _nows(f"{p}: {el.tail.strip()}")
    return n


_BLOCK = {"p", "div", "li", "pre", "blockquote", "td", "th", "dd", "dt", "figcaption", "caption", "section", "article"}


def _html(d: Doc, text: str) -> int:
    doc = html.fromstring(text)
    for bad in doc.xpath("//script|//style|//noscript|//template"):
        bad.drop_tree()
    title = doc.findtext(".//title")
    if title and title.strip():
        d.meta["title"] = title.strip()
    body = doc.find("body") if doc.find("body") is not None else doc
    order = 0

    def text_of(el):
        return re.sub(r"[ \t]+", " ", el.text_content()).strip()

    def walk(el):
        nonlocal order
        for ch in el:
            if not isinstance(ch.tag, str):
                continue
            tag = ch.tag.lower()
            if re.fullmatch(r"h[1-6]", tag):
                if text_of(ch):
                    d.add("heading", text_of(ch), position={"order": order}, method=M, locator=f"order={order}",
                          attrs={"level": int(tag[1])})
                    order += 1
            elif tag == "table":
                _html_table(d, ch, order)
                order += 1
            elif tag == "img":
                d.add("image", ch.get("alt", ""), position={"order": order}, method=M, locator=f"order={order}",
                      attrs={"src": ch.get("src"), "alt": ch.get("alt")})
            elif tag in ("pre", "code") and text_of(ch):
                d.add("code", ch.text_content(), position={"order": order}, method=M, locator=f"order={order}")
                order += 1
            elif tag in _BLOCK and not any(isinstance(g.tag, str) and (g.tag.lower() in _BLOCK | {"table", "ul", "ol"}
                                                                        or re.fullmatch(r"h[1-6]", g.tag.lower()))
                                           for g in ch.iterdescendants()):
                t = text_of(ch)
                if t:
                    el_ = d.add("list_item" if tag == "li" else "caption" if tag in ("figcaption", "caption") else "paragraph",
                                t, position={"order": order}, method=M, locator=f"order={order}")
                    for a in ch.iter("a"):
                        if a.get("href"):
                            d.add("link", text_of(a), parent=el_, method=M, locator=f"order={order}", attrs={"url": a.get("href")})
                    order += 1
            else:
                if ch.text and ch.text.strip() and tag not in ("ul", "ol"):
                    d.add("paragraph", ch.text.strip(), position={"order": order}, method=M, locator=f"order={order}")
                    order += 1
                walk(ch)
            if ch.tail and ch.tail.strip():
                d.add("paragraph", ch.tail.strip(), position={"order": order}, method=M, locator=f"order={order}")
                order += 1

    if body.text and body.text.strip():
        d.add("paragraph", body.text.strip(), method=M, locator="order=0")
    walk(body)
    return _nows(body.text_content())


def _html_table(d: Doc, tbl, order: int):
    rows = tbl.xpath(".//tr")
    grid = [[re.sub(r"\s+", " ", c.text_content()).strip() for c in r.xpath("./td|./th")] for r in rows]
    has_th = bool(rows) and bool(rows[0].xpath("./th"))
    header = grid[0] if has_th else None
    t = d.add("table", "\n".join("| " + " | ".join(r) + " |" for r in grid), position={"order": order}, method=M,
              locator=f"order={order}", attrs={"n_rows": len(grid), "header": header})
    for ri, row in enumerate(grid):
        r = d.add("row", " | ".join(row), parent=t, position={"row": ri}, method=M, locator=f"order={order}&row={ri}",
                  attrs={"is_header": has_th and ri == 0})
        for ci, c in enumerate(row):
            if c:
                d.add("cell", c, parent=r, position={"row": ri, "col": ci}, method=M, locator=f"order={order}&row={ri}&col={ci}",
                      attrs={"column": header[ci] if header and ri and ci < len(header) else None})
    cap = tbl.find("caption")
    if cap is not None and cap.text_content().strip():
        d.add("caption", cap.text_content().strip(), parent=t, method=M, locator=f"order={order}&caption")
