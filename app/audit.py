"""Hash-chained audit trail. Each event stores the hash of the one before it,
so editing or deleting any past row breaks the chain and verify() reports where."""
from __future__ import annotations

import hashlib
import json

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.models import AuditEvent, now

GENESIS = "0" * 64


def _digest(prev: str, ts: str, actor: str, action: str, claim_id: str | None, payload: dict | None) -> str:
    body = json.dumps([prev, ts, actor, action, claim_id, payload], sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha256(body.encode()).hexdigest()


def _take_turn(s: Session) -> None:
    """Hold the database write lock BEFORE reading the last hash. The lock lasts until the caller commits,
    so two workers can never both chain to the same event. A lock in Python would be released too early:
    the new row is not visible to other sessions until the commit."""
    if s.get_bind().dialect.name == "postgresql":
        s.execute(text("SELECT pg_advisory_xact_lock(727001)"))
    else:
        s.execute(text("UPDATE audit_events SET id = id WHERE 1 = 0"))


def record(s: Session, actor: str, action: str, claim_id: str | None, payload: dict | None = None) -> AuditEvent:
    _take_turn(s)
    last = s.execute(select(AuditEvent).order_by(AuditEvent.id.desc()).limit(1)).scalar_one_or_none()
    prev = last.hash if last else GENESIS
    ts = now()
    ev = AuditEvent(ts=ts, actor=actor, action=action, claim_id=claim_id, payload=payload, prev_hash=prev,
                    hash=_digest(prev, ts.isoformat(), actor, action, claim_id, payload))
    s.add(ev)
    s.flush()
    return ev


def verify(s: Session) -> dict:
    prev = GENESIS
    count = 0
    for ev in s.execute(select(AuditEvent).order_by(AuditEvent.id)).scalars():
        ts = ev.ts.isoformat() if ev.ts.tzinfo else ev.ts.replace(tzinfo=__import__("datetime").timezone.utc).isoformat()
        if ev.prev_hash != prev or ev.hash != _digest(prev, ts, ev.actor, ev.action, ev.claim_id, ev.payload):
            return {"ok": False, "broken_at": ev.id, "checked": count}
        prev, count = ev.hash, count + 1
    return {"ok": True, "checked": count}
