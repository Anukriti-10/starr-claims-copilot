"""How well are Hindi pages read? (bonus)   python -m evals.hindi

12 made-up claims (4 patients, each printed and in two handwriting-style fonts), 36 pages. The reader was
tuned on other pages; these were made afterwards. They are fonts with scanner noise, not real handwriting,
so treat the result as "the idea works", not as a promise for a real ward. Needs Tesseract's Hindi data.
"""
from __future__ import annotations

import json
import logging
import os
import sys
import warnings
from concurrent.futures import ProcessPoolExecutor
from datetime import date
from decimal import Decimal
from pathlib import Path

os.environ.update(CORE_MODE="mock", LLM_PROVIDER="none", MOCK_CORE_LATENCY="0-0")
FIXTURES = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "hindi"
MEMBERS = Path(__file__).resolve().parent.parent / "app" / "core" / "mock_members.json"


def read_claim(folder: Path, policy: str) -> dict:
    """The same steps as the pipeline, without the database."""
    warnings.filterwarnings("ignore")
    from app.adjudication.engine import adjudicate
    from app.adjudication.facts import build_facts
    from app.core.service import member_for
    from app.fraud.signals import detect, flag_names
    from app.ingestion.extract import extract_file
    from app.ingestion.hindi_check import doubts, use_official_name
    from app.ingestion.reconcile import reconcile
    logging.getLogger("httpx").setLevel(logging.WARNING)
    pages = [extract_file(f.read_bytes(), i, f.name)[0] for i, f in enumerate(sorted(folder.glob("*.jpg")))]
    view = reconcile([(p.extraction, p.dhash) for p in pages])
    member, _, error = member_for(policy, {})
    use_official_name(view, member)
    facts = build_facts(view, member, discharge_text="\n".join(p.extraction.text for p in pages if p.extraction.doc_type == "discharge"))
    adj = adjudicate(facts)
    assert not error, error
    unclear = doubts([p.extraction for p in pages], view, member)
    flags = flag_names(detect(view, today=date(2026, 12, 27), prior_bills=[], member=member or None))
    return {"claim": folder.name, "types": [p.extraction.doc_type for p in pages], "languages": [p.extraction.language for p in pages],
            "name": view.value("patient_name"), "admission_date": view.value("admission_date"), "discharge_date": view.value("discharge_date"),
            "diagnosis": view.value("diagnosis"), "items": [[li.description, li.amount] for li in view.line_items], "flags": flags,
            "doubts": unclear, "decision": "query" if unclear or flags else adj.base_decision, "payable": adj.payable}


def expected(case: dict) -> tuple[str, int]:
    """The right answer, from the true values typed in and not read from the picture."""
    from app.adjudication.engine import ClaimFacts, Line, adjudicate
    from app.adjudication.facts import age_on
    from app.policy import catalog
    m = {x["policy_number"]: x for x in _members()}[case["policy"]]
    adm = date.fromisoformat(case["adm"])
    a = adjudicate(ClaimFacts(plan=catalog.plan_key(m["plan"]), sum_insured=Decimal(str(m["sum_insured"])), age_at_admission=age_on(date.fromisoformat(m["dob"]), adm),
                              first_policy_start=date.fromisoformat(m["first_policy_start"]), admission_date=adm, discharge_date=date.fromisoformat(case["dis"]),
                              diagnosis=case["dx"], procedure=None, room_type="normal", room_rate=Decimal(case["rate"]), room_days=case["days"],
                              lines=[Line(t[1], Decimal(t[2])) for t in case["items"]]))
    return a.base_decision, a.payable


def _members() -> list[dict]:
    raw = json.loads(MEMBERS.read_text(encoding="utf-8"))
    return [{"policy_number": k, **v} for k, v in raw.items()] if isinstance(raw, dict) else raw


def main() -> int:
    from app.ingestion import hindi
    if not hindi.available():
        print("Tesseract's Hindi data is not installed (Ubuntu: apt install tesseract-ocr-hin). Skipped.")
        return 0
    cases = {c["id"]: c for c in json.loads((FIXTURES / "truth.json").read_text(encoding="utf-8"))}
    os.environ.setdefault("OMP_THREAD_LIMIT", "1")
    with ProcessPoolExecutor(min(6, os.cpu_count() or 2)) as ex:
        folders = sorted(p for p in FIXTURES.iterdir() if p.is_dir())
        results = list(ex.map(read_claim, folders, [cases[f.name.split("_")[0]]["policy"] for f in folders]))    # as typed on the upload form
    styles: dict[str, dict[str, int]] = {}
    for r in results:
        cid, style = r["claim"].split("_", 1)
        c, (decision, payable) = cases[cid], expected(cases[cid])
        t = styles.setdefault(style, dict.fromkeys(("claims", "fields", "of", "bills", "settled", "asked", "wrong"), 0))
        got = [r["types"] == ["bill", "discharge", "prescription"], r["name"] == c["name"], r["admission_date"] == c["adm"],
               r["discharge_date"] == c["dis"], r["diagnosis"] == c["dx"]]
        t["claims"] += 1
        t["fields"] += sum(got)
        t["of"] += len(got)
        t["bills"] += [a for _, a in r["items"]] == [float(x[2]) for x in c["items"]]
        t["asked"] += r["decision"] == "query"
        right = (r["decision"], r["payable"]) == (decision, payable)
        t["settled"] += right
        t["wrong"] += r["decision"] != "query" and not right
        if "-v" in sys.argv:
            print(r["claim"], r["decision"], r["payable"], "expected", decision, payable, r["doubts"] or "", r["flags"] or "", got)
    print("| Style | Fields right (type, name, dates, diagnosis) | Bills with every amount right | Settled alone, right to the rupee | Sent to an officer | Wrong answers |\n|---|---|---|---|---|---|")
    for name, t in sorted(styles.items(), key=lambda kv: kv[0] != "printed"):
        print(f"| {name.replace('_', ', ')} | {t['fields']}/{t['of']} | {t['bills']}/{t['claims']} | {t['settled']}/{t['claims']} | {t['asked']}/{t['claims']} | {t['wrong']} |")
    return 1 if any(t["wrong"] for t in styles.values()) else 0


if __name__ == "__main__":
    raise SystemExit(main())
