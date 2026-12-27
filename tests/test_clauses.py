"""M3: the LLM interprets clause wording; only verified citations are used, and the engine still does the maths."""
from datetime import date
from decimal import Decimal as D

from app.adjudication.engine import ClaimFacts, Line, adjudicate
from app.llm import clauses


def fake_llm(response):
    return lambda system, prompt, images=None, max_tokens=0: (response, {"provider": "test", "model": "t", "input_tokens": 0,
                                                                         "output_tokens": 0, "cost_inr": 0.0, "latency_s": 0.0})


def facts(diagnosis, lines, start=date(2023, 4, 1), interpretation=None):
    return ClaimFacts(plan="smart", sum_insured=D(500000), age_at_admission=40, first_policy_start=start,
                      admission_date=date(2026, 11, 20), discharge_date=date(2026, 11, 22), diagnosis=diagnosis,
                      procedure=None, room_type="normal", room_rate=D(4000), room_days=2,
                      lines=[Line(d, D(a)) for d, a in lines], interpretation=interpretation)


def test_verified_condition_drives_the_waiting_period(monkeypatch):
    clauses._cache.clear()
    monkeypatch.setattr(clauses.client, "chat_json", fake_llm({
        "condition": {"value": "kidney stones", "clause": "3.2", "quote": "kidney stones is payable only after 24 months"}}))
    interp, _ = clauses.interpret("smart", "Ureteric stone", None, [])
    assert interp["condition"]["value"] == "kidney stones"
    a = adjudicate(facts("Ureteric stone", [("Room rent", 8000), ("Pharmacy", 5000)], start=date(2025, 6, 1), interpretation=interp))
    assert (a.base_decision, a.clauses_applied) == ("reject", ["3.2"])


def test_invented_citation_is_rejected(monkeypatch):
    clauses._cache.clear()
    monkeypatch.setattr(clauses.client, "chat_json", fake_llm({
        "condition": {"value": "kidney stones", "clause": "3.2", "quote": "renal stones wait 36 months"}}))
    interp, _ = clauses.interpret("smart", "Ureteric stone", None, [])
    assert interp["condition"] is None and interp["rejected"]
    a = adjudicate(facts("Ureteric stone", [("Room rent", 8000), ("Pharmacy", 5000)], start=date(2025, 6, 1), interpretation=interp))
    assert a.payable == 13000


def test_unknown_line_read_as_non_payable(monkeypatch):
    clauses._cache.clear()
    monkeypatch.setattr(clauses.client, "chat_json", fake_llm({
        "lines": [{"description": "Patient welcome kit", "category": "np_admission_kit", "clause": "5.1", "quote": "admission kit, toiletries"}]}))
    interp, _ = clauses.interpret("smart", "Dengue fever", None, ["Patient welcome kit"])
    a = adjudicate(facts("Dengue fever", [("Room rent", 8000), ("Patient welcome kit", 900)], interpretation=interp))
    line = next(l for l in a.lines if l["description"] == "Patient welcome kit")
    assert line["payable"] == 0 and "5.1" in line["clauses"]
    assert a.payable == 8000


def test_interpretation_never_overrides_the_tables(monkeypatch):
    # 'Cataract' is matched by the tables; a model answer of 'none' must not remove the sub-limit
    interp = {"condition": {"value": "none", "clause": "3.2", "quote": "payable only after 24 months"}, "lines": {}}
    a = adjudicate(facts("Cataract", [("Surgeon fees", 60000)], interpretation=interp))
    assert a.payable == 40000


def test_model_only_exclusion_goes_to_an_officer_not_to_zero():
    interp = {"excluded": {"value": True, "clause": "5.2", "quote": "Cosmetic treatment"}, "lines": {}}
    a = adjudicate(facts("Rhinoplasty", [("Surgeon fees", 60000)], interpretation=interp))
    assert "possible_exclusion" in a.blockers and a.payable == 60000


def test_a_reading_that_changes_the_money_needs_an_officer(monkeypatch):
    """The model may read a clause, but it never decides the money: the claim shows both amounts and waits."""
    import app.pipeline as pipeline
    from test_core_down import run
    from app.db import init_db
    init_db()                                                      # one claim id for all runs: two would be a duplicate bill
    monkeypatch.setattr(pipeline, "KNOWN_DIAGNOSES", [])          # as if the tables did not know dengue fever
    monkeypatch.setattr(pipeline.llm, "enabled", lambda: True)
    reading = {"value": "none", "clause": "3.2", "quote": "payable only after 24 months"}
    monkeypatch.setattr(pipeline.clauses, "interpret", lambda *a: ({"condition": reading, "lines": {}}, None))
    assert run("CORE-DOWN")[:3] == ("approve", 51300, [])
    reading["value"] = "cataract"                                  # wrong, but with a real quote
    decision, payable, blockers, reasons = run("CORE-DOWN")
    assert (decision, payable, blockers) == ("query", 40000, ["changed_by_model"]) and "approve, ₹51,300" in reasons
