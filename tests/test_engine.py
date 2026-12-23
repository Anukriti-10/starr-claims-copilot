"""Rules engine against hand-built facts. Amounts are the gold-set answers."""
from datetime import date
from decimal import Decimal as D

from app.adjudication.engine import ClaimFacts, Line, adjudicate


def facts(plan, si, age, items, room=("normal", None, None), diagnosis="Dengue fever", start=date(2023, 4, 1), adm=date(2026, 11, 21), network=True):
    return ClaimFacts(plan=plan, sum_insured=D(si), age_at_admission=age, first_policy_start=start, admission_date=adm,
                      discharge_date=adm, diagnosis=diagnosis, procedure=None, room_type=room[0],
                      room_rate=D(room[1]) if room[1] else None, room_days=room[2],
                      lines=[Line(d, D(a)) for d, a in items], network=network)


def test_proportionate_deduction_clm003():
    f = facts("smart", 1_000_000, 50, [("Room rent", 108000), ("Nursing charges", 4800), ("Doctor visit charges", 7200),
               ("Pharmacy", 11100), ("Diagnostics", 4800), ("Consumables", 1200), ("Admission kit", 1200),
               ("Cosmetic charges", 400), ("Attendant charges", 600)], room=("normal", 18000, 6))
    a = adjudicate(f)
    assert (a.payable, a.base_decision) == (83767, "partial")
    assert a.clauses_applied == ["4.1", "4.2", "5.1"]


def test_line_rounding_clm015():
    f = facts("smart", 1_000_000, 41, [("Room rent", 72000), ("Nursing charges", 3200), ("Doctor visit charges", 4800),
               ("Pharmacy", 8900), ("Diagnostics", 4000), ("Consumables", 2500), ("Documentation charges", 1200),
               ("Attendant charges", 400)], room=("normal", 18000, 4))
    assert adjudicate(f).payable == 59845


def test_senior_cataract_then_copay_clm013():
    f = facts("senior", 300_000, 75, [("Room rent", 4500), ("Surgeon fees", 25000), ("Implants", 15900), ("Pharmacy", 5700),
               ("Diet charges for attendant", 600)], room=("normal", 4500, 1), diagnosis="Cataract")
    a = adjudicate(f)
    assert (a.payable, a.base_decision) == (24000, "partial")
    assert {"4.3", "6.1"} <= set(a.clauses_applied)


def test_only_small_non_payables_is_approve_clm001():
    f = facts("smart", 500_000, 52, [("Room rent", 30000), ("Pharmacy", 21300), ("Diet charges for attendant", 400), ("Gloves", 250)],
              room=("normal", 5000, 6))
    a = adjudicate(f)
    assert (a.payable, a.base_decision) == (51300, "approve")


def test_large_non_payables_is_partial_clm002():
    f = facts("smart", 300_000, 40, [("Room rent", 10800), ("Pharmacy", 19100), ("Toiletries", 1200),
               ("Diet charges for attendant", 1200), ("Attendant charges", 600)], room=("icu", 5400, 2))
    a = adjudicate(f)
    assert (a.payable, a.base_decision) == (29900, "partial")


def test_initial_waiting_period_rejects_illness():
    f = facts("family", 500_000, 30, [("Room rent", 10000)], start=date(2026, 11, 1), adm=date(2026, 11, 20))
    a = adjudicate(f)
    assert (a.payable, a.base_decision, a.clauses_applied) == (0, "reject", ["3.1"])


def test_initial_waiting_period_does_not_apply_to_accidents():
    f = facts("family", 500_000, 30, [("Pharmacy", 10000)], diagnosis="Fracture of radius", start=date(2026, 11, 1), adm=date(2026, 11, 20))
    assert adjudicate(f).payable == 10000


def test_specific_waiting_period_cataract():
    f = facts("smart", 500_000, 60, [("Surgeon fees", 30000)], diagnosis="Cataract", start=date(2025, 6, 1), adm=date(2026, 11, 20))
    a = adjudicate(f)
    assert (a.base_decision, a.clauses_applied) == ("reject", ["3.2"])


def test_smart_copay_only_from_61():
    items = [("Room rent", 10000), ("Pharmacy", 10000)]
    assert adjudicate(facts("smart", 1_000_000, 60, items, room=("normal", 5000, 2))).payable == 20000
    assert adjudicate(facts("smart", 1_000_000, 61, items, room=("normal", 5000, 2))).payable == 18000


def test_unknown_plan_cannot_be_decided():
    f = facts(None, 500_000, 40, [("Room rent", 1000)])
    assert adjudicate(f).base_decision == "query"
