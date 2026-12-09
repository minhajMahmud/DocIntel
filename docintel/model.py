"""Canonical document representation shared by every extractor."""
import hashlib
import re
import unicodedata
from dataclasses import asdict, dataclass, field

# Private-use chars show up when legacy Bangla fonts (e.g. SutonnyMJ) or broken CMaps are extracted.
_PUA = re.compile("[-]")
_BENGALI = re.compile("[ঀ-৿]")


def normalize(text: str) -> str:
    """NFC + whitespace collapse only: must never change meaning."""
    return re.sub(r"\s+", " ", unicodedata.normalize("NFC", text)).strip()


def text_issues(text: str) -> list[str]:
    issues = []
    if "�" in text:
        issues.append("replacement_char")
    if _PUA.search(text):
        issues.append("private_use_chars")
    # Latin letters glued to Bengali ones: a font's broken ToUnicode map, not real text.
    if re.search(r"[\u0980-\u09ff][\u00c0-\u024f]|[\u00c0-\u024f][\u0980-\u09ff]", text):
        issues.append("latin_in_bengali")
    # A Bengali dependent vowel/sign with no base letter before it means broken shaping/order.
    if re.search(r"(^|[^ঀ-৿])[া-ৌৗঁ-ঃ্]", text):
        issues.append("orphan_bengali_sign")
    return issues


def language(text: str) -> str:
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return "none"
    bn = sum(1 for c in letters if _BENGALI.match(c)) / len(letters)
    return "bn" if bn > 0.8 else "en" if bn < 0.2 else "mixed"


@dataclass
class Element:
    id: str
    doc_id: str
    type: str  # title|heading|paragraph|list_item|table|row|cell|image|caption|equation|footnote|header|footer|note|sheet|slide|link|code
    text: str  # original, as extracted
    norm: str  # normalized
    parent_id: str | None
    section: str | None  # nearest heading text
    page: int | None  # 1-based page / slide / sheet index
    position: dict  # bbox, order, row/col, ...
    method: str  # parser that produced it
    status: str = "extracted"  # extracted|uncertain|failed
    source: str = ""  # filename#locator
    attrs: dict = field(default_factory=dict)  # type-specific: level, formula, url, hidden, ...
    issues: list = field(default_factory=list)
    lang: str = "none"


@dataclass
class Report:
    file: str
    doc_id: str
    format: str
    units_total: int = 0  # pages / slides / sheets
    units_ok: list = field(default_factory=list)
    units_failed: list = field(default_factory=list)
    units_partial: list = field(default_factory=list)
    missing: list = field(default_factory=list)  # concrete evidence of content not captured
    warnings: list = field(default_factory=list)
    ocr: dict = field(default_factory=lambda: {"units": []})  # per-page OCR evidence: conf, low words, uncovered ink
    coverage: float | None = None  # extracted chars / source chars, measured independently
    status: str = "unknown"  # complete|complete_ocr|partial|failed (complete_ocr = confident OCR, no ground truth)
    confidence: float = 0.0
    profile: dict = field(default_factory=dict)  # document classification: kind, units, OCR units, languages


class Doc:
    """Builder that assigns stable IDs and section context while extractors walk a file."""

    def __init__(self, path: str, fmt: str):
        self.path, self.fmt = path, fmt
        self.name = path.rsplit("/", 1)[-1]
        try:
            with open(path, "rb") as f:
                self.id, err = hashlib.sha256(f.read()).hexdigest()[:16], None
        except OSError as e:
            self.id, err = hashlib.sha256(path.encode()).hexdigest()[:16], e
        self.elements: list[Element] = []
        self.report = Report(file=self.name, doc_id=self.id, format=fmt)
        if err:
            self.report.units_failed.append({"unit": "file", "error": repr(err)})
        self.meta: dict = {}
        self.section: str | None = None

    def add(self, type, text, *, parent=None, page=None, position=None, method, locator="", attrs=None, status="extracted"):
        el = Element(
            id=f"{self.id}:{len(self.elements)}",
            doc_id=self.id,
            type=type,
            text=text,
            norm=normalize(text),
            parent_id=parent.id if isinstance(parent, Element) else parent,
            section=self.section,
            page=page,
            position=position or {},
            method=method,
            status=status,
            source=f"{self.name}#{locator}" if locator else self.name,
            attrs=attrs or {},
            issues=text_issues(text),
            lang=language(text),
        )
        if el.issues and status == "extracted":
            el.status = "uncertain"
        self.elements.append(el)
        if type in ("title", "heading"):
            self.section = el.norm
        return el

    def finish(self, source_chars: int | None):
        """Score coverage against an independent count of source characters (whitespace ignored)."""
        r = self.report
        if source_chars:
            # OCR text has no native ground truth to compare with; it is judged by r.ocr instead.
            got = sum(len(re.sub(r"\s", "", e.text)) for e in self.elements
                      if e.type not in _CONTAINERS and e.method != "tesseract")
            r.coverage = round(got / source_chars, 4)
            if r.coverage < 0.99:
                r.missing.append(f"only {r.coverage:.1%} of source characters captured")
            elif r.coverage > 1.05:
                r.warnings.append(f"extracted {r.coverage:.1%} of source characters: likely duplicated text")
        bad = [e.id for e in self.elements if e.issues]
        if bad:
            r.warnings.append(f"{len(bad)} elements have encoding issues: {bad[:10]}")
        # Corrupted text that no OCR pass replaced means the content is not reliably captured.
        unresolved = [e.id for e in self.elements if e.issues and not e.attrs.get("superseded_by_ocr")]
        if unresolved:
            r.missing.append(f"{len(unresolved)} elements with corrupted text and no verified replacement")
        if r.units_failed and not r.units_ok and not r.units_partial:
            r.status = "failed"
        elif r.units_failed or r.units_partial or r.missing or (r.coverage is None and not r.ocr["units"]):
            r.status = "partial"
        else:
            r.status = "complete_ocr" if r.ocr["units"] else "complete"
        ok = len(r.units_ok) / r.units_total if r.units_total else 0.0
        cov = min(r.coverage, 1.0) if r.coverage is not None else 0.5
        confs = [u["conf"] for u in r.ocr["units"] if u["chars"]]
        if confs:  # OCR pages weigh in by their recognition confidence
            cov = (cov * (r.units_total - len(confs)) + sum(confs) / 100) / r.units_total if r.coverage is not None \
                else sum(confs) / 100 / len(confs)
        clean = 1 - len(unresolved) / max(len(self.elements), 1)
        r.confidence = round(ok * cov * clean, 4)
        r.profile = self._profile()

    def _profile(self) -> dict:
        """Classification from what extraction actually did: which units needed full-page OCR, which scripts it read."""
        r = self.report
        ocr_units = {u["unit"] for u in r.ocr["units"]}
        # Scanned = no text layer. A text layer re-read because its font encoding is broken is still a digital PDF.
        scanned = {u["unit"] for u in r.ocr["units"] if u.get("reason", "no text layer") == "no text layer"}
        if self.fmt in ("png", "jpg", "jpeg", "tif", "tiff", "bmp", "webp"):
            kind = "image"
        elif self.fmt == "pdf":
            kind = "scanned_pdf" if r.units_total and len(scanned) == r.units_total else \
                "mixed_pdf" if scanned else "digital_pdf"
        elif self.fmt in ("docx", "doc", "xlsx", "xlsm", "xls", "pptx", "ppt"):
            kind = "office"
        else:
            kind = "text"
        chars: dict = {}
        for e in self.elements:
            if e.type not in _CONTAINERS and e.lang != "none":
                chars[e.lang] = chars.get(e.lang, 0) + len(e.text)
        total = sum(chars.values()) or 1
        return {"kind": kind, "units": r.units_total, "ocr_units": len(ocr_units), "scanned_units": len(scanned),
                "image_text_elements": sum(1 for e in self.elements if e.type == "image_text"),
                "languages": {k: round(v / total, 3) for k, v in sorted(chars.items(), key=lambda kv: -kv[1])},
                "elements": len(self.elements)}

    def to_dict(self):
        return {
            "document": {"id": self.id, "file": self.name, "format": self.fmt, "meta": self.meta},
            "report": asdict(self.report),
            "elements": [asdict(e) for e in self.elements],
        }


# Container elements carry text that duplicates their children (table = its cells), so skip them in coverage.
_CONTAINERS = {"table", "row", "sheet", "slide", "link"}
