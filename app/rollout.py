"""Releasing new rules without breaking claims already in the queue (change request M7).

Three kinds of claim exist at the moment of a deploy:
  1. still queued         nothing to do: the worker picks the rules by admission date
  2. finished, 2026 rules nothing to do: same rules, same answer, never recalculated
  3. finished by the OLD code, but admitted on/after the new version's start date
                          those got the wrong rules, so they are queued again here
Claims an officer has already decided are never touched. Safe to run on every start.
"""
from __future__ import annotations

from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import audit
from app.jobs import enqueue
from app.models import Claim
from app.policy import catalog


def requeue_outdated(s: Session) -> list[str]:
    done = []
    stmt = select(Claim).where(Claim.status == "ready", Claim.review_status == "pending")
    for c in s.execute(stmt).scalars():
        if not c.detail or not c.result:
            continue
        try:
            admitted = date.fromisoformat((c.result.get("fields") or {}).get("admission_date") or "")
        except ValueError:
            continue
        used, due = c.detail.get("rules_version") or catalog.rule_versions()[0]["id"], catalog.rules_for(admitted)["id"]
        if used != due:
            c.status, c.stage, c.progress = "queued", "queued", 0
            enqueue(s, c.id, "process", priority=2)
            audit.record(s, "system", "requeued_for_new_rules", c.id, {"from": used, "to": due, "admission_date": admitted.isoformat()})
            done.append(c.id)
    s.commit()
    return done
