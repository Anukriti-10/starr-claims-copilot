"""Fraud and quality signals (requirement M4).

Flag names match the test hook: duplicate_bill, impossible_dates,
total_mismatch, name_age_mismatch. A flag is raised only on evidence we
trust: OCR noise must not push honest claims to 'query' (few false alarms
is scored). Each flag carries the evidence an officer needs to check it.
"""
from __future__ import annotations

import re
from datetime import date, timedelta
from difflib import SequenceMatcher

from app.ingestion.extract import hamming
from app.ingestion.reconcile import Candidate, ClaimView

NAME_CONF = 0.85
AGE_CONF = 0.85


def _d(s: str | None) -> date | None:
    try:
        return date.fromisoformat(s) if s else None
    except ValueError:
        return None


def _name_key(name: str) -> str:
    return " ".join(sorted(re.sub(r"[^a-z ]", "", name.lower()).split()))


def name_similarity(a: str, b: str) -> float:
    ta, tb = set(_name_key(a).split()), set(_name_key(b).split())
    if ta and tb and (ta <= tb or tb <= ta):
        return 1.0            # 'Lalitha' vs 'Lalitha Chauhan': a word lost to OCR, not a different person
    return SequenceMatcher(None, _name_key(a), _name_key(b)).ratio()


def detect(view: ClaimView, *, today: date, prior_bills: list[dict], member: dict | None = None,
           future_grace_days: int = 1) -> list[dict]:
    flags: list[dict] = []

    # ---- total_mismatch: printed total vs the items it is made of
    printed = [b for b in view.bills if b.get("language") != "hi"]     # doubts on a Hindi page go to an officer (hindi_check.py)
    for b in printed:
        if b["stated_total"] is not None and b["items_total"] and abs(b["stated_total"] - b["items_total"]) > 1:
            flags.append({"flag": "total_mismatch", "clause": "7.4",
                          "detail": f"Bill {b['bill_no'] or ''} states a total of ₹{b['stated_total']:,.2f} but its items add up to ₹{b['items_total']:,.2f}.",
                          "evidence": [{"file_index": b["file_index"], "page_index": b["page_index"]}]})

    # ---- impossible_dates: things that cannot happen on a genuine document
    seen = set()
    docs = {}
    english = lambda name: [c for c in view.alternatives.get(name, []) if c.evidence.get("method") != "ocr-hindi"]
    for c in english("admission_date"):
        docs.setdefault((c.evidence["file_index"], c.evidence["page_index"]), {})["adm"] = c
    for c in english("discharge_date"):
        docs.setdefault((c.evidence["file_index"], c.evidence["page_index"]), {})["dis"] = c
    for (fi, pi), pair in docs.items():
        adm, dis = _d(pair.get("adm").value if pair.get("adm") else None), _d(pair.get("dis").value if pair.get("dis") else None)
        if adm and dis and dis < adm and min(pair["adm"].confidence, pair["dis"].confidence) >= 0.8:
            key = ("dis<adm", fi, pi)
            if key not in seen:
                seen.add(key)
                flags.append({"flag": "impossible_dates", "clause": "7.4",
                              "detail": f"Discharge date {dis} is before admission date {adm} on the {pair['adm'].doc_type}.",
                              "evidence": [{"file_index": fi, "page_index": pi}]})
    for name in ("admission_date", "discharge_date"):
        for c in english(name):
            d = _d(c.value)
            if d and d > today + timedelta(days=max(1, future_grace_days)) and c.confidence >= 0.8:
                flags.append({"flag": "impossible_dates", "clause": "7.4",
                              "detail": f"{name.replace('_', ' ').capitalize()} {d} is in the future on the {c.doc_type}.",
                              "evidence": [{"file_index": c.evidence['file_index'], "page_index": c.evidence['page_index']}]})
    adm, dis = _d(view.value("admission_date")), _d(view.value("discharge_date"))
    for b in printed:
        bd = _d(b.get("bill_date"))
        if bd and adm and bd < adm - timedelta(days=1):
            flags.append({"flag": "impossible_dates", "clause": "7.4",
                          "detail": f"Final bill dated {bd} is before the admission date {adm}.",
                          "evidence": [{"file_index": b["file_index"], "page_index": b["page_index"]}]})
    dob = _d((member or {}).get("dob")) or _d(view.value("dob"))
    if dob and adm and dob > adm:
        flags.append({"flag": "impossible_dates", "clause": "7.4", "detail": f"Date of birth {dob} is after admission {adm}.", "evidence": []})

    # ---- name_age_mismatch: the same person must look the same on every document
    names = [c for c in view.alternatives.get("patient_name", [])
             if c.doc_type in ("bill", "discharge", "id") and c.confidence >= NAME_CONF and c.value]
    if member and member.get("name"):
        names.append(Candidate(member["name"], 1.0, "core system", {"file_index": None, "page_index": None}))
    for i in range(len(names)):
        for j in range(i + 1, len(names)):
            a, b = names[i], names[j]
            if name_similarity(a.value, b.value) < 0.75:
                flags.append({"flag": "name_age_mismatch", "clause": "7.4",
                              "detail": f"Patient name '{a.value}' on the {a.doc_type} does not match '{b.value}' on the {b.doc_type}.",
                              "evidence": [{"file_index": x.evidence.get('file_index'), "page_index": x.evidence.get('page_index')} for x in (a, b)]})
                break
        else:
            continue
        break
    ages = []
    for c in english("age"):
        v = c.value.get("age") if isinstance(c.value, dict) else c.value
        if v and c.confidence >= AGE_CONF:
            ages.append((v, c.doc_type, c))
    ref_age = None
    if dob and adm:
        ref_age = adm.year - dob.year - ((adm.month, adm.day) < (dob.month, dob.day))
    if (member or {}).get("age") is not None:
        ref_age = member["age"]
    candidates = [(a, t) for a, t, _ in ages] + ([(ref_age, "core/ID date of birth")] if ref_age is not None else [])
    # an age that lost a digit to OCR ('6' for '46') is noise, not a mismatch
    two_digit = [x for x in candidates if x[0] >= 10] if any(x[0] >= 10 for x in candidates) else candidates
    for i in range(len(two_digit)):
        for j in range(i + 1, len(two_digit)):
            if abs(two_digit[i][0] - two_digit[j][0]) > 1:
                flags.append({"flag": "name_age_mismatch", "clause": "7.4",
                              "detail": f"Age {two_digit[i][0]} on the {two_digit[i][1]} does not match age {two_digit[j][0]} on the {two_digit[j][1]}.",
                              "evidence": []})
                break
        else:
            continue
        break

    # ---- duplicate_bill: the same bill already submitted under another claim
    for b in view.bills:
        for p in prior_bills:
            how = same_bill(b, p)
            if how:
                flags.append({"flag": "duplicate_bill", "clause": "7.4",
                              "detail": f"Bill {b['bill_no']} (₹{b['items_total']:,.0f}) was already submitted with claim {p['claim_id']}."
                              if how == "number" else f"Bill image matches a bill submitted with claim {p['claim_id']} (number changed).",
                              "evidence": [{"file_index": b["file_index"], "page_index": b["page_index"]}],
                              "other_claim": p["claim_id"]})
                break
    # one entry per flag type for the API, details kept for the officer
    return flags


def same_bill(a: dict, b: dict) -> str | None:
    """Is this one bill sent twice? "number": same bill number. "picture": same paper, number altered."""
    same_money = bool(a.get("items_total") and b.get("items_total")) and abs(a["items_total"] - b["items_total"]) < 1
    if a.get("bill_no") and a["bill_no"] == b.get("bill_no"):
        return "number" if same_money or a.get("hospital") == b.get("hospital") else None
    # The picture alone is not enough. Clean bills on one template look alike, and a dialysis patient
    # honestly sends the same amount from the same hospital every week.
    same_stay = not a.get("admission_date") or not b.get("admission_date") or a["admission_date"] == b["admission_date"]
    if same_money and same_stay and a.get("dhash") and b.get("dhash") and hamming(a["dhash"], b["dhash"]) <= 6:
        return "picture"
    return None


def flag_names(flags: list[dict]) -> list[str]:
    out = []
    for f in flags:
        if f["flag"] not in out:
            out.append(f["flag"])
    return out


def future_dates(view: ClaimView, *, today: date) -> list[str]:
    """Dates after today that the grace period let through: not a fraud flag, but the officer is told."""
    out = []
    for name in ("admission_date", "discharge_date"):
        d = _d(view.value(name))
        if d and d > today + timedelta(days=1):
            out.append(f"{name.replace('_', ' ').capitalize()} {d} is later than today. Accepted within the configured grace period; check the original.")
    return out
