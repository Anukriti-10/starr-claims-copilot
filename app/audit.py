"""Hash-chained audit trail. Each event stores the hash of the one before it,
so editing or deleting any past row breaks the chain and verify() reports where."""
from __future__ import annotations

import hashlib
import json
import threading

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import AuditEvent, now

_lock = threading.Lock()
GENESIS = "0" * 64


def _digest(prev: str, ts: str, actor: str, action: str, claim_id: str | None, payload: dict | None) -> str:
    body = json.dumps([prev, ts, actor, action, claim_id, payload], sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha256(body.encode()).hexdigest()


def record(s: Session, actor: str, action: str, claim_id: str | None, payload: dict | None = None) -> AuditEvent:
    with _lock:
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
