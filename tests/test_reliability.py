"""Things that only go wrong in production: retries running out, two workers at once, a core that is down."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import pytest

import app.pipeline as pipeline
from app import audit
from app.db import init_db, session_scope
from app.ingestion import fetch
from app.jobs import enqueue, run_one
from app.models import AuditEvent, BillFingerprint, Claim, ClaimFile, CoreOutbox, Job


@pytest.fixture(autouse=True)
def clean():
    init_db()
    with session_scope() as s:
        for model in (Job, Claim, CoreOutbox, BillFingerprint):
            s.query(model).delete()


def test_claim_is_marked_failed_when_retries_run_out(monkeypatch):
    monkeypatch.setattr(pipeline, "download", lambda url: (_ for _ in ()).throw(fetch.FetchError("404")))
    with session_scope() as s:
        s.add(Claim(id="BAD", policy_number="STH2400074"))
        s.flush()
        s.add(ClaimFile(claim_id="BAD", position=0, filename="a.pdf", url="https://files.example/a.pdf"))
        enqueue(s, "BAD", max_attempts=1)
    assert run_one()
    with session_scope() as s:
        assert s.get(Claim, "BAD").status == "failed" and "404" in s.get(Claim, "BAD").error


def test_audit_chain_survives_parallel_writers():
    with session_scope() as s:
        s.query(AuditEvent).delete()

    def work(i):
        for k in range(10):
            with session_scope() as s:
                if k % 2:
                    enqueue(s, f"C{i}", "noop", delay_s=9999)      # some writers already hold the database lock
                audit.record(s, f"worker-{i}", "test", f"C{i}", {"k": k})
    with ThreadPoolExecutor(6) as ex:
        list(ex.map(work, range(6)))
    with session_scope() as s:
        assert audit.verify(s) == {"ok": True, "checked": 60}
        s.query(AuditEvent).filter(AuditEvent.id == s.query(AuditEvent.id).order_by(AuditEvent.id).offset(5).limit(1).scalar()).update({"actor": "someone else"})
    with session_scope() as s:
        assert audit.verify(s)["ok"] is False
        s.query(AuditEvent).delete()


class FakeCore:
    def __init__(self, statuses=(), down=False):
        self.statuses, self.down, self.keys = list(statuses), down, []

    def submit_decision(self, claim_id, policy, decision, payable, reason, key):
        self.keys.append(key)
        if self.down:
            raise RuntimeError("core is down")
        return {"reference": "R1", "status": "RECEIVED"}

    def claim_status(self, claim_id):
        return self.statuses.pop(0)


def push(monkeypatch, core, kind="core_push", payload=None):
    monkeypatch.setattr("app.core.service.client", lambda: core)
    with session_scope() as s:
        enqueue(s, "P1", kind, payload, max_attempts=1)
    assert run_one()


def outcome():
    with session_scope() as s:
        ob = s.query(CoreOutbox).filter_by(claim_id="P1").one()
        return ob.status, s.get(Claim, "P1").core_status, ob.idempotency_key


@pytest.fixture
def decided():
    with session_scope() as s:
        s.add(Claim(id="P1", policy_number="STH2400074", status="ready", decision="approve", payable_amount=500, final_decision="approve",
                    final_payable=500, review_status="approved", detail={"reasons": ["Claim type: inpatient."]}))


def test_push_that_fails_is_visible_and_a_retry_repeats_the_request_id(monkeypatch, decided):
    down = FakeCore(down=True)
    push(monkeypatch, down)
    assert outcome()[:2] == ("failed", "failed")
    up = FakeCore()
    push(monkeypatch, up)
    assert outcome()[0] == "sent" and up.keys == down.keys


def test_reconcile_needs_a_reference_and_compares_the_amount(monkeypatch, decided):
    push(monkeypatch, FakeCore())
    key = outcome()[2]
    push(monkeypatch, FakeCore([{"status": "PENDING", "reference": None, "payable_amount": None}]), "core_reconcile", {"key": key})
    assert outcome()[0] == "failed"                 # PENDING without a reference is not a confirmation
    push(monkeypatch, FakeCore([{"status": "RECEIVED", "reference": "R1", "payable_amount": 499}]), "core_reconcile", {"key": key})
    assert outcome()[:2] == ("mismatch", "mismatch")
    push(monkeypatch, FakeCore([{"status": "RECEIVED", "reference": "R1", "payable_amount": 500}]), "core_reconcile", {"key": key})
    assert outcome()[:2] == ("confirmed", "RECEIVED")


def test_redirect_to_an_internal_address_is_refused(monkeypatch):
    real = httpx.Client
    monkeypatch.setattr(fetch.socket, "getaddrinfo", lambda host, *_: [(0, 0, 0, "", ("93.184.216.34" if host == "files.example" else host, 0))])
    monkeypatch.setattr(fetch.settings, "allow_private_urls", False)
    bounce = httpx.MockTransport(lambda r: httpx.Response(302, headers={"location": "http://169.254.169.254/latest/meta-data"}))
    monkeypatch.setattr(fetch.httpx, "Client", lambda **k: real(transport=bounce, **k))
    with pytest.raises(fetch.FetchError, match="internal"):
        fetch.download("https://files.example/a.pdf")


def test_only_the_copy_of_a_bill_is_flagged_whatever_finishes_first(monkeypatch):
    folder, real, seen = Path(__file__).parent / "fixtures/cr/CRD2", pipeline.extract_file, {}

    def read_once(data, pos, name):         # the same three files every time: no need to run OCR again
        if name not in seen:
            seen[name] = real(data, pos, name)
        return seen[name]
    monkeypatch.setattr(pipeline, "extract_file", read_once)
    monkeypatch.setattr(pipeline.settings, "future_date_grace_days", 3650)
    with session_scope() as s:
        for cid in ("FIRST", "COPY"):
            s.add(Claim(id=cid, policy_number="STH2402479", network=True))
            s.flush()
            for i, f in enumerate(sorted(folder.glob("*.pdf"))):
                s.add(ClaimFile(claim_id=cid, position=i, filename=f.name, content=f.read_bytes(), size=1))

    def flags():
        with session_scope() as s:
            return {cid: s.get(Claim, cid).fraud_flags for cid in ("FIRST", "COPY")}
    pipeline.process_claim("COPY")          # a second worker was faster
    pipeline.process_claim("FIRST")
    while run_one():
        pass
    assert flags() == {"FIRST": [], "COPY": ["duplicate_bill"]}
    pipeline.process_claim("FIRST")         # sent again later: still the original
    assert not run_one() and flags() == {"FIRST": [], "COPY": ["duplicate_bill"]}


def test_two_events_never_get_the_same_time(monkeypatch):
    """The Windows clock can stand still for 16 ms. Two claims with one arrival time have no "first" one."""
    from datetime import datetime
    from app import models

    class StoppedClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 27, 10, 0, tzinfo=tz)
    monkeypatch.setattr(models, "datetime", StoppedClock)
    times = [models.now() for _ in range(5)]
    assert times == sorted(set(times)) and (times[-1] - times[0]).total_seconds() < 0.001
