"""Load the public claims pack so the workbench has claims to show and the duplicate
check knows the bills already submitted. Run: python -m scripts.seed_demo [--dir PATH]

Seed jobs run at the lowest priority, so test-hook claims are never stuck behind them."""
from __future__ import annotations

import argparse
import io
import json
import logging
import os
import zipfile
from pathlib import Path

import httpx

from app.db import init_db, session_scope
from app.jobs import enqueue
from app.models import Claim, ClaimFile

RELEASE_ZIP = os.getenv(
    "DATASET_URL",
    "https://d2ufls9ug2ki79.cloudfront.net/uploaded/1797832538736-starr_claims_v1.zip",
)
log = logging.getLogger("seed")


def ensure_dataset(target: Path) -> Path:
    if (target / "claims_index.json").exists():
        return target
    target.mkdir(parents=True, exist_ok=True)
    resp = httpx.get(RELEASE_ZIP, follow_redirects=True, timeout=120)
    resp.raise_for_status()
    zipfile.ZipFile(io.BytesIO(resp.content)).extractall(target)
    return target


def seed(directory: Path, limit: int | None = None) -> int:
    init_db()
    index = json.loads((directory / "claims_index.json").read_text())[: limit or None]
    added = 0
    with session_scope() as s:
        for row in index:
            if s.get(Claim, row["claim_id"]):
                continue
            # the pack does not say if a hospital is in the network, so neither do we (it only matters from 2027)
            s.add(Claim(id=row["claim_id"], policy_number=row["policy_number"], network=None, source="seed"))
            s.flush()
            for i, name in enumerate(row["files"]):
                data = (directory / "claims" / row["claim_id"] / name).read_bytes()
                s.add(ClaimFile(claim_id=row["claim_id"], position=i, filename=name, content=data, size=len(data)))
            enqueue(s, row["claim_id"], "process", priority=9)
            added += 1
    return added


def seed_in_background() -> None:
    try:
        d = ensure_dataset(Path(os.getenv("DATASET_DIR", "./data/dataset")))
        log.info("seeded %s demo claims", seed(d, int(os.getenv("SEED_LIMIT", "0")) or None))
    except Exception:
        log.exception("demo seed failed")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default=os.getenv("DATASET_DIR", "./data/dataset"))
    ap.add_argument("--limit", type=int, default=None)
    a = ap.parse_args()
    print("added", seed(ensure_dataset(Path(a.dir)), a.limit))
