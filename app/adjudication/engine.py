"""The rules engine: every rupee is computed here, never by the LLM.

Input is plain facts (member, dates, diagnosis, room, line items).
Output is the payable amount plus a trace: one step per rule that was checked,
with the clause it comes from, the amount before and after, and a sentence an
officer can read. Every line item also carries its own payable and reason.

Order of rules (fixed by the wording):
  coverage (3.1, 3.2, 5.2) → non-payables (5.1) → room rent limit and
  proportionate deduction (4.1, 4.2) → sub-limits (4.3) → co-pay (6.1)
  → sum insured cap (1.3) → round to the nearest rupee.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from app.policy import catalog

from .categorize import NON_PAYABLE, categorize, label

PROPORTIONATE = {"nursing", "doctor_visit", "surgeon", "anaesthetist", "ot"}


@dataclass
class Line:
    description: str
    amount: Decimal
    category: str = ""
    category_conf: float = 0.0
    payable: Decimal = Decimal(0)
    reasons: list[str] = field(default_factory=list)
    clauses: list[str] = field(default_factory=list)
    evidence: dict | None = None


@dataclass
class ClaimFacts:
    plan: str | None                      # 'smart' | 'family' | 'senior'
    sum_insured: Decimal | None
    age_at_admission: int | None
    first_policy_start: date | None
    admission_date: date | None
    discharge_date: date | None
    diagnosis: str | None
    procedure: str | None
    room_type: str | None                 # 'normal' | 'icu'
    room_rate: Decimal | None
    room_days: int | None
    lines: list[Line]
    network: bool | None = None
    claim_type: str = "inpatient"
    stated_total: Decimal | None = None


@dataclass
class Step:
    rule: str
    clause: str | None
    applied: bool
    before: str
    after: str
    explanation: str


@dataclass
class Adjudication:
    payable: int
    total_billed: int
    base_decision: str                   # approve | partial | reject (fraud may turn it into query later)
    steps: list[Step]
    lines: list[dict]
    clauses_applied: list[str]
    blockers: list[str]                  # reasons the engine could not decide alone
    notes: list[str]

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["steps"] = [asdict(s) for s in self.steps]
        return d


def _money(x: Decimal) -> str:
    return f"₹{x.quantize(Decimal('0.01')):,.2f}"


def _r(x: Decimal) -> int:
    return int(x.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _add_months(d: date, months: int) -> date:
    m = d.month - 1 + months
    y, m = d.year + m // 12, m % 12 + 1
    day = min(d.day, [31, 29 if y % 4 == 0 and (y % 100 or y % 400 == 0) else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][m - 1])
    return date(y, m, day)


def _matches_condition(text: str, condition: str) -> bool:
    t = (text or "").lower()
    stems = {"kidney stones": ["kidney stone", "renal calcul", "nephrolith", "urolith"],
             "knee replacement": ["knee replacement", "arthroplasty of knee", "tkr"],
             "inguinal hernia": ["inguinal hernia"], "hysterectomy": ["hysterectomy"], "cataract": ["cataract", "phaco"]}
    return any(s in t for s in stems.get(condition, [condition]))


def adjudicate(f: ClaimFacts) -> Adjudication:
    steps: list[Step] = []
    blockers: list[str] = []
    notes: list[str] = []
    clauses: set[str] = set()

    for ln in f.lines:
        if not ln.category:
            ln.category, ln.category_conf = categorize(ln.description)
    billed = sum((ln.amount for ln in f.lines), Decimal(0))
    if not f.lines and f.stated_total is not None:
        billed = f.stated_total

    if f.plan is None:
        blockers.append("plan_unknown")
        return Adjudication(0, _r(billed), "query", steps, _lines_out(f.lines), [], blockers,
                            ["Member plan could not be found in the core system or on the ID card."])
    p = catalog.plan(f.plan)
    st = catalog.settings()

    # ---- coverage: waiting periods and exclusions --------------------------------------------
    diag_text = " ".join(x for x in [f.diagnosis, f.procedure] if x)
    accident = any(k in diag_text.lower() for k in st["accident_keywords"])
    wp = p["waiting_periods"]
    if f.first_policy_start and f.admission_date:
        days_cover = (f.admission_date - f.first_policy_start).days
        if days_cover < wp["initial_days"] and not accident:
            steps.append(Step("Initial waiting period", "3.1", True, _money(billed), _money(Decimal(0)),
                              f"Admitted {days_cover} days after the first policy start ({f.first_policy_start}); "
                              f"illness within {wp['initial_days']} days is not payable."))
            return _reject(f, billed, steps, ["3.1"], notes)
        steps.append(Step("Initial waiting period", "3.1", False, _money(billed), _money(billed),
                          f"Covered for {days_cover} days at admission" + (" (accident: waiting period does not apply)." if accident and days_cover < wp['initial_days'] else ".")))
        for cond in wp["specific_conditions"]:
            if _matches_condition(diag_text, cond):
                eligible = _add_months(f.first_policy_start, wp["specific_months"])
                if f.admission_date < eligible:
                    steps.append(Step("Specific waiting period", "3.2", True, _money(billed), _money(Decimal(0)),
                                      f"{cond.title()} is payable only after {wp['specific_months']} months of cover "
                                      f"(from {eligible}); admitted {f.admission_date}."))
                    return _reject(f, billed, steps, ["3.2"], notes)
                steps.append(Step("Specific waiting period", "3.2", False, _money(billed), _money(billed),
                                  f"{cond.title()}: {wp['specific_months']}-month waiting period completed on {eligible}."))
    else:
        if any(_matches_condition(diag_text, c) for c in wp["specific_conditions"]):
            blockers.append("waiting_period_unverified")
        notes.append("First policy start date unavailable: waiting periods (3.1, 3.2) not verified.")

    if any(k in diag_text.lower() for k in ("cosmetic surgery", "cosmetic treatment", "self-inflicted", "self inflicted")):
        steps.append(Step("Exclusions", "5.2", True, _money(billed), _money(Decimal(0)),
                          "Treatment falls under the exclusions in 5.2."))
        return _reject(f, billed, steps, ["5.2"], notes)

    # ---- 5.1 non-payable items ---------------------------------------------------------------
    removed = Decimal(0)
    for ln in f.lines:
        ln.payable = ln.amount
        if ln.category in NON_PAYABLE:
            ln.payable = Decimal(0)
            ln.reasons.append(f"Not payable under 5.1 ({label(ln.category)[13:]}).")
            ln.clauses.append("5.1")
            removed += ln.amount
        elif ln.category == "unknown":
            blockers.append(f"uncategorised_item:{ln.description}")
            ln.reasons.append("Item not recognised; paid in full pending officer review.")
    clauses.add("5.1")   # always checked, cited like the insurer does
    running = billed - removed
    steps.append(Step("Non-payable items", "5.1", removed > 0, _money(billed), _money(running),
                      f"Removed {_money(removed)} of items listed in 5.1." if removed else "No non-payable items on the bill."))

    # ---- 4.1 / 4.2 room rent limit and proportionate deduction -------------------------------
    limit_hit = False
    room_lines = [ln for ln in f.lines if ln.category == "room_rent"]
    if room_lines and f.room_type:
        cap_cfg = p["room_rent"]["icu" if f.room_type == "icu" else "normal"]
        if "percent_of_sum_insured" in cap_cfg:
            if f.sum_insured is None:
                blockers.append("sum_insured_unknown")
                cap = None
            else:
                cap = f.sum_insured * Decimal(str(cap_cfg["percent_of_sum_insured"])) / 100
        else:
            cap = Decimal(str(cap_cfg["amount_per_day"]))
        room_amount = sum((ln.amount for ln in room_lines), Decimal(0))
        days = f.room_days or (max(1, (f.discharge_date - f.admission_date).days) if f.admission_date and f.discharge_date else 1)
        rate = f.room_rate or (room_amount / days)
        if cap is not None and rate > cap:
            limit_hit = True
            ratio = cap / rate
            before = running
            allowed_room = min(room_amount, cap * days)
            for ln in room_lines:
                ln.payable = (ln.amount * allowed_room / room_amount) if room_amount else Decimal(0)
                ln.reasons.append(f"Room rent capped at {_money(cap)}/day × {days} days (4.1).")
                ln.clauses.append("4.1")
            for ln in f.lines:
                if ln.category in PROPORTIONATE:
                    ln.payable = ln.amount * ratio
                    ln.reasons.append(f"Paid in proportion {_money(cap)}/{_money(rate)} = {float(ratio):.4f} (4.2).")
                    ln.clauses.append("4.2")
            for ln in f.lines:   # the insurer pays whole rupees per line (gold set: CLM015)
                ln.payable = Decimal(_r(ln.payable))
            running = sum((ln.payable for ln in f.lines), Decimal(0))
            clauses.update({"4.1", "4.2"})
            steps.append(Step("Room rent limit and proportionate deduction", "4.1, 4.2", True, _money(before), _money(running),
                              f"{'ICU' if f.room_type == 'icu' else 'Room'} charged at {_money(rate)}/day against a limit of "
                              f"{_money(cap)}/day. Room rent paid up to the limit; nursing, doctor, surgeon, anaesthetist and OT "
                              f"charges paid at {float(ratio) * 100:.2f}%. Pharmacy, implants, consumables and diagnostics not reduced."))
        elif cap is not None:
            steps.append(Step("Room rent limit", "4.1", False, _money(running), _money(running),
                              f"{'ICU' if f.room_type == 'icu' else 'Room'} rent {_money(rate)}/day is within the limit of {_money(cap)}/day."))
    elif room_lines:
        notes.append("Room type or rate not read from the bill; room rent limit not checked.")
        blockers.append("room_details_unknown")

    # ---- 4.3 sub-limits -----------------------------------------------------------------------
    for condition, cfg in p.get("sub_limits", {}).items():
        if _matches_condition(diag_text, condition):
            eyes = 2 if any(k in diag_text.lower() for k in ("both eyes", "bilateral")) else 1
            cap = Decimal(str(cfg["amount"])) * eyes
            if running > cap:
                steps.append(Step(f"{condition.title()} sub-limit", "4.3", True, _money(running), _money(cap),
                                  f"{condition.title()} is paid up to {_money(cap)} inclusive of all charges, after other deductions."))
                running, limit_hit = cap, True
                clauses.add("4.3")
            else:
                steps.append(Step(f"{condition.title()} sub-limit", "4.3", False, _money(running), _money(running),
                                  f"Within the {condition} sub-limit of {_money(cap)}."))
                clauses.add("4.3")

    # ---- 6.1 co-payment -----------------------------------------------------------------------
    for rule in p.get("co_pay", []):
        if _copay_applies(rule.get("when", {}), f):
            pct = Decimal(str(rule["percent"]))
            before = running
            running = running * (100 - pct) / 100
            limit_hit = True
            clauses.add(rule.get("clause", "6.1"))
            steps.append(Step("Co-payment", rule.get("clause", "6.1"), True, _money(before), _money(running),
                              f"Co-payment of {pct}% applied after all other deductions."))
    if not p.get("co_pay"):
        steps.append(Step("Co-payment", "6.1", False, _money(running), _money(running), "No co-payment on this plan."))

    # ---- 1.3 sum insured cap ------------------------------------------------------------------
    if f.sum_insured is not None and running > f.sum_insured:
        steps.append(Step("Sum insured", "1.3", True, _money(running), _money(f.sum_insured),
                          "Payable limited to the sum insured for the policy year."))
        running, limit_hit = f.sum_insured, True
        clauses.add("1.3")

    payable = _r(running)
    paid_ratio = (Decimal(payable) / billed) if billed else Decimal(0)
    if payable == 0:
        decision = "reject"
    elif limit_hit or paid_ratio < Decimal(str(st["approve_min_paid_ratio"])):
        decision = "partial"
    else:
        decision = "approve"
    notes.append(f"Paid {float(paid_ratio) * 100:.1f}% of the amount billed.")
    return Adjudication(payable, _r(billed), decision, steps, _lines_out(f.lines),
                        sorted(clauses, key=lambda c: [int(x) for x in c.split(".")]), blockers, notes)


def _copay_applies(when: dict, f: ClaimFacts) -> bool:
    """Conditions a co-pay rule may carry. New rule types (e.g. the change request) go here."""
    if "min_age" in when and (f.age_at_admission is None or f.age_at_admission < when["min_age"]):
        return False
    if "max_age" in when and (f.age_at_admission is None or f.age_at_admission > when["max_age"]):
        return False
    if "network" in when and f.network is not None and bool(f.network) != bool(when["network"]):
        return False
    if "network" in when and f.network is None:
        return False
    if "claim_types" in when and f.claim_type not in when["claim_types"]:
        return False
    return True


def _reject(f: ClaimFacts, billed: Decimal, steps: list[Step], clauses: list[str], notes: list[str]) -> Adjudication:
    for ln in f.lines:
        ln.payable = Decimal(0)
        ln.reasons.append(f"Claim not payable under {', '.join(clauses)}.")
    return Adjudication(0, _r(billed), "reject", steps, _lines_out(f.lines), clauses, [], notes)


def _lines_out(lines: list[Line]) -> list[dict]:
    return [{
        "description": ln.description, "category": ln.category, "category_label": label(ln.category),
        "category_confidence": ln.category_conf, "claimed": float(ln.amount),
        "payable": float(ln.payable.quantize(Decimal("0.01"))), "reasons": ln.reasons, "clauses": ln.clauses,
        "evidence": ln.evidence,
    } for ln in lines]
