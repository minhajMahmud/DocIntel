"""Accuracy-first document extraction: PDF (native + scanned), Office, raster images, text formats."""
import os
import subprocess
import tempfile

from . import docx_, pdf, pptx_, text, xlsx
from .model import Doc

EXTRACTORS = {".pdf": pdf.extract, ".docx": docx_.extract, ".xlsx": xlsx.extract, ".xlsm": xlsx.extract,
              ".pptx": pptx_.extract}
IMAGES = (".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp")
EXTRACTORS |= {e: (lambda p, f=e[1:]: pdf.extract(p, fmt=f)) for e in IMAGES}
EXTRACTORS |= {e: (lambda p, f=e[1:]: text.extract(p, f)) for e in
               (".txt", ".md", ".markdown", ".csv", ".tsv", ".json", ".xml", ".html", ".htm")}
LEGACY = {".doc": "docx", ".xls": "xlsx", ".ppt": "pptx"}


def convert(path: str, target: str, outdir: str) -> str:
    """LibreOffice headless conversion; returns the converted file path."""
    # Own profile dir so a running desktop LibreOffice instance can't block the headless one.
    profile = f"-env:UserInstallation=file://{outdir}/lo-profile"
    p = subprocess.run(["soffice", profile, "--headless", "--convert-to", target, "--outdir", outdir, path],
                       capture_output=True, text=True, timeout=300)
    out = os.path.join(outdir, os.path.splitext(os.path.basename(path))[0] + "." + target.split(":")[0])
    if not os.path.exists(out):
        raise RuntimeError(f"LibreOffice conversion failed: {p.stderr.strip() or p.stdout.strip()}")
    return out


def extract(path: str, progress=None) -> Doc:
    """progress(i, n) is called per page for PDFs and images (long OCR jobs report real progress)."""
    ext = os.path.splitext(path)[1].lower()
    if ext in LEGACY and os.path.isfile(path):
        with tempfile.TemporaryDirectory() as tmp:
            try:
                conv = convert(path, LEGACY[ext], tmp)
            except Exception as e:
                d = Doc(path, ext[1:])
                d.report.units_failed.append({"unit": "file", "error": repr(e)})
                d.finish(None)
                return d
            d = EXTRACTORS["." + LEGACY[ext]](conv)
        # Report against the original upload, not the temp file.
        orig = Doc(path, ext[1:])
        d.path, d.name, d.fmt, d.id = path, orig.name, ext[1:], orig.id
        d.report.file, d.report.doc_id, d.report.format = orig.name, orig.id, ext[1:]
        for e in d.elements:
            e.doc_id = d.id
            e.id = d.id + e.id[e.id.index(":"):]
            e.parent_id = d.id + e.parent_id[e.parent_id.index(":"):] if e.parent_id else None
            e.source = orig.name + e.source[e.source.index("#"):] if "#" in e.source else orig.name
            e.method = f"libreoffice->{LEGACY[ext]}+{e.method}"
        d.report.warnings.append(f"converted {ext} to {LEGACY[ext]} with LibreOffice before extraction")
        return d
    if ext not in EXTRACTORS or not os.path.isfile(path):
        # Never skip silently: unsupported or unreadable input still yields a failed report.
        d = Doc(path, ext.lstrip(".") or "unknown")  # records the OSError itself if the file is unreadable
        if not d.report.units_failed:
            d.report.units_failed.append({"unit": "file", "error": f"unsupported format {ext!r}"})
        d.finish(None)
        return d
    if progress and EXTRACTORS[ext] is pdf.extract:
        return pdf.extract(path, progress=progress)
    if progress and ext in IMAGES:
        return pdf.extract(path, fmt=ext[1:], progress=progress)
    return EXTRACTORS[ext](path)
