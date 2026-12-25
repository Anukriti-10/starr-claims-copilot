"""Evals for change request M7: our own cases, scored under the old rules and the new ones.

"rules" cases give facts straight to the engine. "documents" cases are PDFs that go through the
whole pipeline (OCR, classification, core lookup, rules), so day-care detection is tested on paper.
"Before" forces the 2026 rules version on the same facts: what the system paid without this change.
"""
from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from pathlib import Path

from app.adjudication import claim_type as ctype
from app.adjudication import engine

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "tests" / "fixtures" / "cr"


def cases() -> dict:
    return json.loads((ROOT / "evals" / "cr_cases.json").read_text(encoding="utf-8"))


def facts(c: dict) -> engine.ClaimFacts:
    adm, dis = date.fromisoformat(c["admission"]), date.fromisoformat(c["discharge"])
    kind, why = ctype.detect(adm, dis, c["discharge_summary"])
    room = c["room"] or [None, None, None]
    return engine.ClaimFacts(
        plan=c["plan"], sum_insured=Decimal(c["sum_insured"]), age_at_admission=c["age"],
        first_policy_start=date.fromisoformat(c["first_policy_start"]), admission_date=adm, discharge_date=dis,
        diagnosis=c["diagnosis"], procedure=None, room_type=room[0], room_rate=Decimal(room[1]) if room[1] else None,
        room_days=room[2], lines=[engine.Line(d, Decimal(a)) for d, a in c["items"]], network=c["network"],
        claim_type=kind, claim_type_reason=why)


def decide(c: dict, rules_version: str | None = None) -> dict:
    from app.pipeline import HARD_BLOCKERS
    a = engine.adjudicate(facts(c), rules_version=rules_version)
    return {"decision": "query" if any(b in HARD_BLOCKERS for b in a.blockers) else a.base_decision,
            "payable": a.payable, "claim_type": a.claim_type}


def run_documents(rules_version: str | None = None) -> dict[str, dict]:
    """Process the PDF claims from start to finish; returns {claim_id: result}."""
    from sqlalchemy import delete

    from app import pipeline
    from app.db import session_scope
    from app.models import BillFingerprint, Claim, ClaimFile
    real, out = pipeline.adjudicate, {}
    pipeline.adjudicate = lambda f: engine.adjudicate(f, rules_version=rules_version)
    try:
        for c in cases()["documents"]:
            cid = f"{c['claim_id']}-{rules_version or 'new'}"
            with session_scope() as s:
                s.add(Claim(id=cid, policy_number=c["policy_number"], network=c["network"], source="eval"))
                s.flush()
                for i, p in enumerate(sorted((FIXTURES / c["claim_id"]).glob("*.pdf"))):
                    s.add(ClaimFile(claim_id=cid, position=i, filename=p.name, content=p.read_bytes(), size=p.stat().st_size))
            pipeline.process_claim(cid)
            with session_scope() as s:
                r = s.get(Claim, cid).result
                s.execute(delete(BillFingerprint).where(BillFingerprint.claim_id == cid))   # the second run is not a duplicate
            out[c["claim_id"]] = {"decision": r["decision"], "payable": r["payable_amount"], "claim_type": r["claim_type"],
                                  "fraud_flags": r["fraud_flags"], "fields": r["fields"]}
    finally:
        pipeline.adjudicate = real
    return out


def run() -> dict:
    rows = [{"id": c["id"], "why": c["why"], "kind": "rules", "expected": c["after"], "before": decide(c, "2026"), "after": decide(c)}
            for c in cases()["rules"]]
    before, after = run_documents("2026"), run_documents()
    rows += [{"id": c["claim_id"], "why": c["why"], "kind": "documents", "expected": c["after"],
              "before": before[c["claim_id"]], "after": after[c["claim_id"]]} for c in cases()["documents"]]

    def right(got: dict, want: dict) -> bool:
        return all(got[k] == want[k] for k in ("decision", "payable", "claim_type"))
    return {"cases": len(rows), "correct_before": sum(right(r["before"], r["expected"]) for r in rows),
            "correct_after": sum(right(r["after"], r["expected"]) for r in rows),
            "payable_error_before_inr": sum(abs(r["before"]["payable"] - r["expected"]["payable"]) for r in rows),
            "payable_error_after_inr": sum(abs(r["after"]["payable"] - r["expected"]["payable"]) for r in rows), "rows": rows}
