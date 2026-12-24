"""A stand-in for the core system, mounted at /mock-core/ for development and tests.

Behaves like the brief describes: SOAP/XML, slow responses, sessions that expire.
Member data comes from mock_members.json (built from the claims pack ID cards).
The real core is the source of truth; set CORE_MODE=soap to use it.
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
SESSION_TTL_S = 120
_sessions: dict[str, float] = {}
_decisions: dict[str, dict] = {}
_by_key: dict[str, str] = {}


def _delay():
    lo, hi = (float(x) for x in settings.mock_core_latency.split("-"))
    time.sleep(random.uniform(lo, hi))


def _env(op: str, fields: dict) -> str:
    inner = "".join(f"<c:{k}>{escape(str(v))}</c:{k}>" for k, v in fields.items() if v is not None)
    return (f'<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/" xmlns:c="{C.NAMESPACE}">'
            f"<soapenv:Body><c:{op}Response>{inner}</c:{op}Response></soapenv:Body></soapenv:Envelope>")


def _fault(msg: str, code: str = "soapenv:Client") -> Response:
    xml = ('<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/"><soapenv:Body><soapenv:Fault>'
           f"<faultcode>{code}</faultcode><faultstring>{escape(msg)}</faultstring></soapenv:Fault></soapenv:Body></soapenv:Envelope>")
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
        if args.get("Username") != "sandbox" or args.get("Password") != "starr-sandbox":
            return _fault("Invalid credentials")
        tok = secrets.token_hex(12)
        _sessions[tok] = time.time() + SESSION_TTL_S
        return Response(_env(op, {"SessionToken": tok, "ExpiresInSeconds": SESSION_TTL_S}), media_type="text/xml")
    if _sessions.get(args.get("SessionToken", ""), 0) < time.time():
        return _fault("Session expired or invalid token")
    if kind == "member":
        m = MEMBERS.get(args.get("PolicyNumber", ""))
        if not m:
            return _fault("Policy not found")
        return Response(_env(op, {"MemberName": m["name"], "Plan": m["plan"], "DateOfBirth": m["dob"],
                                  "SumInsured": int(m["sum_insured"]), "FirstPolicyStartDate": m["first_policy_start"],
                                  "PolicyStatus": "Active"}), media_type="text/xml")
    if kind == "submit":
        key = args.get(C.OPERATIONS["submit"]["fields"]["idempotency_key"], "")
        if key in _by_key:                         # same key again: return the original, do not double-book
            return Response(_env(op, _decisions[_by_key[key]]), media_type="text/xml")
        ref = f"CORE-{secrets.token_hex(4).upper()}"
        rec = {"ReferenceNumber": ref, "ClaimStatus": "Received", "ClaimId": args.get("ClaimId")}
        _decisions[args.get("ClaimId", "")] = rec
        _by_key[key] = args.get("ClaimId", "")
        return Response(_env(op, rec), media_type="text/xml")
    if kind == "status":
        rec = _decisions.get(args.get("ClaimId", ""))
        return Response(_env(op, rec or {"ClaimStatus": "NotFound"}), media_type="text/xml")
    return _fault("Not implemented")
