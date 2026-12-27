"""Read the itemised table on a hospital bill, row by row.

Whole-page OCR sometimes drops a row or misreads a digit, and on a bill a
single digit is money. So for the table we:
  1. find the band between the 'Particulars' header and the TOTAL row,
  2. split the description column and the amount column into text rows
     using an ink projection (rows of ink separated by white gaps),
  3. OCR every amount crop on its own with a digits-only, single-line pass
     and accept it only if it looks like money (12,345.00),
  4. pair descriptions with amounts by vertical position.
The stated TOTAL is read the same way, so the pipeline can check that the
items add up. If they still do not, that is a real signal (tampering), not noise.
"""
from __future__ import annotations

import re

import cv2
import numpy as np
import pytesseract
from PIL import Image

from .digits import glyphs

HINDI_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")
STRICT_MONEY = re.compile(r"^\d{1,3}(?:,\d{2,3})*\.\d{2}$|^\d+\.\d{2}$")


def remove_rules(grey: np.ndarray, shortest: float = 0.125) -> np.ndarray:
    """Paint long horizontal ruled lines white so they do not merge into the
    first or last text row (they made '56,000.00' read as '39,000')."""
    inv = 255 - grey
    _, bw = cv2.threshold(inv, 80, 255, cv2.THRESH_BINARY)
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (max(40, int(grey.shape[1] * shortest)), 1))
    lines = cv2.morphologyEx(bw, cv2.MORPH_OPEN, kernel)
    lines = cv2.dilate(lines, np.ones((5, 3), np.uint8))
    out = grey.copy()
    out[lines > 0] = 255
    return out


def ink_bands(grey: np.ndarray, min_height: int = 12, gap: int = 4) -> list[tuple[int, int]]:
    """Vertical [start, end) bands that contain a row of text."""
    ink = (grey < 150).astype(np.uint8)
    ink = cv2.medianBlur(ink * 255, 3) // 255          # drop scanner speckle
    rows = ink.sum(axis=1)
    threshold = max(2, int(0.004 * grey.shape[1]))
    on = rows > threshold
    bands, start, quiet = [], None, 0
    for y, v in enumerate(on):
        if v:
            if start is None:
                start = y
            quiet = 0
        elif start is not None:
            quiet += 1
            if quiet > gap:
                end = y - quiet + 1
                if end - start >= min_height:
                    bands.append((start, end))
                start, quiet = None, 0
    if start is not None and len(on) - start >= min_height:
        bands.append((start, len(on)))
    return bands


def _variants(crop: Image.Image) -> list[Image.Image]:
    """Cleaned versions of an amount crop. Scans carry salt-and-pepper speckle
    that turns '00' into '09' or '90'; a median filter removes it."""
    g = np.array(crop.convert("L"))
    out = []
    for scale in (1.6, 2.2, 1.2):
        big = cv2.resize(g, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
        den = cv2.medianBlur(big, 3)
        _, otsu = cv2.threshold(den, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
        out.append(Image.fromarray(otsu))
        out.append(Image.fromarray(den))
    return out


def read_amount_candidates(crop: Image.Image, digits: str = "eng") -> list[tuple[float, int]]:
    """All strictly valid money reads of a crop with their vote counts, best first."""
    votes: dict[float, int] = {}
    allowed = "0123456789,." + ("०१२३४५६७८९" if digits == "hin" else "")
    for img in _variants(crop):
        txt = pytesseract.image_to_string(img, lang=digits, config=f"--psm 7 -c tessedit_char_whitelist={allowed}").strip().replace(" ", "")
        if digits == "hin":                      # '२४,०००,००': the last comma is the decimal point
            txt = re.sub(r",(\d{2})$", r".\1", txt.translate(HINDI_DIGITS).strip(",."))
        if STRICT_MONEY.match(txt):
            v = float(txt.replace(",", ""))
            votes[v] = votes.get(v, 0) + 1
    return sorted(votes.items(), key=lambda kv: (-kv[1], kv[0]))


def read_amount(crop: Image.Image, digits: str = "eng") -> tuple[float | None, str, float, list[float]]:
    """Best amount, raw text, confidence and the runner-up readings."""
    cands = read_amount_candidates(crop, digits)
    if not cands:
        return None, "", 0.0, []
    (best, n), total_votes = cands[0], sum(c for _, c in cands)
    conf = round(0.6 + 0.4 * n / total_votes, 3) if total_votes else 0.0
    return best, f"{best:,.2f}", conf, [v for v, _ in cands[1:]]


def read_label(crop: Image.Image) -> str:
    for psm in (7, 6):
        txt = pytesseract.image_to_string(crop.convert("L"), config=f"--psm {psm}").strip().splitlines()
        txt = next((t for t in txt if re.search(r"[A-Za-z]{3,}", t)), "")
        txt = " ".join(re.sub(r"[^A-Za-z0-9 /&().,'-]", " ", txt).split()).strip(" .,-")
        if re.search(r"[A-Za-z]{3,}", txt):
            return txt
    return ""


def read_table(image: Image.Image, label_top: int, amount_top: int, bottom: int,
               amount_x0: int, label_x0: int = 0, digits: str = "eng") -> tuple[list[dict], dict | None]:
    """Rows between the header and the TOTAL, plus the TOTAL itself.

    The description column and the amount column are segmented separately because
    on some bills the amounts sit half a row higher than their descriptions.
    The last ink band in the amount column is the TOTAL.
    """
    grey = remove_rules(np.array(image.convert("L")))
    image = Image.fromarray(grey)
    h, w = grey.shape
    bottom = min(h, bottom)
    amount_x0 = max(amount_x0, int(0.45 * w))
    right = w - int(0.02 * w)
    label_x1 = amount_x0 - int(0.02 * w)
    a_bands = [(amount_top + a, amount_top + b) for a, b in ink_bands(grey[amount_top:bottom, amount_x0:right])]
    a_reads = []
    for a0, a1 in a_bands:
        value, raw, conf, alts = read_amount(image.crop((amount_x0, a0 - 4, right, a1 + 4)), digits)
        if value is not None:
            a_reads.append(((a0, a1), value, raw, conf, alts))
    if not a_reads:
        return [], None
    total_band = a_reads[-1]
    items = a_reads[:-1]
    t_centre = (total_band[0][0] + total_band[0][1]) / 2
    l_bands = [(label_top + a, label_top + b) for a, b in ink_bands(grey[label_top:int(t_centre), label_x0:label_x1])]
    pairs = _pair_bands([b for b, *_ in items], l_bands)
    matched = [(lb[0] + lb[1]) / 2 - (b[0] + b[1]) / 2 for (b, *_), lb in zip(items, pairs) if lb]
    offset = float(np.median(matched)) if matched else 0.0
    rows = []
    for (band, value, raw, conf, alts), lb in zip(items, pairs):
        if lb is None:   # no description band found: read the label column where it should be
            lb = (int(band[0] + offset), int(band[1] + offset))
        desc = read_label(image.crop((label_x0, lb[0] - 4, label_x1, lb[1] + 4)))
        rows.append({"description": desc, "amount": value, "raw": raw, "conf": conf, "alternatives": alts,
                     "amount_band": band, "label_x1": label_x1,
                     "glyphs": glyphs(grey[max(0, band[0] - 4):band[1] + 4, amount_x0:right]),
                     "bbox_px": [label_x0, min(band[0], lb[0]), right, max(band[1], lb[1])]})
    tb = total_band[0]
    total = {"amount": total_band[1], "raw": total_band[2], "conf": total_band[3], "bbox_px": [amount_x0, tb[0], right, tb[1]],
             "glyphs": glyphs(grey[max(0, tb[0] - 4):tb[1] + 4, amount_x0:right])}
    return rows, total


def _pair_bands(a_bands: list[tuple[int, int]], l_bands: list[tuple[int, int]]) -> list[tuple[int, int] | None]:
    """Match each amount row to a description row.
    Same count → pair in order (labels may sit a little lower than amounts).
    Different counts → estimate the typical vertical offset, then nearest match."""
    if len(a_bands) == len(l_bands):
        return list(l_bands)
    centre = lambda b: (b[0] + b[1]) / 2
    if not l_bands:
        return [None] * len(a_bands)
    offsets = [min((centre(l) - centre(a) for l in l_bands), key=abs) for a in a_bands]
    off = float(np.median(offsets)) if offsets else 0.0
    out, used = [], set()
    for a in a_bands:
        best = min(((abs(centre(l) - centre(a) - off), i) for i, l in enumerate(l_bands) if i not in used), default=None)
        if best and best[0] < 0.8 * max(a[1] - a[0], 20):
            used.add(best[1])
            out.append(l_bands[best[1]])
        else:
            out.append(None)
    return out


def repair_to_total(amounts: list[float], alternatives: list[list[float]], total: float,
                    confidences: list[float] | None = None) -> tuple[list[float], str] | None:
    """If the items do not add up to the printed total, see whether OCR noise explains it.
    1. paise misread (12,600.99 instead of 12,600.00): drop paise on every item;
    2. one digit misread: swap a single item for one of its alternative readings.
    Returns the repaired amounts and how, or None when the gap is real."""
    if abs(sum(amounts) - total) < 0.5:
        return amounts, "none"
    if total == int(total):
        whole = [float(int(a)) for a in amounts]
        if abs(sum(whole) - total) < 0.5:
            return whole, "dropped_misread_paise"
    for i, alts in enumerate(alternatives):
        for alt in alts:
            trial = amounts[:i] + [alt] + amounts[i + 1:]
            if abs(sum(trial) - total) < 0.5:
                return trial, f"alternative_read_row_{i}"
            whole = [float(int(a)) for a in trial]
            if total == int(total) and abs(sum(whole) - total) < 0.5:
                return whole, f"alternative_read_row_{i}+dropped_paise"
    # 3. a single misread digit, only on rows where the OCR passes disagreed
    if confidences is not None and total == int(total):
        whole = [float(int(a)) for a in amounts]
        gap = int(round(total - sum(whole)))
        candidates = []
        for i, (a, c) in enumerate(zip(whole, confidences)):
            if c >= 0.95:
                continue
            digits = list(str(int(a)))
            for pos in range(len(digits)):
                place = 10 ** (len(digits) - 1 - pos)
                if gap % place:
                    continue
                new_digit = int(digits[pos]) + gap // place
                if 0 <= new_digit <= 9 and not (pos == 0 and new_digit == 0):
                    candidates.append((i, a + gap))
        if len(candidates) == 1:
            i, v = candidates[0]
            return whole[:i] + [v] + whole[i + 1:], f"single_digit_row_{i}"
    return None
