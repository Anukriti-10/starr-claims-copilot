"""Member lookup with a fallback chain: core system → ID card on the claim."""
from __future__ import annotations

import logging
import threading
import time

import httpx

from app.config import settings

from .soap_client import CoreClient, CoreError, CoreUnavailable

log = logging.getLogger("core")
_client: CoreClient | None = None
_cache: dict[str, tuple[float, dict]] = {}
_lock = threading.Lock()
CACHE_TTL_S = 600
_status = "not checked yet"


def status() -> str:
    """For /healthz: "ok", or what was wrong the last time we spoke to the core."""
    return "not used" if settings.core_mode == "documents" else _status


def _remember(exc: CoreError | None) -> None:
    global _status
    text = str(exc or "").lower()
    if isinstance(exc, CoreUnavailable) or "bad xml" in text:
        _status = "not answering"
    elif any(w in text for w in ("credential", "auth_failed", "session token")):
        _status = "login refused: check CORE_USERNAME and CORE_PASSWORD"
    else:
        _status = "ok"               # it answered, even if it does not know this policy


def check() -> str:
    """Sign in once at start-up. A wrong password then shows on /healthz within seconds, not claim by claim."""
    try:
        client().sign_in()
        _remember(None)
    except CoreError as exc:
        _remember(exc)
        log.error("core system check failed: %s", exc)
    return _status


def client() -> CoreClient:
    global _client
    with _lock:
        if _client is None:
            if settings.core_mode == "mock":
                from fastapi.testclient import TestClient  # in-process call into our own mock router
                from app.main import app
                from .mock_core import MOCK_PASSWORD
                tc = TestClient(app)
                _client = CoreClient(url="http://testserver/mock-core/", username="sandbox", password=MOCK_PASSWORD,
                                     transport=_TestTransport(tc))
            else:
                _client = CoreClient()
        return _client


class _TestTransport(httpx.BaseTransport):
    def __init__(self, tc):
        self.tc = tc

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        r = self.tc.post(request.url.path, content=request.content, headers=dict(request.headers))
        return httpx.Response(r.status_code, content=r.content, headers=r.headers)


def member_for(policy_number: str | None, id_card: dict) -> tuple[dict, str, str | None]:
    """Return (member, source, error). Source is 'core', 'cache' or 'id_card'."""
    if settings.core_mode == "documents" or not policy_number:
        return id_card, "id_card", None
    hit = _cache.get(policy_number)
    if hit and hit[0] > time.time():
        return hit[1], "cache", None
    try:
        m = client().get_member(policy_number)
        if not m.get("plan"):
            raise CoreError("member record has no plan")
        _cache[policy_number] = (time.time() + CACHE_TTL_S, m)
        _remember(None)
        return m, "core", None
    except CoreError as exc:
        _remember(exc)
        log.warning("core lookup failed for %s: %s", policy_number, exc)
        return id_card, "id_card", str(exc)
