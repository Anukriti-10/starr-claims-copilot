"""Turn an uploaded file (PDF or photo) into clean page images.

Scanned PDFs have no text layer, so every page becomes an image.
Phone photos need extra work: they sit on a coloured background, are
rotated a few degrees and are smaller than a scan. We crop the paper,
straighten it and upscale it so OCR sees something close to a scan.
"""
from __future__ import annotations

import io
from dataclasses import dataclass

import cv2
import numpy as np
import pypdfium2 as pdfium
from PIL import Image, ImageOps

PDF_SCALE = 2.5          # ~180 DPI for A4; OCR accuracy drops sharply below this
MIN_LONG_SIDE = 2400     # photos are upscaled to at least this many pixels


@dataclass
class PageImage:
    file_index: int      # position of the file in the claim's upload list
    page_index: int      # page number inside that file (0-based)
    source_kind: str     # "pdf" or "photo"
    image: Image.Image   # cleaned greyscale image used for OCR
    preview: Image.Image # colour image shown to the officer


class DamagedFile(Exception):
    """The file cannot be opened, for example because the upload was cut off."""


def sniff_kind(data: bytes, filename: str = "") -> str:
    """Decide PDF vs image from the bytes, not the file name (names lie)."""
    if data[:5] == b"%PDF-":
        return "pdf"
    if data[:3] == b"\xff\xd8\xff" or data[:8] == b"\x89PNG\r\n\x1a\n" or data[:4] in (b"RIFF", b"II*\x00", b"MM\x00*"):
        return "photo"
    name = filename.lower()
    if name.endswith(".pdf"):
        return "pdf"
    return "photo"


def render_file(data: bytes, file_index: int, filename: str = "") -> list[PageImage]:
    try:
        pages = _render_pdf(data, file_index) if sniff_kind(data, filename) == "pdf" else [_render_photo(data, file_index)]
    except (pdfium.PdfiumError, OSError, SyntaxError) as exc:        # Pillow uses the last two for broken pictures
        raise DamagedFile(f"{filename or 'file'} cannot be opened: {exc}") from exc
    if not pages:
        raise DamagedFile(f"{filename or 'file'} has no pages")
    return pages


def _render_pdf(data: bytes, file_index: int) -> list[PageImage]:
    pages: list[PageImage] = []
    pdf = pdfium.PdfDocument(data)
    for i, page in enumerate(pdf):
        colour = page.render(scale=PDF_SCALE).to_pil().convert("RGB")
        grey = np.array(colour.convert("L"))
        # scanners feed paper a little crooked; a 0.5° tilt is enough to break ruled-line removal
        angle = estimate_skew(grey, max_angle=4.0)
        if abs(angle) > 0.1:
            grey = rotate_keep_white(grey, angle)
        pages.append(PageImage(file_index, i, "pdf", Image.fromarray(grey), _thumb(colour)))
    return pages


def _render_photo(data: bytes, file_index: int) -> PageImage:
    img = ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("RGB")
    paper = crop_paper(img)
    long_side = max(paper.size)
    if long_side < MIN_LONG_SIDE:
        f = MIN_LONG_SIDE / long_side
        paper = paper.resize((int(paper.size[0] * f), int(paper.size[1] * f)), Image.LANCZOS)
    return PageImage(file_index, 0, "photo", paper.convert("L"), _thumb(img))


def crop_paper(img: Image.Image) -> Image.Image:
    """Crop the paper out of a phone photo and rotate the text level.

    1. Drop the dark background: keep the bounding box of the largest bright region.
    2. Deskew: try small rotations and keep the one where text rows line up best
       (rows of ink give a spiky horizontal projection; skewed text smears it).
    """
    rgb = np.array(img)
    grey = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    h, w = grey.shape
    blur = cv2.GaussianBlur(grey, (7, 7), 0)
    _, mask = cv2.threshold(blur, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if contours:
        biggest = max(contours, key=cv2.contourArea)
        if cv2.contourArea(biggest) > 0.2 * h * w:
            x, y, bw, bh = cv2.boundingRect(biggest)
            grey = grey[y:y + bh, x:x + bw]
    angle = estimate_skew(grey)
    if abs(angle) > 0.2:
        grey = rotate_keep_white(grey, angle)
    return Image.fromarray(grey)


def estimate_skew(grey: np.ndarray, max_angle: float = 12.0) -> float:
    """Angle (degrees) that makes text rows horizontal, found by projection profiles."""
    scale = 800 / max(grey.shape)
    small = cv2.resize(grey, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA) if scale < 1 else grey
    ink = (small < 140).astype(np.uint8) * 255

    def score(a: float) -> float:
        rows = rotate_keep_white(255 - ink, a, fill=255)
        profile = (rows < 128).sum(axis=1).astype(np.float64)
        return float(np.var(profile))

    coarse = max(np.arange(-max_angle, max_angle + 0.01, 1.0), key=score)
    fine = max(np.arange(coarse - 1.0, coarse + 1.01, 0.1), key=score)
    return float(fine)


def rotate_keep_white(grey: np.ndarray, angle: float, fill: int = 255) -> np.ndarray:
    h, w = grey.shape
    m = cv2.getRotationMatrix2D((w / 2, h / 2), angle, 1.0)
    cos, sin = abs(m[0, 0]), abs(m[0, 1])
    nw, nh = int(h * sin + w * cos), int(h * cos + w * sin)
    m[0, 2] += nw / 2 - w / 2
    m[1, 2] += nh / 2 - h / 2
    return cv2.warpAffine(grey, m, (nw, nh), flags=cv2.INTER_LINEAR, borderValue=fill)


def _thumb(img: Image.Image, long_side: int = 1400) -> Image.Image:
    copy = img.copy()
    copy.thumbnail((long_side, long_side))
    return copy


def to_png_bytes(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def to_jpeg_bytes(img: Image.Image, quality: int = 80) -> bytes:
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="JPEG", quality=quality)
    return buf.getvalue()
