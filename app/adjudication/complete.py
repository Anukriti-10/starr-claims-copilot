"""Is the claim complete enough to decide? (policy clauses 7.1 and 7.2)

A missing paper or a cut-off photo means that some checks cannot run. A check that did not run is a
question for an officer. It is never an approval, and never a rejection.
"""
from __future__ import annotations

from app.adjudication.engine import ClaimFacts
from app.ingestion.reconcile import ClaimView


def gaps(view: ClaimView, facts: ClaimFacts, blockers: list[str], damaged: list[str], member_confirmed: bool) -> list[str]:
    """What is missing, and which check could not run because of it. An empty list means complete.
    A missing final bill has its own reason in pipeline.py."""
    out = [f"the file '{name}' is damaged and cannot be opened" for name in damaged]
    if "discharge" in view.missing_documents:
        out.append("there is no discharge summary, so the illness and its waiting period are not checked")
    elif not facts.diagnosis:
        out.append("the diagnosis cannot be read, so the waiting period for this illness is not checked")
    if not facts.admission_date:
        out.append("the admission date cannot be read, so the waiting periods are not checked")
    if member_confirmed and not facts.first_policy_start:
        out.append("the core system gives no policy start date, so the waiting periods are not checked")
    if view.bills:
        if not view.items_total:
            out.append("no amounts can be read on the bill")
        elif view.stated_total is None:
            out.append("the total is not on the bill page, so a part of the bill may be missing")
        if not view.value("bill_no") and not any(b["patient_name"] for b in view.bills):
            out.append("the bill shows no patient name and no bill number")
        if "room_details_unknown" in blockers:
            out.append("the room type or its daily rate cannot be read, so the room rent limit is not checked")
    return out


def remarks(view: ClaimView, member_confirmed: bool) -> list[str]:
    """Worth knowing, but no reason to stop: these do not change the amount."""
    out = []
    if "id" in view.missing_documents and member_confirmed:
        out.append("The member ID card is not on the claim. The core system confirmed the member.")
    n = sum(p["doc_type"] in ("other", "unknown") for p in view.page_types)
    if n:
        out.append(f"{n} page{'s' if n > 1 else ''} could not be recognised. Look at {'them' if n > 1 else 'it'} before you decide.")
    return out
