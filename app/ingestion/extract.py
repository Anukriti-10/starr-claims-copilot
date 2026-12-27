"""One function per file: bytes in, structured page extractions out.

Order of work for each page:
  render → OCR (local) → classify → template parse → (optional) vision LLM
The vision model is only called for pages where local OCR is not good
enough (see needs_vision). That keeps cost per claim near zero and keeps
most data on our own server.
"""
from __future__ import annotations

import hashlib

import numpy as np
import time
from dataclasses import dataclass, field

from PIL import Image

from . import hindi
from .classify import classify_text
from .ocr import ocr_image
from .parsers import PageExtraction, parse_page
from .render import PageImage, render_file

# Fields a page type must yield before we trust local OCR for it.
REQUIRED = {
    "bill": ["patient_name", "admission_date", "discharge_date", "total", "room"],
    "discharge": ["patient_name", "admission_date", "discharge_date", "diagnosis"],
    "id": ["member_name", "policy_number", "plan", "sum_insured"],
}
CONF_FLOOR = 0.6


@dataclass
class ExtractedPage:
    extraction: PageExtraction
    image: PageImage
    sha256: str                      # hash of the page pixels (duplicate detection)
    dhash: str                       # perceptual hash (near-duplicate detection)
    timings: dict[str, float] = field(default_factory=dict)


def needs_vision(ex: PageExtraction) -> list[str]:
    """Reasons local OCR is not trusted for this page (empty list = fine)."""
    reasons = []
    if ex.doc_type in ("unknown", "other"):
        reasons.append("unclassified")   # e.g. a Hindi or handwritten page local OCR could not place
    for name in REQUIRED.get(ex.doc_type, []):
        f = ex.fields.get(name)
        if f is None:
            reasons.append(f"missing:{name}")
        elif f.confidence < CONF_FLOOR:
            reasons.append(f"low_conf:{name}")
    if ex.doc_type == "bill":
        total = ex.get("total")
        s = round(sum(li.amount for li in ex.line_items), 2)
        if not ex.line_items:
            reasons.append("no_line_items")
        elif total is not None and abs(s - total) > 0.5:
            reasons.append("items_do_not_sum_to_total")
    return reasons


def extract_file(data: bytes, file_index: int, filename: str = "") -> list[ExtractedPage]:
    pages = []
    t0 = time.perf_counter()
    rendered = render_file(data, file_index, filename)
    t_render = time.perf_counter() - t0
    for pimg in rendered:
        t1 = time.perf_counter()
        ocr = ocr_image(pimg.image)
        t2 = time.perf_counter()
        doc_type, type_conf, _ = classify_text(ocr.text)
        in_hindi = hindi.read(pimg.image, ocr) if doc_type in ("unknown", "other") else None
        if in_hindi:
            original, english = in_hindi
            doc_type, type_conf, _ = classify_text(english.text)
            ex = parse_page(english, pimg.image, doc_type, type_conf, file_index, pimg.page_index)
            for f in ex.fields.values():
                f.method = "ocr-hindi"
            ex.engine, ex.language, ex.text = "tesseract-hin", "hi", f"{original}\n\n[In English]\n{english.text}"
        else:
            ex = parse_page(ocr, pimg.image, doc_type, type_conf, file_index, pimg.page_index)
            ex.engine = "tesseract"
        t3 = time.perf_counter()
        pages.append(ExtractedPage(
            extraction=ex, image=pimg,
            sha256=hashlib.sha256(pimg.image.tobytes()).hexdigest(),
            dhash=dhash(pimg.image),
            timings={"render_s": round(t_render / len(rendered), 3), "ocr_s": round(t2 - t1, 3), "parse_s": round(t3 - t2, 3)},
        ))
    return pages


def dhash(img: Image.Image, size: int = 16) -> str:
    """Difference hash: tiny greyscale thumbnail, compare neighbouring pixels.
    Two scans of the same paper give hashes a few bits apart."""
    small = img.convert("L").resize((size + 1, size), Image.LANCZOS)
    px = np.asarray(small, dtype=np.int16).ravel().tolist()
    bits = []
    for row in range(size):
        for col in range(size):
            bits.append(px[row * (size + 1) + col] > px[row * (size + 1) + col + 1])
    return f"{int(''.join('1' if b else '0' for b in bits), 2):0{size * size // 4}x}"


def hamming(a: str, b: str) -> int:
    return bin(int(a, 16) ^ int(b, 16)).count("1")
