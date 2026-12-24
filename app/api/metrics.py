"""Turnaround and quality metrics for the pilot (M5), plus audit-chain verification (G2)."""
from __future__ import annotations

from statistics import median

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import audit
from app.auth import current_user, db
from app.models import AuditEvent, Claim, LlmUsage, User

router = APIRouter(prefix="/api")


def _minutes(a, b):
    return (b - a).total_seconds() / 60 if a and b else None


@router.get("/metrics")
def metrics(user: User = Depends(current_user), s: Session = Depends(db)) -> dict:
    claims = s.execute(select(Claim)).scalars().all()
    ready = [c for c in claims if c.status == "ready"]
    reviewed = [c for c in ready if c.review_status != "pending"]
    proc = [m for m in (_minutes(c.created_at, c.ready_at) for c in ready) if m is not None]
    e2e = [m for m in (_minutes(c.created_at, c.reviewed_at) for c in reviewed) if m is not None]
    by_decision = {}
    for c in ready:
        by_decision[c.decision] = by_decision.get(c.decision, 0) + 1
    flags = {}
    for c in ready:
        for f in c.fraud_flags or []:
            flags[f] = flags.get(f, 0) + 1
    overridden = [c for c in reviewed if c.review_status == "overridden"]
    cost = s.execute(select(func.coalesce(func.sum(LlmUsage.cost_inr), 0.0))).scalar()
    return {
        "claims_total": len(claims), "ready": len(ready), "in_progress": sum(c.status in ("queued", "processing") for c in claims),
        "failed": sum(c.status == "failed" for c in claims), "awaiting_review": sum(c.review_status == "pending" for c in ready),
        "decisions": by_decision, "fraud_flags": flags,
        "processing_minutes_median": round(median(proc), 2) if proc else None,
        "decision_turnaround_minutes_median": round(median(e2e), 1) if e2e else None,
        "override_rate": round(len(overridden) / len(reviewed), 3) if reviewed else None,
        "auto_clean_rate": round(sum(c.decision in ("approve", "partial") for c in ready) / len(ready), 3) if ready else None,
        "llm_cost_inr_total": round(cost, 2), "llm_cost_inr_per_claim": round(cost / len(ready), 3) if ready else 0.0,
        "baseline_turnaround_days": 4,
    }


@router.get("/audit")
def audit_log(claim_id: str | None = None, limit: int = 200, user: User = Depends(current_user), s: Session = Depends(db)) -> dict:
    stmt = select(AuditEvent).order_by(AuditEvent.id.desc()).limit(min(limit, 1000))
    if claim_id:
        stmt = stmt.where(AuditEvent.claim_id == claim_id)
    return {"events": [{"id": e.id, "ts": e.ts.isoformat(), "actor": e.actor, "action": e.action, "claim_id": e.claim_id,
                        "payload": e.payload, "hash": e.hash} for e in s.execute(stmt).scalars()]}


@router.get("/audit/verify")
def audit_verify(user: User = Depends(current_user), s: Session = Depends(db)) -> dict:
    return audit.verify(s)
