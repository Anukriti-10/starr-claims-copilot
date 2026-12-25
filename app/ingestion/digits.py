"""Second opinion on digits that are easily confused with a zero.

These bills print a dotted zero. With scanner noise Tesseract can read it as 9 (or 8, 6), and
all its passes can agree on the wrong digit: '4,000.00' came back as '4,900.00' with full
confidence. On a bill that is Rs 900, and it made honest claims look tampered.

Every page carries its own answer key: amounts end in '.00', so there are many known zeros in the
same font with the same noise. We average those into a template and compare the doubtful digit.
It is consulted only when the items do not add up. It never touches the comparison itself: after a
correction the items either equal the printed total, or the bill is still flagged as a mismatch.
"""
from __future__ import annotations

import cv2
import numpy as np

SIZE = (20, 30)                 # width, height every glyph is scaled to
# Correlation with the page's own zeros, measured on all 729 bill rows of the public pack:
# real zeros 0.81 to 0.99, every other digit at most 0.69 (nearest: 8, then 9 and 6).
LOOKS_LIKE_ZERO = 0.75          # enough when the corrected items also add up to the printed total
SURELY_ZERO = 0.85              # needed when they do not, so the amount is right but the flag stays
DOUBTFUL = "986"


def glyphs(grey: np.ndarray) -> list[np.ndarray]:
    """The digits of one amount, left to right. Commas, points and speckle are dropped by height."""
    big = cv2.resize(grey, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
    big = cv2.medianBlur(big, 5)
    _, ink = cv2.threshold(big, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    n, _, stats, _ = cv2.connectedComponentsWithStats(ink, connectivity=8)
    boxes = [tuple(int(v) for v in stats[i][:4]) for i in range(1, n) if stats[i][4] >= 12]
    if not boxes:
        return []
    tall = max(h for *_, h in boxes)
    digits = sorted(b for b in boxes if b[3] >= 0.75 * tall)
    out = []
    for x, y, w, h in digits:
        if w > 0.95 * h:        # two digits touching: we cannot tell them apart, so give no opinion
            return []
        out.append(cv2.resize(ink[y:y + h, x:x + w], SIZE, interpolation=cv2.INTER_AREA).astype(np.float32))
    return out


def _corr(a: np.ndarray, b: np.ndarray) -> float:
    a, b = a - a.mean(), b - b.mean()
    return float((a * b).sum() / (np.sqrt((a * a).sum() * (b * b).sum()) + 1e-6))


def zero_template(rows: list[tuple[str, list[np.ndarray]]]) -> np.ndarray | None:
    """Average of the paise zeros on this page. rows = (text that was read, glyphs)."""
    zeros = [g for text, gs in rows if text.endswith(".00") and len(gs) == sum(ch.isdigit() for ch in text) for g in gs[-2:]]
    return np.mean(zeros, axis=0) if len(zeros) >= 4 else None


def reread(text: str, gs: list[np.ndarray], template: np.ndarray, threshold: float = LOOKS_LIKE_ZERO) -> str:
    """The amount again, with every doubtful digit that looks like this page's zeros turned into 0."""
    if len(gs) != sum(ch.isdigit() for ch in text):
        return text
    out, k = [], 0
    for ch in text:
        if ch.isdigit():
            if ch in DOUBTFUL and _corr(gs[k], template) >= threshold:
                ch = "0"
            k += 1
        out.append(ch)
    return "".join(out)


def reread_rows(rows: list[tuple[str, list[np.ndarray]]], threshold: float = LOOKS_LIKE_ZERO) -> list[float] | None:
    """All amounts of a bill after the second look (the TOTAL is the last row). None without a usable template."""
    template = zero_template(rows)
    if template is None:
        return None
    return [float(reread(text, gs, template, threshold).replace(",", "")) for text, gs in rows]
