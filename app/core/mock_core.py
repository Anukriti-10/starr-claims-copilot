"""A stand-in for the core system, mounted at /mock-core/ for development and tests.

Behaves like the brief describes: SOAP/XML, slow responses, sessions that expire.
It copies the live sandbox: same operations, field names, plan codes and fault codes.
mock_members.json holds the sandbox's own (synthetic) records for the public claims pack, so the
evals see the real policy start dates. The real core is the source of truth: use CORE_MODE=soap.
"""
from __future__ import annotations

import json
import random
import secrets
import time
from pathlib import Path
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape

from fastapi import APIRouter, Request, Response

from app.config import settings

from . import contract as C

router = APIRouter()
MEMBERS = json.loads(Path(__file__).with_name("mock_members.json").read_text())
SESSION_TTL_S, SESSION_CALLS = 300, 25
MOCK_PASSWORD = "mock-only"               # not the sandbox password
_sessions: dict[str, float] = {}
_decisions: dict[str, dict] = {}
_by_key: dict[str, dict] = {}
_calls: dict[str, int] = {}


def _delay():
    lo, hi = (float(x) for x in settings.mock_core_latency.split("-"))
    time.sleep(random.uniform(lo, hi))


def _env(op: str, fields: dict) -> str:
    inner = "".join(f"<c:{k}>{escape(str(v))}</c:{k}>" for k, v in fields.items() if v is not None)
    return (f'<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/" xmlns:c="{C.NAMESPACE}">'
            f"<soapenv:Body><c:{op}Response>{inner}</c:{op}Response></soapenv:Body></soapenv:Envelope>")


def _fault(msg: str, error: str = "INVALID_REQUEST", code: str = "soapenv:Client") -> Response:
    xml = ('<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/"><soapenv:Body><soapenv:Fault>'
           f"<faultcode>{code}</faultcode><faultstring>{escape(msg)}</faultstring><detail><ErrorCode>{error}</ErrorCode></detail></soapenv:Fault></soapenv:Body></soapenv:Envelope>")
    return Response(xml, status_code=500, media_type="text/xml")


@router.post("/mock-core/")
async def soap(request: Request) -> Response:
    _delay()
    root = ET.fromstring(await request.body())
    body = next(el for el in root.iter() if el.tag.rsplit("}", 1)[-1] == "Body")
    call = list(body)[0]
    op = call.tag.rsplit("}", 1)[-1]
    args = {el.tag.rsplit("}", 1)[-1]: (el.text or "") for el in call}
    ops = {v["name"]: k for k, v in C.OPERATIONS.items()}
    kind = ops.get(op)
    if kind is None:
        return _fault(f"Unknown operation {op}")
    if kind == "login":
        if args.get("Username") != "sandbox" or args.get("Password") != MOCK_PASSWORD:
            return _fault("Invalid credentials", "AUTH_FAILED")
        tok = secrets.token_hex(12)
        _sessions[tok], _calls[tok] = time.time() + SESSION_TTL_S, 0
        return Response(_env(op, {"SessionToken": tok}), media_type="text/xml")
    tok = args.get("SessionToken", "")
    _calls[tok] = _calls.get(tok, 0) + 1
    if _sessions.get(tok, 0) < time.time() or _calls[tok] > SESSION_CALLS:
        return _fault("Session expired", "SESSION_EXPIRED")
    if kind == "member":
        m = MEMBERS.get(args.get("PolicyNumber", ""))
        if not m:
            return _fault("Policy not found", "POLICY_NOT_FOUND")
        return Response(_env(op, {"PolicyNumber": args["PolicyNumber"], "Plan": m["plan"], "MemberName": m["name"], "Age": m["age"],
                                  "Gender": m["gender"], "DateOfBirth": m["dob"], "SumInsured": m["sum_insured"],
                                  "FirstPolicyStartDate": m["first_policy_start"]}), media_type="text/xml")
    if kind == "submit":
        key = args.get(C.OPERATIONS["submit"]["fields"]["idempotency_key"], "")
        if key and key in _by_key:                 # same RequestId again: return the first result, do not double-book
            return Response(_env(op, _by_key[key]), media_type="text/xml")
        rec = {"ReferenceNumber": f"CORE-{secrets.token_hex(4).upper()}", "Status": "RECEIVED"}
        _decisions[args.get("ClaimId", "")] = rec | {"PayableAmount": args.get("PayableAmount")}
        _by_key[key] = rec
        return Response(_env(op, rec), media_type="text/xml")
    if kind == "status":                           # the live core says PENDING for a claim it has never seen
        return Response(_env(op, _decisions.get(args.get("ClaimId", "")) or {"Status": "PENDING"}), media_type="text/xml")
    return _fault("Not implemented")
