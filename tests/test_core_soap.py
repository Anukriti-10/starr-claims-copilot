"""SOAP adapter against the mock: login, member lookup, session expiry, idempotent submit."""
import httpx
from fastapi.testclient import TestClient

from app.core import mock_core
from app.core.service import _TestTransport
from app.core.soap_client import CoreClient
from app.main import app


def client():
    return CoreClient(url="http://testserver/mock-core/", username="sandbox", password="starr-sandbox",
                      transport=_TestTransport(TestClient(app)))


def test_member_lookup():
    m = client().get_member("STH2400074")
    assert m["plan"] == "Starr Smart Health" and m["sum_insured"] == 500000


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
