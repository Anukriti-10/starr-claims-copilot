"""The automated-test hook, exactly as the brief specifies. Enabled only with EVAL_HOOK_ENABLED=true.

POST /api/eval/claims {"claim_id","policy_number","files":[url,...],"network":true}
  → {"status_url": ".../api/eval/claims/<claim_id>"}
GET  status_url
  → {"status": "queued|processing|ready|failed", "result": {...} | null}
"""
from __future__ import annotations

import hashlib

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import delete
from sqlalchemy.orm import Session

from app import audit
from app.auth import db
from app.config import settings
from app.jobs import enqueue
from app.models import Claim, ClaimFile

router = APIRouter()


class EvalClaim(BaseModel):
    claim_id: str = Field(min_length=1, max_length=64)
    policy_number: str | None = None
    files: list[str] = Field(min_length=1, max_length=40)
    network: bool | None = None
    claim_type: str | None = None


def _require_enabled():
    if not settings.eval_hook_enabled:
        raise HTTPException(404, "Not found")


def _status_url(request: Request, claim_id: str) -> str:
    base = settings.public_base_url or str(request.base_url).rstrip("/")
    return f"{base}/api/eval/claims/{claim_id}"


@router.post("/api/eval/claims", dependencies=[Depends(_require_enabled)])
def submit(body: EvalClaim, request: Request, s: Session = Depends(db)) -> dict:
    digest = hashlib.sha256(("|".join(body.files) + f"|{body.policy_number}|{body.network}").encode()).hexdigest()
    c = s.get(Claim, body.claim_id)
    if c and c.files_digest == digest and c.status != "failed":
        return {"status_url": _status_url(request, body.claim_id)}     # same request again: idempotent
    if c is None:
        c = Claim(id=body.claim_id)
        s.add(c)
    c.policy_number, c.network, c.source, c.files_digest = body.policy_number, body.network, "eval", digest
    c.claim_type = body.claim_type or "inpatient"
    c.status, c.stage, c.progress, c.result, c.error = "queued", "queued", 0, None, None
    s.flush()
    s.execute(delete(ClaimFile).where(ClaimFile.claim_id == body.claim_id))
    for i, url in enumerate(body.files):
        s.add(ClaimFile(claim_id=body.claim_id, position=i, filename=url.rsplit("/", 1)[-1][:255], url=url))
    enqueue(s, body.claim_id, "process", priority=0)
    audit.record(s, "eval-hook", "claim_received", body.claim_id, {"files": len(body.files), "network": body.network})
    s.commit()
    return {"status_url": _status_url(request, body.claim_id)}


@router.get("/api/eval/claims/{claim_id}", dependencies=[Depends(_require_enabled)])
def status(claim_id: str, s: Session = Depends(db)) -> dict:
    c = s.get(Claim, claim_id)
    if c is None:
        raise HTTPException(404, "unknown claim")
    out = {"status": c.status, "result": c.result if c.status == "ready" else None}
    if c.status == "failed":
        out["error"] = (c.error or "")[:300]
    return out
