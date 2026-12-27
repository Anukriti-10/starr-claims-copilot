"""What happened on 27 Dec 2026: the core password on the server had a typing mistake. The app ran, /healthz was
green, and 11 of 60 claims were answered without their waiting periods. These tests keep that from coming back."""
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app.pipeline as pipeline
from app.core import mock_core, service
from app.core.soap_client import CoreClient, CoreUnavailable
from app.db import init_db, session_scope
from app.main import app
from app.models import Claim, ClaimFile

CLAIM = Path(__file__).parent / "fixtures" / "CLM001"


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    init_db()
    service._cache.clear()
    monkeypatch.setattr(service, "_status", "not checked yet")
    yield
    service._cache.clear()


def core(password):
    return CoreClient(url="http://testserver/mock-core/", username="sandbox", password=password, transport=service._TestTransport(TestClient(app)))


def run(claim_id):
    with session_scope() as s:
        s.query(Claim).filter(Claim.id == claim_id).delete()
        s.query(ClaimFile).filter(ClaimFile.claim_id == claim_id).delete()
        s.add(Claim(id=claim_id, policy_number="STH2400074", network=True))
        s.flush()
        for i, f in enumerate(sorted(CLAIM.iterdir())):
            s.add(ClaimFile(claim_id=claim_id, position=i, filename=f.name, content=f.read_bytes(), size=1))
    pipeline.process_claim(claim_id)
    with session_scope() as s:
        c = s.get(Claim, claim_id)
        return c.decision, c.payable_amount, c.detail["hard_blockers"], " ".join(c.detail["reasons"])


def test_wrong_password_shows_on_healthz(monkeypatch):
    monkeypatch.setattr(service, "client", lambda: core("wrong"))
    assert "login refused" in service.check()
    r = TestClient(app).get("/healthz")
    assert r.status_code == 200 and r.json()["ok"] and "login refused" in r.json()["core"]
    monkeypatch.setattr(service, "client", lambda: core(mock_core.MOCK_PASSWORD))
    assert service.check() == "ok" and TestClient(app).get("/healthz").json()["core"] == "ok"


def test_an_unknown_policy_does_not_look_like_an_outage(monkeypatch):
    monkeypatch.setattr(service, "client", lambda: core(mock_core.MOCK_PASSWORD))
    member, source, error = service.member_for("STH9999999", {})
    assert (source, bool(error), service.status()) == ("id_card", True, "ok")


def test_no_core_no_approval(monkeypatch):
    class Down:
        def get_member(self, policy):
            raise CoreUnavailable("GetMemberDetails failed after 4 attempts")
    ocr, seen = pipeline.extract_file, {}
    monkeypatch.setattr(pipeline, "extract_file", lambda data, pos, name: seen.get(name) or seen.setdefault(name, ocr(data, pos, name)))
    monkeypatch.setattr(service, "client", Down)
    decision, _, blockers, reasons = run("CORE-DOWN")
    assert decision == "query" and "core_unavailable" in blockers and "waiting periods are not checked" in reasons
    assert service.status() == "not answering"
    monkeypatch.setattr(service, "client", lambda: core(mock_core.MOCK_PASSWORD))         # the core is back: process again
    assert run("CORE-DOWN")[:3] == ("approve", 51300, [])
    monkeypatch.setattr(pipeline.settings, "core_mode", "documents")                        # a site without a core works from the ID card
    monkeypatch.setattr(service.settings, "core_mode", "documents")
    assert run("CORE-DOWN")[0] == "approve"
