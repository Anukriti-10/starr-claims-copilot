"""Adapter for Starr's legacy SOAP core (M6).

What the core does, and how we handle it:
  * slow (2-6 s)        → 15 s timeout; calls run in background jobs, never in the officer's request
  * sessions expire     → (5 minutes or 25 calls) one cached token; on a session fault, log in and retry once
  * flaky               → timeouts, 5xx and SYSTEM_BUSY are retried with exponential backoff + jitter
  * double submission   → every decision carries a RequestId saved in our outbox before the first send;
                          a retry sends the same id and the core returns the first result
"""
from __future__ import annotations

import logging
import random
import threading
import time
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape

import httpx

from app.config import settings

from . import contract as C

log = logging.getLogger("core")
SOAP_ENV = "http://schemas.xmlsoap.org/soap/envelope/"


class CoreError(Exception):
    pass


class SessionExpired(CoreError):
    pass


class CoreUnavailable(CoreError):
    pass


def build_envelope(op: str, values: dict) -> str:
    spec = C.OPERATIONS[op]
    inner = "".join(f"<c:{spec['fields'][k]}>{escape(str(v))}</c:{spec['fields'][k]}>"
                    for k, v in values.items() if k in spec["fields"] and v is not None)
    return (f'<?xml version="1.0" encoding="utf-8"?>'
            f'<soapenv:Envelope xmlns:soapenv="{SOAP_ENV}" xmlns:c="{C.NAMESPACE}">'
            f'<soapenv:Header/><soapenv:Body><c:{spec["name"]}>{inner}</c:{spec["name"]}></soapenv:Body></soapenv:Envelope>')


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()


def parse_response(xml_text: str) -> dict:
    """Flatten the SOAP body into {alias_key: text}; raise on faults."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise CoreError(f"bad XML from core: {exc}") from exc
    for el in root.iter():
        if _local(el.tag) == "fault":
            msg = " ".join(t.strip() for t in el.itertext() if t.strip())
            if any(w in msg.lower() for w in C.SESSION_FAULT_WORDS):
                raise SessionExpired(msg)
            if any(w in msg.lower() for w in C.RETRY_FAULT_WORDS):
                raise CoreUnavailable(msg)
            raise CoreError(msg)
    found: dict[str, str] = {}
    texts = {}
    for el in root.iter():
        if el.text and el.text.strip():
            texts.setdefault(_local(el.tag), el.text.strip())
    for key, aliases in C.RESPONSE_ALIASES.items():
        for a in aliases:
            if a.lower() in texts:
                found[key] = texts[a.lower()]
                break
    found["_raw"] = texts
    return found


class CoreClient:
    def __init__(self, url: str | None = None, username: str | None = None, password: str | None = None,
                 transport: httpx.BaseTransport | None = None, max_attempts: int = 4):
        self.url = url or settings.core_url
        self.username = username or settings.core_username
        self.password = password if password is not None else settings.core_password
        self.max_attempts = max_attempts
        self._token: str | None = None
        self._lock = threading.Lock()
        self._http = httpx.Client(timeout=settings.core_timeout_s, transport=transport)
        self.calls = 0

    # -- transport with retries --------------------------------------------------------------
    def _post(self, op: str, values: dict) -> dict:
        body = build_envelope(op, values)
        headers = {"Content-Type": "text/xml; charset=utf-8", "SOAPAction": C.SOAP_ACTION.format(op=C.OPERATIONS[op]["name"])}
        last: Exception | None = None
        for attempt in range(1, self.max_attempts + 1):
            try:
                self.calls += 1
                r = self._http.post(self.url, content=body.encode(), headers=headers)
                if r.status_code >= 500 and "fault" not in r.text.lower():
                    raise CoreUnavailable(f"HTTP {r.status_code}")
                return parse_response(r.text)
            except (httpx.TimeoutException, httpx.TransportError, CoreUnavailable) as exc:
                last = exc
                time.sleep(min(8.0, 0.5 * 2 ** (attempt - 1)) + random.uniform(0, 0.3))
        raise CoreUnavailable(f"{C.OPERATIONS[op]['name']} failed after {self.max_attempts} attempts: {last}")

    def _token_value(self, refresh: bool = False) -> str:
        with self._lock:
            if refresh or not self._token:
                res = self._post("login", {"username": self.username, "password": self.password})
                if not res.get("token"):
                    raise CoreError("login returned no session token")
                self._token = res["token"]
            return self._token

    def _call(self, op: str, values: dict) -> dict:
        try:
            return self._post(op, {"token": self._token_value(), **values})
        except SessionExpired:
            log.info("core session expired; logging in again")
            return self._post(op, {"token": self._token_value(refresh=True), **values})

    # -- operations ---------------------------------------------------------------------------
    def sign_in(self) -> None:
        self._token_value()

    def get_member(self, policy_number: str) -> dict:
        r = self._call("member", {"policy_number": policy_number})
        si = r.get("sum_insured")
        age = r.get("age")
        return {
            "policy_number": policy_number, "name": r.get("name"), "plan": r.get("plan"),
            "dob": r.get("dob"), "age": int(age) if age and age.isdigit() else None,
            "sum_insured": float(si.replace(",", "")) if si else None,
            "first_policy_start": r.get("first_policy_start"), "policy_status": r.get("policy_status"),
        }

    def submit_decision(self, claim_id: str, policy_number: str, decision: str, payable: int, reason: str, key: str) -> dict:
        r = self._call("submit", {"claim_id": claim_id, "policy_number": policy_number, "decision": decision.upper(),
                                  "payable_amount": payable, "reason": reason[:500], "idempotency_key": key})
        return {"reference": r.get("reference"), "status": r.get("claim_status")}

    def claim_status(self, claim_id: str) -> dict:
        r = self._call("status", {"claim_id": claim_id})
        amount = (r.get("payable_amount") or "").replace(",", "")
        return {"status": r.get("claim_status"), "reference": r.get("reference"),
                "payable_amount": round(float(amount)) if amount.replace(".", "", 1).isdigit() else None}
