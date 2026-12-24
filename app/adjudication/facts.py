"""Turn the reconciled claim + member record into the engine's plain facts."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from app.ingestion.reconcile import ClaimView
from app.policy import catalog

from .engine import ClaimFacts, Line


def _d(s):
    try:
        return date.fromisoformat(s) if s else None
    except ValueError:
        return None


def age_on(dob: date | None, on: date | None) -> int | None:
    if not dob or not on:
        return None
    return on.year - dob.year - ((on.month, on.day) < (dob.month, dob.day))


def build_facts(view: ClaimView, member: dict | None, *, network: bool | None = None,
                claim_type: str = "inpatient") -> ClaimFacts:
    member = member or {}
    adm, dis = _d(view.value("admission_date")), _d(view.value("discharge_date"))
    if adm and dis and dis < adm:            # an impossible pair on one document: use the bill's if it is sane
        for b in view.bills:
            ba, bd = _d(b.get("admission_date")), _d(b.get("discharge_date"))
            if ba and bd and bd >= ba:
                adm, dis = ba, bd
    plan = catalog.plan_key(member.get("plan")) or catalog.plan_key(view.value("plan"))
    si = member.get("sum_insured") or view.value("sum_insured")
    dob = _d(member.get("dob")) or _d(view.value("dob"))
    age = member.get("age") if member.get("age") is not None else age_on(dob, adm)
    if age is None:
        age = view.value("age")
    room = view.value("room") or {}
    lines = [Line(li.description, Decimal(str(li.amount)), evidence={
        "file_index": li.evidence.file_index, "page_index": li.evidence.page_index,
        "bbox": li.evidence.bbox, "text": li.evidence.text, "confidence": li.confidence}) for li in view.line_items]
    return ClaimFacts(
        plan=plan, sum_insured=Decimal(str(si)) if si else None, age_at_admission=age,
        first_policy_start=_d(member.get("first_policy_start")), admission_date=adm, discharge_date=dis,
        diagnosis=view.value("diagnosis"), procedure=view.value("procedure"),
        room_type=room.get("room_type"), room_rate=Decimal(str(room["rate_per_day"])) if room.get("rate_per_day") else None,
        room_days=room.get("days"), lines=lines, network=network, claim_type=claim_type,
        stated_total=Decimal(str(view.stated_total)) if view.stated_total is not None else None,
    )
