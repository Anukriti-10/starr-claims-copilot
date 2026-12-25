"""Change request M7: day-care claims, the non-network co-pay and the 1 Jan 2027 cut-off."""
from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app.pipeline as pipeline
from app.adjudication import claim_type as ctype
from app.config import settings
from app.db import init_db, session_scope
from app.fraud.signals import detect, future_dates
from app.ingestion.reconcile import Candidate, ClaimView
from app.jobs import run_one
from app.main import app
from app.models import BillFingerprint, Claim, Hospital, Job
from app.rollout import requeue_outdated
from evals import change_request as cr

FIX = Path(__file__).parent / "fixtures"
CASES = cr.cases()


@pytest.fixture(autouse=True)
def clean():
    """Each test starts without claims left over from another one."""
    init_db()
    with session_scope() as s:
        for model in (Job, Claim, Hospital, BillFingerprint):
            s.query(model).delete()


@pytest.mark.parametrize("case", CASES["rules"], ids=lambda c: c["id"])
def test_rule_cases(case):
    assert cr.decide(case) == case["after"]
    old = cr.decide(case, "2026")
    assert {k: old[k] for k in case["before"]} == case["before"]


def test_copays_are_added_not_compounded():
    from app.adjudication.engine import adjudicate
    a = adjudicate(cr.facts(CASES["rules"][0]))
    step = next(s for s in a.steps if s.rule == "Co-payment")
    assert step.clause == "6.1, CR-2" and "35%, capped at 30%" in step.explanation


@pytest.mark.parametrize("text,expected", [
    ("Admitted for a day care procedure", True), ("DAY-CARE SUMMARY", True), ("Daycare admission", True), ("day \u2013 care unit", True),
    ("This was not a day care admission", False), ("Day care: No", False), ("Cared for daily", False), ("", False), (None, False)])
def test_day_care_wording(text, expected):
    assert ctype.says_day_care(text) is expected


def test_same_date_is_day_care_and_overnight_is_not():
    d = date(2027, 1, 5)
    assert ctype.detect(d, d, "")[0] == "daycare"
    assert ctype.detect(d, date(2027, 1, 6), "")[0] == "inpatient"
    assert ctype.detect(None, None, "")[0] == "inpatient"


def view(adm, dis):
    ev = {"file_index": 0, "page_index": 0}
    c = {"admission_date": Candidate(adm, 0.95, "discharge", ev), "discharge_date": Candidate(dis, 0.95, "discharge", ev)}
    return ClaimView(fields=c, alternatives={k: [v] for k, v in c.items()})


def test_future_dates_need_the_grace_period_and_real_nonsense_is_still_flagged():
    today, v = date(2026, 12, 25), view("2027-01-05", "2027-01-05")
    assert {f["flag"] for f in detect(v, today=today, prior_bills=[])} == {"impossible_dates"}
    assert detect(v, today=today, prior_bills=[], future_grace_days=45) == []
    assert len(future_dates(v, today=today)) == 2
    assert detect(view("2027-06-05", "2027-06-05"), today=today, prior_bills=[], future_grace_days=45)      # beyond the grace
    assert detect(view("2027-01-05", "2027-01-02"), today=today, prior_bills=[], future_grace_days=45)      # out before in


def through_the_hook(tc, monkeypatch, case, claim_id=None, network="case"):
    folder = FIX / "cr" / case["claim_id"]
    monkeypatch.setattr(pipeline, "download", lambda url: ((folder / url.rsplit("/", 1)[-1]).read_bytes(), url.rsplit("/", 1)[-1]))
    monkeypatch.setattr(settings, "future_date_grace_days", 3650)
    body = {"claim_id": claim_id or case["claim_id"], "policy_number": case["policy_number"],
            "files": [f"https://files.example/{p.name}" for p in sorted(folder.glob("*.pdf"))]}
    if network == "case":
        body["network"] = case["network"]
    url = tc.post("/api/eval/claims", json=body).json()["status_url"]
    while run_one():
        pass
    out = tc.get(url).json()
    assert out["status"] == "ready", out
    return out["result"]


@pytest.mark.parametrize("case", CASES["documents"], ids=lambda c: c["claim_id"])
def test_documents_through_the_hook(monkeypatch, case):
    with TestClient(app) as tc:
        res = through_the_hook(tc, monkeypatch, case)
    assert {"decision": res["decision"], "payable": res["payable_amount"], "claim_type": res["claim_type"]} == case["after"]
    assert set(res) == {"decision", "payable_amount", "fields", "fraud_flags", "claim_type"} and res["fraud_flags"] == []
    assert (res["fields"]["admission_date"], res["fields"]["discharge_date"]) == (case["admission"], case["discharge"])
    assert res["fields"]["total_billed"] == sum(a for _, a in case["items"])


def test_officer_sets_an_unknown_network_and_it_is_remembered(monkeypatch):
    case = CASES["documents"][0]
    with TestClient(app) as tc:
        res = through_the_hook(tc, monkeypatch, case, "NET1", network=None)
        assert res["decision"] == "query" and res["payable_amount"] == 24000        # shown as if in network, but not decided
        tc.post("/api/auth/login", json={"username": "officer", "password": settings.officer_password})
        assert "15% co-pay" in " ".join(tc.get("/api/claims/NET1").json()["detail"]["reasons"])
        assert tc.post("/api/claims/NET1/network", json={"network": False}).status_code == 200
        while run_one():
            pass
        c = tc.get("/api/claims/NET1").json()
        assert (c["decision"], c["payable_amount"], c["network"], c["claim_type"]) == ("partial", 21000, False, "daycare")
        assert {"4.3", "5.1", "6.1", "CR-1", "CR-2"} == set(c["detail"]["citations"])
        assert any(a["action"] == "network_set" for a in c["audit"])
        # the next claim from this hospital, also without a status, uses what the officer said
        again = through_the_hook(tc, monkeypatch, case, "NET2", network=None)
        assert again["payable_amount"] == 21000 and again["fraud_flags"] == ["duplicate_bill"]
        # once decided it is locked: changing the network could contradict what the core was told
        assert tc.post("/api/claims/NET1/review", json={"action": "approve"}).status_code == 200
        assert tc.post("/api/claims/NET1/network", json={"network": True}).status_code == 409


def test_release_requeues_only_claims_that_got_the_wrong_rules():
    init_db()

    def claim(cid, admitted, status="ready", review="pending", version=None):
        detail = {"rules_version": version} if version else {"x": 1}
        return Claim(id=cid, status=status, review_status=review, detail=detail if status == "ready" else None,
                     result={"fields": {"admission_date": admitted}} if status == "ready" else None)
    with session_scope() as s:
        s.add_all([claim("OLD-2026", "2026-12-30"), claim("OLD-2027", "2027-01-05"), claim("OLD-2027-DECIDED", "2027-01-05", review="approved"),
                   claim("NEW-2027", "2027-01-05", version="2027"), claim("WAITING", "", status="queued")])
    with session_scope() as s:
        assert requeue_outdated(s) == ["OLD-2027"]
        assert requeue_outdated(s) == []            # safe to run again


def test_results_from_before_the_release_get_a_claim_type():
    with TestClient(app) as tc:
        with session_scope() as s:
            s.add(Claim(id="PRE-M7", status="ready", result={"decision": "approve", "payable_amount": 1, "fields": {}, "fraud_flags": []}))
        assert tc.get("/api/eval/claims/PRE-M7").json()["result"]["claim_type"] == "inpatient"
