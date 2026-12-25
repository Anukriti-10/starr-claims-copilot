"""Reproducible evals (G1): run the real pipeline on the 20-claim gold set, then our change-request cases.

    python -m evals.run_evals                 # downloads the pack if needed, mock core
    python -m evals.run_evals CLM001 CLM003   # only some claims (no report is written)
    CORE_MODE=soap python -m evals.run_evals  # against the real core system

Writes evals/results/latest.json and evals/REPORT.md. Metrics:
  field-level precision / recall / F1, payable amount error, decision accuracy, clause citations,
  fraud-flag hits, ₹ model cost per claim, latency per step (p50 / p95).
Claims run one after another, like the hidden test, so duplicate detection sees earlier claims.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path
from statistics import median

ROOT = Path(__file__).resolve().parent.parent
os.environ.setdefault("DATABASE_URL", f"sqlite:///{tempfile.mkdtemp()}/evals.db")
os.environ.setdefault("START_WORKERS", "false")
os.environ.setdefault("MOCK_CORE_LATENCY", "0-0.01")
os.environ.setdefault("CORE_MODE", "mock")
os.environ.setdefault("LLM_PROVIDER", "none")
os.environ["CORE_AUTO_PUSH"] = "false"          # evals never send a decision to the core
os.environ["FUTURE_DATE_GRACE_DAYS"] = "3650"   # our 2027 cases must score the same on any day they are run
sys.path.insert(0, str(ROOT))

from app.db import init_db, session_scope  # noqa: E402
from app.models import Claim, ClaimFile  # noqa: E402
from app.pipeline import process_claim  # noqa: E402
from evals import change_request  # noqa: E402
from scripts.seed_demo import ensure_dataset  # noqa: E402

FIELDS = ["patient_name", "admission_date", "discharge_date", "diagnosis", "total_billed"]


def pct(xs, p):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(p / 100 * (len(xs) - 1))))] if xs else None


def main() -> None:
    data = ensure_dataset(Path(os.getenv("DATASET_DIR", ROOT / "data" / "dataset")))
    gold = json.loads((ROOT / "evals" / "gold_set_20.json").read_text())
    index = {c["claim_id"]: c for c in json.loads((data / "claims_index.json").read_text())}
    only = set(sys.argv[1:])
    init_db()
    rows = []
    for g in gold:
        cid = g["claim_id"]
        if only and cid not in only:
            continue
        with session_scope() as s:
            s.add(Claim(id=cid, policy_number=index[cid]["policy_number"], network=True, source="eval"))
            s.flush()
            for i, name in enumerate(index[cid]["files"]):
                blob = (data / "claims" / cid / name).read_bytes()
                s.add(ClaimFile(claim_id=cid, position=i, filename=name, content=blob, size=len(blob)))
        t = time.perf_counter()
        process_claim(cid)
        with session_scope() as s:
            c = s.get(Claim, cid)
            rows.append({"claim_id": cid, "gold": g, "result": c.result, "timings": c.detail["timings"],
                         "cost_inr": c.cost_inr, "clauses": c.detail["adjudication"]["clauses_applied"], "wall_s": round(time.perf_counter() - t, 2)})
        r = rows[-1]["result"]
        print(f"{cid}: {r['decision']:8} {r['payable_amount']:>8}  gold {g['decision']:8} {g['payable_amount']:>8}  {r['fraud_flags']}")

    # ---- scoring
    per_field = {}
    for f in FIELDS:
        tp = sum(1 for r in rows if r["result"]["fields"].get(f) is not None and str(r["result"]["fields"][f]) == str(r["gold"][f]))
        predicted = sum(1 for r in rows if r["result"]["fields"].get(f) is not None)
        p = tp / predicted if predicted else 0.0
        rc = tp / len(rows) if rows else 0.0
        per_field[f] = {"precision": round(p, 3), "recall": round(rc, 3), "f1": round(2 * p * rc / (p + rc), 3) if p + rc else 0.0}
    micro_tp = sum(1 for r in rows for f in FIELDS if str(r["result"]["fields"].get(f)) == str(r["gold"][f]))
    errors = [abs(r["result"]["payable_amount"] - r["gold"]["payable_amount"]) for r in rows]
    decisions = [(r["gold"]["decision"], r["result"]["decision"]) for r in rows]
    confusion = {}
    for g, p in decisions:
        confusion.setdefault(g, {}).setdefault(p, 0)
        confusion[g][p] += 1
    # the gold file names the money clauses only; 7.4 (fraud) is in its reason text, so it is not compared here
    cited = sum(sorted(r["clauses"]) == sorted(r["gold"]["policy_clauses"]) for r in rows)
    steps = {}
    for r in rows:
        for k, v in r["timings"].items():
            steps.setdefault(k, []).append(v)
    report = {
        "claims": len(rows),
        "fields": per_field, "field_micro_f1": round(micro_tp / (len(rows) * len(FIELDS)), 3) if rows else 0,
        "payable": {"exact": sum(e == 0 for e in errors), "within_1_rupee": sum(e <= 1 for e in errors),
                    "mean_abs_error_inr": round(sum(errors) / len(errors), 2) if errors else 0, "max_abs_error_inr": max(errors, default=0)},
        "decision_accuracy": round(sum(g == p for g, p in decisions) / len(decisions), 3) if decisions else 0,
        "decision_confusion": confusion, "citations_exact": cited,
        "cost_inr_per_claim": round(sum(r["cost_inr"] for r in rows) / len(rows), 4) if rows else 0,
        "latency_s": {k: {"p50": round(median(v), 2), "p95": round(pct(v, 95), 2)} for k, v in steps.items()},
        "settings": {"core_mode": os.getenv("CORE_MODE", "mock"), "llm_provider": os.getenv("LLM_PROVIDER", "none")},
        "rows": [{"claim_id": r["claim_id"], "decision": r["result"]["decision"], "gold_decision": r["gold"]["decision"],
                  "payable": r["result"]["payable_amount"], "gold_payable": r["gold"]["payable_amount"],
                  "fraud_flags": r["result"]["fraud_flags"], "fields": r["result"]["fields"], "wall_s": r["wall_s"]} for r in rows],
    }
    if only:
        print(json.dumps({k: report[k] for k in ("decision_accuracy", "payable", "citations_exact", "field_micro_f1")}, indent=1))
        return
    print("change-request cases (each document case runs twice: old rules, new rules)")
    cr = report["change_request"] = change_request.run()
    out = ROOT / "evals" / "results"
    out.mkdir(parents=True, exist_ok=True)
    (out / "latest.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    md = [f"# Evals: gold set ({report['claims']} claims)", "",
          f"Core: `{report['settings']['core_mode']}`, LLM: `{report['settings']['llm_provider']}`. Reproduce with `python -m evals.run_evals`.", "",
          f"- Decision accuracy: **{report['decision_accuracy'] * 100:.0f}%**",
          f"- Payable exact: **{report['payable']['exact']}/{report['claims']}**, mean absolute error ₹{report['payable']['mean_abs_error_inr']}",
          f"- Clause citations exact: **{report['citations_exact']}/{report['claims']}**",
          f"- Field micro-F1: **{report['field_micro_f1']}**",
          f"- Model cost per claim: ₹{report['cost_inr_per_claim']}", "",
          "| Field | Precision | Recall | F1 |", "|---|---|---|---|"]
    md += [f"| {f} | {v['precision']} | {v['recall']} | {v['f1']} |" for f, v in per_field.items()]
    md += ["", "| Step | p50 (s) | p95 (s) |", "|---|---|---|"] + [f"| {k} | {v['p50']} | {v['p95']} |" for k, v in report["latency_s"].items()]
    md += ["", "| Claim | Decision (gold) | Payable (gold) | Flags |", "|---|---|---|---|"]
    md += [f"| {r['claim_id']} | {r['decision']} ({r['gold_decision']}) | {r['payable']} ({r['gold_payable']}) | {', '.join(r['fraud_flags'])} |" for r in report["rows"]]
    kind = {"inpatient": "inpatient", "daycare": "day-care"}
    show = lambda x: f"{x['decision']} ₹{x['payable']:,}"
    md += ["", "## Change request M7: day-care claims and the non-network co-pay", "",
           "Cases in `evals/cr_cases.json`. CR cases test the rules; CRD cases are PDFs read by the whole pipeline.",
           "\"Before\" is the same facts under the 2026 rules. \"After\" chooses the rules by admission date.", "",
           "| | Before | After |", "|---|---|---|",
           f"| Correct decision, amount and claim type | {cr['correct_before']}/{cr['cases']} | **{cr['correct_after']}/{cr['cases']}** |",
           f"| Total payable error | ₹{cr['payable_error_before_inr']:,} | **₹{cr['payable_error_after_inr']:,}** |",
           f"| Gold set, payable exact | {report['payable']['exact']}/{report['claims']} | {report['payable']['exact']}/{report['claims']} (all admitted in 2026, same rules) |", "",
           "| Case | What it checks | Before | After | Expected | Type |", "|---|---|---|---|---|---|"]
    md += [f"| {r['id']} | {r['why']} | {show(r['before'])} | {show(r['after'])} | {show(r['expected'])} | {kind[r['after']['claim_type']]} |" for r in cr["rows"]]
    (ROOT / "evals" / "REPORT.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print(json.dumps({k: report[k] for k in ("decision_accuracy", "payable", "citations_exact", "field_micro_f1", "cost_inr_per_claim")}
                     | {"change_request": {k: cr[k] for k in ("cases", "correct_before", "correct_after")}}, indent=1))


if __name__ == "__main__":
    main()
