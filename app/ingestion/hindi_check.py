"""Was a Hindi page read well enough to pay on?

Reading Hindi on our own server is weaker than reading English, above all for handwritten digits. So a
Hindi page never accuses anyone (no fraud flag comes from it) and never quietly changes the money: when
something is unclear, the claim goes to an officer with the exact doubt written on it.
"""
from __future__ import annotations

from datetime import date
from difflib import SequenceMatcher

from app.fraud.signals import name_similarity

from .extract import needs_vision
from .hindi import BILL_LINES
from .parsers import PageExtraction
from .reconcile import ClaimView

SURE = 0.9            # at least 5 of the 6 readings of an amount agree
DOC = {"bill": "bill", "discharge": "discharge summary", "id": "ID card"}


def close_names(a: str, b: str) -> bool:
    """'Mohan Noshi' and 'Mohan Joshi' are one person: Hindi can be spelled in English in many ways."""
    return name_similarity(a, b) >= 0.75 or SequenceMatcher(None, a.lower(), b.lower()).ratio() >= 0.75


def use_official_name(view: ClaimView, member: dict) -> None:
    """The core's spelling wins over our own spelling of a Hindi name."""
    c, official = view.fields.get("patient_name"), member.get("name")
    if c and official and c.evidence.get("method") == "ocr-hindi" and close_names(c.value, official):
        c.value = official


def doubts(pages: list[PageExtraction], view: ClaimView, member: dict) -> list[str]:
    hindi = [p for p in pages if p.language == "hi" and p.doc_type in DOC]
    out = []
    for p in hindi:
        doc = DOC[p.doc_type]
        for reason in needs_vision(p):
            what, _, name = reason.partition(":")
            if what == "missing":
                out.append(f"{name.replace('_', ' ')} not readable on the {doc}")
            elif what == "low_conf":
                out.append(f"{name.replace('_', ' ')} unclear on the {doc}")
            elif what == "no_line_items":
                out.append("no bill lines could be read")
            elif what == "items_do_not_sum_to_total":
                out.append(f"the bill lines add up to ₹{sum(li.amount for li in p.line_items):,.0f} but the total reads ₹{p.get('total'):,.0f}")
        # Adding up proves one doubtful amount, but not two: 1,300 for 1,800 and 2,900 for 2,400 cancel out.
        shaky = [li.description for li in p.line_items if li.confidence < SURE and li.method == "ocr"] + (["total"] if p.fields.get("total") and p.fields["total"].confidence < SURE else [])
        if len(shaky) > 1:
            out.append(f"amounts unclear: {', '.join(shaky)}")
        strange = [li for li in p.line_items if li.method == "ocr" and li.description not in BILL_LINES.values()]
        if strange:
            out.append(f"{len(strange)} bill line name{'s' if len(strange) > 1 else ''} not recognised")
        for field in ("patient_name", "member_name"):
            name, official = p.get(field), member.get("name")
            if name and official and not close_names(name, official):
                out.append(f"the name on the {doc} reads '{name}', the member is '{official}'")
    if not hindi:
        return []
    # one more check that needs no reading skill: the dates must agree with each other and with the days billed
    for name in ("admission_date", "discharge_date"):
        if len({c.value for c in view.alternatives.get(name, [])}) > 1:
            out.append(f"the documents show different {name.replace('_', ' ')}s")
    if view.fields.get("discharge_date") and view.fields["discharge_date"].doc_type == "derived":     # reconcile.py filled it in
        out.append("the discharge date reads earlier than the admission date")
    try:
        stay = (date.fromisoformat(view.value("discharge_date")) - date.fromisoformat(view.value("admission_date"))).days
        billed = (view.value("room") or {}).get("days")
        if billed and billed != max(1, stay):
            out.append(f"the dates give a stay of {stay} days, the bill charges {billed} room days")
    except (TypeError, ValueError):
        pass                                # a missing date is already on the list above
    return list(dict.fromkeys(out))
