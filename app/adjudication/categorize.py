"""Map a bill line ('Diet charges for attendant') to a closed set of categories.

The category decides the money rule, so this is deterministic: a synonym table,
longest match first ('diet charges for attendant' must win over 'attendant charges').
Unknown descriptions are marked 'unknown' and sent for review; the LLM may
suggest a category (llm/assist.py) but its suggestion is shown, never silently applied.
"""
from __future__ import annotations

import re

CATEGORIES = {
    # category: synonyms (lower case)
    "room_rent": ["room rent", "room charges", "bed charges", "icu charges", "icu rent", "ward charges", "day care bed charges", "room"],
    "nursing": ["nursing charges", "nursing"],
    "doctor_visit": ["doctor visit charges", "doctor visit", "consultation", "physician fees", "visit charges"],
    "surgeon": ["surgeon fees", "surgeon", "surgery charges", "surgical fees"],
    "anaesthetist": ["anaesthetist fees", "anesthetist fees", "anaesthesia", "anesthesia"],
    "ot": ["ot charges", "operation theatre", "theatre charges", "o.t. charges"],
    "pharmacy": ["pharmacy", "medicines", "drugs"],
    "implants": ["implants", "implant", "iol", "intraocular lens", "stent", "plate and screws"],
    "consumables": ["consumables", "medical consumables"],
    "diagnostics": ["diagnostics", "investigations", "laboratory", "lab charges", "radiology", "x-ray", "mri", "ct scan", "ultrasound"],
    "procedure": ["procedure charges", "day care charges", "day-care charges", "dialysis", "chemotherapy", "lithotripsy", "endoscopy", "tonsillectomy"],
    # 5.1 non-payable items (exact policy wording first)
    "np_admission_kit": ["admission kit"],
    "np_toiletries": ["toiletries"],
    "np_attendant": ["attendant charges"],
    "np_documentation": ["documentation charges"],
    "np_gloves": ["gloves"],
    "np_attendant_diet": ["diet charges for attendant", "attendant diet", "attendant food"],
    "np_telephone": ["telephone charges", "telephone"],
    "np_cosmetic": ["cosmetic charges", "cosmetic"],
}
NON_PAYABLE = {c for c in CATEGORIES if c.startswith("np_")}
LABELS = {
    "room_rent": "Room rent", "nursing": "Nursing", "doctor_visit": "Doctor visits", "surgeon": "Surgeon fees",
    "anaesthetist": "Anaesthetist fees", "ot": "OT charges", "pharmacy": "Pharmacy", "implants": "Implants",
    "consumables": "Consumables", "diagnostics": "Diagnostics", "procedure": "Procedure charges", "unknown": "Needs review",
    "other_medical": "Other medical charge",
}

_PAIRS = sorted(((syn, cat) for cat, syns in CATEGORIES.items() for syn in syns), key=lambda p: -len(p[0]))


def _norm(text: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9. ]+", " ", text.lower()).split())


def categorize(description: str) -> tuple[str, float]:
    """Return (category, confidence). Exact or prefix match = 1.0; fuzzy = lower."""
    d = _norm(description)
    if not d:
        return "unknown", 0.0
    for syn, cat in _PAIRS:
        if d == syn or d.startswith(syn + " ") or d.startswith(syn):
            return cat, 1.0
    for syn, cat in _PAIRS:
        if re.search(rf"\b{re.escape(syn)}\b", d):
            return cat, 0.85
    # OCR-damaged text: compare against synonyms with a tolerant ratio
    from difflib import SequenceMatcher
    best = max(_PAIRS, key=lambda p: SequenceMatcher(None, d, p[0]).ratio())
    r = SequenceMatcher(None, d, best[0]).ratio()
    if r >= 0.8:
        return best[1], round(r, 2)
    return "unknown", 0.0


def label(category: str) -> str:
    if category in NON_PAYABLE:
        return "Non-payable: " + CATEGORIES[category][0]
    return LABELS.get(category, category)
