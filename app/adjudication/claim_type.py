"""Day-care or inpatient? (change request CR-1)

The client's test, word for word: the discharge summary says "day care" or "day-care",
or the admission and discharge are on the same date. It is decided here from the documents,
never by a model and never taken from the caller. The engine applies it only when the rules
version in force has a day-care rule, so claims admitted before 1 Jan 2027 stay inpatient.
"""
from __future__ import annotations

import re
from datetime import date

INPATIENT, DAYCARE = "inpatient", "daycare"
# "day care", "day-care", "daycare", and what OCR makes of the hyphen or a wide space
_SAYS = re.compile(r"\bday\s*[-\u2010-\u2015_.~]?\s*care\b", re.I)
_DENIES = re.compile(r"\b(?:not|non|no)\b[\s-]*(?:an?\s+)?$", re.I)
_DENIES_AFTER = re.compile(r"^\s*(?:procedure|claim|treatment)?\s*[:=]\s*no\b", re.I)


def says_day_care(text: str | None) -> bool:
    for m in _SAYS.finditer(text or ""):
        if not _DENIES.search(text[max(0, m.start() - 12):m.start()]) and not _DENIES_AFTER.search(text[m.end():m.end() + 24]):
            return True
    return False


def detect(admission: date | None, discharge: date | None, discharge_summary: str | None) -> tuple[str, str]:
    """Return (claim_type, the reason an officer can read)."""
    if says_day_care(discharge_summary):
        return DAYCARE, "the discharge summary says day care"
    if admission and discharge and admission == discharge:
        return DAYCARE, "admission and discharge are on the same date"
    return INPATIENT, ""
