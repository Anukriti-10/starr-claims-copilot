"""SOAP adapter against the mock: login, member lookup, session expiry, idempotent submit."""
import httpx
from fastapi.testclient import TestClient

from app.core import mock_core
from app.core.service import _TestTransport
from app.core.soap_client import CoreClient
from app.main import app


def client():
    return CoreClient(url="http://testserver/mock-core/", username="sandbox", password=mock_core.MOCK_PASSWORD,
                      transport=_TestTransport(TestClient(app)))


def test_member_lookup():
    m = client().get_member("STH2400074")
    assert m["plan"] == "SMART" and m["sum_insured"] == 500000 and m["first_policy_start"] == "2024-01-20"


def test_session_expiry_relogs_once():
    c = client()
    c.get_member("STH2400074")
    mock_core._sessions.clear()               # every session expires
    assert c.get_member("STH2400074")["plan"]


def test_submit_is_idempotent():
    c = client()
    a = c.submit_decision("T1", "STH2400074", "approve", 100, "ok", "key-1")
    b = c.submit_decision("T1", "STH2400074", "approve", 100, "ok", "key-1")
    assert a["reference"] == b["reference"]


def test_session_call_limit_relogs():
    c = client()
    for _ in range(mock_core.SESSION_CALLS + 2):      # the live core ends a session after 25 calls
        assert c.get_member("STH2400074")["plan"] == "SMART"


def test_unknown_claim_is_pending_without_a_reference():
    st = client().claim_status("NEVER-SENT")
    assert st == {"status": "PENDING", "reference": None, "payable_amount": None}


def test_status_reports_what_the_core_booked():
    c = client()
    sent = c.submit_decision("T2", "STH2400074", "partial", 4321, "ok", "key-2")
    st = c.claim_status("T2")
    assert (st["reference"], st["payable_amount"]) == (sent["reference"], 4321)
