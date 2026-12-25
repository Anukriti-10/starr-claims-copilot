"""A dotted zero read as 9 made honest bills look tampered. The page's own zeros settle it."""
import numpy as np
import cv2

from app.ingestion.digits import glyphs, reread_rows
from app.ingestion.parsers import PageExtraction, _settle_amounts


def draw(text: str) -> np.ndarray:
    im = np.full((44, 320), 255, np.uint8)
    cv2.putText(im, text, (6, 32), cv2.FONT_HERSHEY_DUPLEX, 0.9, 0, 2, cv2.LINE_AA)
    return im


def row(printed: str, read: str) -> dict:
    return {"amount": float(read.replace(",", "")), "conf": 1.0, "alternatives": [], "glyphs": glyphs(draw(printed))}


def settle(items, total):
    rows, tot, page = [row(*i) for i in items], row(*total), PageExtraction(0, 0, "bill", 1.0)
    _settle_amounts(rows, tot, page)
    return [r["amount"] for r in rows], tot["amount"], page.issues


def test_confident_misread_zero_is_corrected():
    amounts, total, issues = settle([("4,000.00", "4,900.00"), ("35,000.00", "35,000.00"), ("6,000.00", "6,000.00")], ("45,000.00", "45,000.00"))
    assert (amounts, total) == ([4000.0, 35000.0, 6000.0], 45000.0) and issues == ["ocr_repaired:zero_read_as_other_digit"]


def test_misread_total_is_corrected_too():
    amounts, total, _ = settle([("4,000.00", "4,000.00"), ("35,000.00", "35,000.00")], ("39,000.00", "39,000.90"))
    assert (sum(amounts), total) == (39000.0, 39000.0)


def test_a_real_nine_stays_a_nine():
    seen = [("4,900.00", glyphs(draw("4,900.00"))), ("9,000.00", glyphs(draw("9,000.00"))), ("8,600.00", glyphs(draw("8,600.00")))]
    assert reread_rows(seen) == [4900.0, 9000.0, 8600.0]


def test_tampered_total_is_still_a_mismatch():
    # items really print 4,900 and 35,000; somebody changed the total to 39,000, which a wrong "4,000" would explain
    amounts, total, issues = settle([("4,900.00", "4,900.00"), ("35,000.00", "35,000.00")], ("39,000.00", "39,000.00"))
    assert (amounts, total, issues) == ([4900.0, 35000.0], 39000.0, [])
