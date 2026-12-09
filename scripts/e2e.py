"""End-to-end acceptance: build 9 known documents, upload each once, and let the server run the whole pipeline
(validate -> extract/OCR -> verify -> normalize -> chunk -> embed -> store -> verify index) with no further calls.

Usage: .venv/bin/python scripts/e2e.py [http://127.0.0.1:8000]
Each fixture plants one fact on a known page; the search for it must return that document and page in the top 3,
and the document must reach RAG_READY or NEEDS_REVIEW with every index check passed. Real Qdrant, real model.
"""
import glob
import json
import os
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

import docx
import openpyxl
import pymupdf
from pptx import Presentation
from pptx.util import Inches

API = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
COLL = f"e2e_{int(time.time())}"
TRUTH = {}  # fixture -> exact text placed on the OCR'd page, for character error rate (CER)
BN_FONT = glob.glob("/usr/share/fonts/truetype/noto/NotoSansBengali-Regular.ttf")[0]
BN_CSS = "@font-face {font-family: bn; src: url(NotoSansBengali-Regular.ttf);} body {font-family: bn; font-size: 13pt}"


def call(method, path, body=None, files=None, form=None):
    if files:
        boundary = "e2eboundary"
        data = b""
        for k, v in (form or {}).items():
            data += f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode()
        for f in files:
            data += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"files\"; filename=\"{f.name}\"\r\n"
                     f"Content-Type: application/octet-stream\r\n\r\n").encode() + f.read_bytes() + b"\r\n"
        data += f"--{boundary}--\r\n".encode()
        headers = {"Content-Type": f"multipart/form-data; boundary={boundary}"}
    else:
        data = json.dumps(body).encode() if body is not None else None
        headers = {"Content-Type": "application/json"} if body is not None else {}
    if os.environ.get("DOCINTEL_ADMIN_TOKEN"):  # server started with an admin token
        headers["Authorization"] = f"Bearer {os.environ['DOCINTEL_ADMIN_TOKEN']}"
    req = urllib.request.Request(API + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=300) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"{method} {path}: {e.code} {e.read().decode()}") from None


def text_pdf(path, pages):
    doc = pymupdf.open()
    for title, body in pages:
        p = doc.new_page()
        p.insert_text((72, 80), title, fontsize=20)
        p.insert_textbox(pymupdf.Rect(72, 110, 520, 700), body, fontsize=11)
    doc.save(path)


def scan_page(page, path, dpi=200):
    """Rasterize a page and wrap the image as a PDF page: a scanned document with no text layer."""
    pix = page.get_pixmap(dpi=dpi)
    out = pymupdf.open()
    out.new_page(width=pix.w * 72 / dpi, height=pix.h * 72 / dpi).insert_image(out[0].rect, pixmap=pix)
    out.save(path)


def bangla_page(doc, html):
    p = doc.new_page()
    p.insert_htmlbox(pymupdf.Rect(72, 72, 520, 400), html, css=BN_CSS, archive=pymupdf.Archive(str(Path(BN_FONT).parent)))
    return p


def build(d: Path):
    fx = {}
    # 1. digital PDF: fact on page 2
    text_pdf(d / "digital.pdf", [
        ("Company Overview", "The company builds irrigation pumps for small farms in the northern districts. " * 3),
        ("Warranty Terms", "Every pump carries a warranty of 36 months from the date of installation. "
                           "Damage from flooding is not covered by the warranty."),
        ("Contact", "Customer support is open from Sunday to Thursday."),
    ])
    fx["digital.pdf"] = ("How long is the pump warranty?", 2, "36 months")

    # 2. scanned PDF: render a text page to an image, then wrap the image as a PDF page
    src = pymupdf.open()
    p = src.new_page()
    p.insert_text((72, 90), "Inspection Report", fontsize=22)
    p.insert_textbox(pymupdf.Rect(72, 120, 520, 400), "The bridge inspection found corrosion on the north pillar. "
                     "Repairs are scheduled to finish before the monsoon season.", fontsize=12)
    pix = p.get_pixmap(dpi=200)
    scan = pymupdf.open()
    scan.new_page(width=pix.w * 72 / 200, height=pix.h * 72 / 200).insert_image(scan[0].rect, pixmap=pix)
    scan.save(d / "scanned.pdf")
    fx["scanned.pdf"] = ("Where was corrosion found on the bridge?", 1, "north pillar")
    TRUTH["scanned.pdf"] = ("Inspection Report The bridge inspection found corrosion on the north pillar. "
                            "Repairs are scheduled to finish before the monsoon season.")

    # 3. Bangla PDF (native text, shaped by HarfBuzz): fact on page 1
    doc = pymupdf.open()
    p = doc.new_page()
    p.insert_htmlbox(pymupdf.Rect(72, 72, 520, 300),
                     "<h2>বার্ষিক প্রতিবেদন</h2><p>আমাদের বিদ্যালয়ে মোট পাঁচশত ছাত্র ছাত্রী পড়াশোনা করে। "
                     "বিদ্যালয়ের গ্রন্থাগারে তিন হাজার বই আছে।</p>",
                     css=BN_CSS, archive=pymupdf.Archive(str(Path(BN_FONT).parent)))
    doc.save(d / "bangla.pdf")
    fx["bangla.pdf"] = ("গ্রন্থাগারে কতটি বই আছে?", 1, "তিন হাজার")

    # 4. image (PNG)
    src = pymupdf.open()
    p = src.new_page()
    p.insert_text((72, 90), "Lab Notice", fontsize=22)
    p.insert_textbox(pymupdf.Rect(72, 120, 520, 400), "The microscope room will be closed for maintenance on Friday.", fontsize=12)
    p.get_pixmap(dpi=200).save(d / "notice.png")
    fx["notice.png"] = ("When is the microscope room closed?", 1, "Friday")
    TRUTH["notice.png"] = "Lab Notice The microscope room will be closed for maintenance on Friday."

    # 4b. Bangla scanned PDF and Bangla image (OCR with ben+eng)
    src = pymupdf.open()
    p = bangla_page(src, "<h2>নদী গবেষণা</h2><p>পদ্মা নদীর তীরে মোট বারোটি গ্রাম আছে। প্রতিটি গ্রামে একটি করে বিদ্যালয় আছে।</p>")
    scan_page(p, d / "bangla_scan.pdf")
    fx["bangla_scan.pdf"] = ("পদ্মা নদীর তীরে কতটি গ্রাম আছে?", 1, "বারোটি গ্রাম")
    TRUTH["bangla_scan.pdf"] = "নদী গবেষণা পদ্মা নদীর তীরে মোট বারোটি গ্রাম আছে। প্রতিটি গ্রামে একটি করে বিদ্যালয় আছে।"
    src = pymupdf.open()
    p = bangla_page(src, "<h2>হাসপাতাল নোটিশ</h2><p>শিশু বিভাগ প্রতি সোমবার বন্ধ থাকবে। জরুরি বিভাগ সবসময় খোলা।</p>")
    p.get_pixmap(dpi=200).save(d / "bangla_notice.png")
    fx["bangla_notice.png"] = ("শিশু বিভাগ কবে বন্ধ থাকে?", 1, "সোমবার")
    TRUTH["bangla_notice.png"] = "হাসপাতাল নোটিশ শিশু বিভাগ প্রতি সোমবার বন্ধ থাকবে। জরুরি বিভাগ সবসময় খোলা।"

    # 4c. WEBP image, and a PDF whose name lies about its type (format comes from the bytes)
    import cv2
    import numpy as np
    src = pymupdf.open()
    p = src.new_page()
    p.insert_text((72, 90), "Parking Rules", fontsize=22)
    p.insert_textbox(pymupdf.Rect(72, 120, 520, 400), "Visitors must park in the east lot after six in the evening.", fontsize=12)
    pix = p.get_pixmap(dpi=200)
    img = np.frombuffer(pix.samples, np.uint8).reshape(pix.h, pix.w, pix.n)[:, :, ::-1]
    (d / "parking.webp").write_bytes(cv2.imencode(".webp", img, [cv2.IMWRITE_WEBP_QUALITY, 95])[1].tobytes())
    fx["parking.webp"] = ("Where must visitors park in the evening?", 1, "east lot")
    TRUTH["parking.webp"] = "Parking Rules Visitors must park in the east lot after six in the evening."
    text_pdf(d / "memo.bin", [("Board Memo", "The annual general meeting will be held in the Sylhet office.")])
    fx["memo.bin"] = ("Where is the annual general meeting held?", 1, "Sylhet office")

    # 5. DOCX (no pages: page is null)
    w = docx.Document()
    w.add_heading("Travel Policy", 0)
    w.add_heading("Allowances", 1)
    w.add_paragraph("Staff travelling abroad receive a daily allowance of 80 dollars for meals.")
    t = w.add_table(rows=2, cols=2)
    t.cell(0, 0).text, t.cell(0, 1).text = "Grade", "Hotel limit"
    t.cell(1, 0).text, t.cell(1, 1).text = "Senior", "150 dollars"
    w.save(d / "policy.docx")
    fx["policy.docx"] = ("What is the daily meal allowance abroad?", None, "80 dollars")

    # 6. XLSX with two sheets: fact in a row of sheet 2
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Staff"
    ws.append(["Name", "Role"])
    ws.append(["Rahim", "Driver"])
    ws = wb.create_sheet("Inventory")
    ws.append(["Item", "Warehouse", "Quantity"])
    ws.append(["Solar panel", "Chattogram", 420])
    ws.append(["Battery", "Khulna", 75])
    wb.save(d / "inventory.xlsx")
    fx["inventory.xlsx"] = ("How many solar panels are in stock?", 2, "420")

    # 7. PPTX with three slides: fact on slide 2
    prs = Presentation()
    for title, body in [("Project Kickoff", "Goals and team introductions."),
                        ("Budget", "The approved budget for phase one is 2.5 million taka."),
                        ("Timeline", "Field work starts in January.")]:
        s = prs.slides.add_slide(prs.slide_layouts[1])
        s.shapes.title.text = title
        s.placeholders[1].text = body
    prs.save(d / "kickoff.pptx")
    fx["kickoff.pptx"] = ("What is the approved budget for phase one?", 2, "2.5 million taka")
    return fx


def external_api(ids: dict, fx: dict) -> list[str]:
    """What another RAG application sees: the documented /api/v1 surface through the example client."""
    sys.path.insert(0, str(Path(__file__).parent))
    from rag_client import DocIntel
    fails = []
    di = DocIntel(API, os.environ.get("DOCINTEL_ADMIN_TOKEN"))
    cfg = di.config()
    print(f"  v1 config: {cfg['embedding']['model']} {cfg['embedding']['dim']}-d, chunking {cfg['chunking']}")
    if COLL not in cfg["collections"] or not cfg["embedding"]["dim"]:
        fails.append("v1 integration config incomplete")
    ranks = []
    for name, (query, page, needle) in fx.items():
        res = di.retrieve(query, COLL, top_k=3)["results"]
        hit = next((h for h in res if h["document_id"] == ids[name] and needle in " ".join(h["text"].split())
                    and (page is None or page in h["pages"])), None)
        ranks.append(res.index(hit) + 1 if hit else None)
        if not hit or not all(hit[k] for k in ("chunk_id", "filename", "source_reference", "embedding_model")) \
                or (page and hit["page_number"] != page):
            fails.append(f"v1 retrieve {name}: missing hit or source metadata")
    found = [r for r in ranks if r]
    print(f"  v1 retrieve: {len(found)}/{len(ranks)} facts in top 3, MRR {sum(1 / r for r in found) / len(ranks):.3f}")
    doc = ids["digital.pdf"]
    st = di.status(doc)
    ch = di.chunks(doc)
    vec = di.vectors(doc, with_vectors=True)
    keys = {"chunk_id", "document_id", "text", "parent_chunk_id", "page_number", "section_title", "element_type",
            "source_reference", "language", "extraction_quality", "chunking_version"}
    print(f"  v1 digital.pdf: stage {st['stage']}, {ch['total']} chunks in Postgres, {len(vec['items'])} vectors "
          f"({len(vec['items'][0]['vector'])}-d)")
    if not st["rag_ready"] or ch["total"] != len(vec["items"]) or not keys <= set(ch["items"][0]):
        fails.append("v1 status/chunks/vectors disagree or chunk schema incomplete")
    # Retry from the failed stage: cancel a queued re-run, then resume; extraction must not run again.
    memo = ids["memo.bin"]
    extract_jobs = lambda: sum(1 for j in di.status(memo)["jobs"] if j["kind"] == "extract")
    n_extract = extract_jobs()
    di.process(doc)  # keeps the single worker busy, so memo's job is still queued when cancelled
    r = di.process(memo)
    call("POST", f"/api/documents/{memo}/cancel")
    di.wait_ready(doc)
    while any(j["status"] in ("queued", "running") for j in di.status(memo)["jobs"]):
        time.sleep(1)
    s = di.status(memo)
    print(f"  cancel: stage {s['stage']} ({s['stage_reason']}); resume from {r['resumed_from']}")
    if s["stage"] != "PROCESSING_FAILED" or "cancel" not in (s["stage_reason"] or ""):
        fails.append("cancel did not mark the document")
    r = di.process(memo)
    s = di.wait_ready(memo)
    if r["resumed_from"] != "chunking" or s["stage"] != "RAG_READY" or extract_jobs() != n_extract:
        fails.append(f"resume after cancel: {r} -> {s['stage']}, extraction reran: {extract_jobs() != n_extract}")
    # Vector deletion through the API, then reprocess back to ready.
    d = di.delete_vectors(memo)
    s, ch = di.status(memo), di.chunks(memo)
    print(f"  v1 delete vectors memo.bin: remaining {d['remaining_vectors']}, stage {s['stage']}, chunk rows {ch['total']}")
    if d["remaining_vectors"] or s["stage"] != "EXTRACTED" or ch["total"]:
        fails.append("v1 delete vectors left data behind")
    di.process(memo, COLL)
    if di.wait_ready(memo)["stage"] != "RAG_READY":
        fails.append("reprocess after vector deletion did not reach RAG_READY")
    return fails


def cer(ref: str, hyp: str) -> float:
    """Character error rate: Levenshtein distance / reference length, whitespace collapsed."""
    ref, hyp = " ".join(ref.split()), " ".join(hyp.split())
    prev = list(range(len(hyp) + 1))
    for i, a in enumerate(ref, 1):
        cur = [i]
        for j, b in enumerate(hyp, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (a != b)))
        prev = cur
    return prev[-1] / max(len(ref), 1)


def wait_stage(doc_id, timeout=900):
    t0 = time.time()
    while time.time() - t0 < timeout:
        d = call("GET", f"/api/documents/{doc_id}")
        if d["stage"] in ("RAG_READY", "NEEDS_REVIEW", "PROCESSING_FAILED") and not any(
                j and j["status"] in ("queued", "running") for j in d["jobs"].values()):
            return d
        time.sleep(1)
    raise TimeoutError(f"{doc_id} pipeline")


def wait(doc_id, kind, timeout=600):
    t0 = time.time()
    while time.time() - t0 < timeout:
        d = call("GET", f"/api/documents/{doc_id}")
        j = d["jobs"][kind]
        if j and j["status"] in ("completed", "failed"):
            return d, j
        time.sleep(1)
    raise TimeoutError(f"{doc_id} {kind}")


def main():
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        fx = build(d)
        failures = []
        ids = {}
        for name in fx:
            r = call("POST", "/api/documents/upload", files=[d / name], form={"collection": COLL})[0]
            assert "error" not in r, r
            ids[name] = r["id"]
            print(f"uploaded {name} -> {r['id']}{' (duplicate)' if r['duplicate'] else ''}")
        for name, doc_id in ids.items():
            doc, j = wait(doc_id, "extract")
            rep = doc["report"]
            print(f"  extract {name}: job {j['status']}, status {rep and rep.get('status')}, coverage {rep and rep.get('coverage')}")
            if j["status"] != "completed":
                failures.append(f"{name}: extraction {j['error']}")
                continue
            ext = call("GET", f"/api/documents/{doc_id}/extraction")
            if name in TRUTH:
                got = " ".join(e["norm"] for e in ext["elements"] if e["type"] in ("title", "heading", "paragraph"))
                c = cer(TRUTH[name], got)
                print(f"    OCR CER {name}: {c:.3f} ({len(TRUTH[name])} chars)")
                if c > 0.05:
                    failures.append(f"{name}: OCR character error rate {c:.3f} > 0.05")
            needle = fx[name][2]
            if not any(needle in e["norm"] for e in ext["elements"]):
                failures.append(f"{name}: expected text {needle!r} not in extraction")
        # No vectorize call: upload alone must take every document to a final stage.
        for name, doc_id in ids.items():
            doc = wait_stage(doc_id)
            j = doc["jobs"]["vectorize"] or {}
            v = doc["vector_report"] or {}
            ver = v.get("verification") or {}
            pts = call("GET", f"/api/collections/{COLL}/points?doc_id={doc_id}&limit=500")["points"]
            prof = (doc["report"] or {}).get("profile", {})
            print(f"  pipeline {name}: stage {doc['stage']}{' (' + doc['stage_reason'] + ')' if doc['stage_reason'] else ''}; "
                  f"{prof.get('kind')}, langs {prof.get('languages')}; {v.get('chunks')} chunks, {v.get('stored')} stored, "
                  f"{len(pts)} in Qdrant; checks {sum(c['ok'] for c in ver.get('checks', []))}/{len(ver.get('checks', []))}, "
                  f"test queries {ver.get('queries_ok')}/{len(ver.get('queries', []))}")
            if doc["stage"] not in ("RAG_READY", "NEEDS_REVIEW"):
                failures.append(f"{name}: stage {doc['stage']}: {doc['stage_reason']} {j.get('error')}")
                continue
            if not ver or not all(c["ok"] for c in ver["checks"]) or len(pts) != v.get("stored") or not pts:
                failures.append(f"{name}: index verification or vector count mismatch")
            stages = [x["stage"] for x in doc["stage_log"]]
            for want in ("UPLOADED", "VALIDATING", "CLASSIFYING", "VERIFYING_EXTRACTION", "PREPROCESSING", "NORMALIZING",
                         "CHUNKING", "VALIDATING_CHUNKS", "EMBEDDING", "VECTOR_STORING", "VERIFYING_INDEX"):
                if want not in stages:
                    failures.append(f"{name}: stage {want} never recorded")
        for name, (query, page, needle) in fx.items():
            res = call("POST", "/api/search", {"query": query, "collection": COLL, "limit": 5})["results"]
            top = res[:3]
            ok = next((h for h in top if h["doc_id"] == ids[name] and needle in " ".join(h["text"].split())
                       and (page is None or page in h["pages"]) and h["sources"] and h["filename"] == name), None)
            rank = top.index(ok) + 1 if ok else None
            print(f"  search {name}: {query!r} -> rank {rank}, sim {ok and ok['similarity']}, "
                  f"top1 {res[0]['filename'] if res else None} p{res[0]['pages'] if res else None}")
            if not ok:
                failures.append(f"{name}: query {query!r} did not return the source page in top 3")
        memo = call("GET", f"/api/documents/{ids['memo.bin']}")
        print(f"  format detection memo.bin: stored as .{memo['format']}")
        if memo["format"] != "pdf":
            failures.append(f"memo.bin (a PDF) detected as {memo['format']}")
        failures += external_api(ids, fx)
        ctx = call("POST", "/api/context", {"query": fx["digital.pdf"][0], "collection": COLL})
        cited = [c for c in ctx["citations"] if c["doc_id"] == ids["digital.pdf"]] if isinstance(ctx.get("citations"), list) else []
        print(f"  RAG context: {len(ctx['citations'])} citations, digital.pdf cited: {bool(cited)}")
        if "36 months" not in ctx["context"] or not cited:
            failures.append("RAG context for the warranty question lacks the fact or its citation")
        miss = call("POST", "/api/context", {"query": "What is the capital of Peru?", "collection": COLL})
        print(f"  unrelated query: {len(miss['citations'])} evidence passages")
        if miss["citations"]:
            failures.append("unrelated query returned passages above the evidence threshold")
        # Deleting a document must delete its vectors.
        victim = ids["notice.png"]
        call("DELETE", f"/api/documents/{victim}")
        left = call("GET", f"/api/collections/{COLL}/points?doc_id={victim}")["points"]
        print(f"  delete notice.png: {len(left)} points left")
        if left:
            failures.append("deleted document still has vectors")
        for doc_id in ids.values():
            if doc_id != victim:
                call("DELETE", f"/api/documents/{doc_id}")
        call("DELETE", f"/api/collections/{COLL}")
        print("\nPASS" if not failures else "\nFAIL\n- " + "\n- ".join(failures))
        sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
