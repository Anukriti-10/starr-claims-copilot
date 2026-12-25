"""Which hospitals are in Starr's network (change request CR-2).

The claim says so when it can: the test hook sends "network", and an officer can set it.
When neither is given we look the bill's hospital up here. The list is filled only from
statuses somebody actually stated; an unknown hospital stays unknown and the claim goes to
an officer. Guessing "in network" would quietly skip the 15% co-pay.
"""
from __future__ import annotations

import re
from difflib import SequenceMatcher

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Hospital, now

SAME_NAME = 0.92          # tolerates one or two OCR slips, not a different hospital


def _key(name: str | None) -> str:
    return " ".join(re.sub(r"[^a-z ]+", " ", (name or "").lower()).split())[:200]


def find(s: Session, name: str | None) -> Hospital | None:
    key = _key(name)
    if len(key) < 5:
        return None
    exact = s.get(Hospital, key)
    if exact:
        return exact
    best = max(s.execute(select(Hospital)).scalars(), default=None, key=lambda h: SequenceMatcher(None, key, h.name_key).ratio())
    return best if best and SequenceMatcher(None, key, best.name_key).ratio() >= SAME_NAME else None


def remember(s: Session, name: str | None, network: bool, source: str) -> None:
    """source is 'claim' or the officer's username. What an officer said is never replaced by a claim."""
    key = _key(name)
    if len(key) < 5:
        return
    h = find(s, name)
    if h is None:
        s.add(Hospital(name_key=key, name=name.strip()[:255], network=network, source=source))
    elif source != "claim" or h.source == "claim":
        h.network, h.source, h.updated_at = network, source, now()
