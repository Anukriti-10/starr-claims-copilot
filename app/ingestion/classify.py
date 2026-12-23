"""Decide what kind of document a page is.

Classes follow the brief: bill, discharge, prescription, id, other
(lab reports are kept as their own class 'lab' because they carry a
patient name and date we cross-check; they count as 'other' in the brief).

Rule-based scoring is enough for printed hospital paperwork and is free,
fast and explainable. When no class scores well the page is marked
'unknown' and the pipeline can ask the vision model instead.
"""
from __future__ import annotations

import re
from difflib import SequenceMatcher

DOC_TYPES = ("bill", "discharge", "prescription", "id", "lab", "other")

# keyword -> weight. Words are matched fuzzily so 'DISCHARGE S SUMMARY' still counts.
KEYWORDS: dict[str, dict[str, float]] = {
    "bill": {"final bill": 3, "invoice": 3, "particulars": 2, "bill no": 2, "amount (rs)": 1, "total": 1, "gstin": 1},
    "discharge": {"discharge summary": 4, "date of admission": 2, "date of discharge": 2, "course in hospital": 2, "diagnosis": 1, "treating doctor": 1},
    "id": {"starr health insurance": 4, "sum insured": 3, "member": 2, "plan": 1, "dob": 1,
           "starr smart health": 2, "starr family floater": 2, "starr senior care": 2},
    "prescription": {"mbbs": 2, "rx": 2, "tab": 1, "cap": 1, "sos": 1, "dr ": 1, " ms": 0.5, "name": 0.5},
    "lab": {"diagnostics lab": 3, "haemoglobin": 2, "platelets": 2, "creatinine": 2, "collected": 2, "wbc": 1, "lab": 1},
}

MIN_SCORE = 2.5


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9() ]+", " ", text.lower())


def _fuzzy_contains(haystack: str, needle: str, threshold: float = 0.82) -> bool:
    if needle in haystack:
        return True
    n = len(needle)
    if n < 4:
        return re.search(rf"\b{re.escape(needle)}\b", haystack) is not None
    # compare against windows that start at word boundaries (fast and OCR-tolerant)
    starts = [0] + [m.end() for m in re.finditer(r" ", haystack)]
    for i in starts:
        window = haystack[i:i + n + 2]
        if SequenceMatcher(None, needle, window).ratio() >= threshold:
            return True
    return False


def classify_text(text: str) -> tuple[str, float, dict[str, float]]:
    """Return (doc_type, confidence 0-1, raw scores)."""
    hay = " ".join(_norm(text).split())
    scores: dict[str, float] = {}
    for doc_type, words in KEYWORDS.items():
        scores[doc_type] = sum(w for k, w in words.items() if _fuzzy_contains(hay, k))
    best = max(scores, key=scores.get)
    top = scores[best]
    if top < MIN_SCORE:
        return ("other" if hay.strip() else "unknown"), 0.3, scores
    ordered = sorted(scores.values(), reverse=True)
    margin = top - (ordered[1] if len(ordered) > 1 else 0)
    confidence = min(1.0, 0.5 + 0.1 * top + 0.05 * margin)
    return best, round(confidence, 2), scores
