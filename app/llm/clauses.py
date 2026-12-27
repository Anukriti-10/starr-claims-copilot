"""LLM interpretation of policy clauses, with verified citations (requirement M3).

Some rules turn on words, not numbers:
  - Is this bill line one of the 5.1 non-payable items, or which category is it?
  - Is this diagnosis one of the 3.2 specific conditions ('renal calculi' = kidney stones)?
  - Is this admission an accident (the 3.1 exception) or excluded (5.2)?
The deterministic tables answer the common cases. For the rest, the LLM reads the
clause wording and answers from a closed list, quoting the words it relied on.
An answer is accepted only if that quote appears word for word in the cited clause
of the policy wording, so a citation can never be invented. The interpretation can
only fill gaps the tables left; it never overrides them. The engine still does all
the arithmetic. If a reading changes the amount, the pipeline sends the claim to an
officer and shows what our own tables give ("changed_by_model" in pipeline.py).
"""
from __future__ import annotations

import json
import re

from app.adjudication.categorize import CATEGORIES
from app.policy import catalog

from . import client

CONDITIONS = ["cataract", "inguinal hernia", "knee replacement", "hysterectomy", "kidney stones", "none"]
LINE_CATEGORIES = sorted(CATEGORIES) + ["other_medical"]
SYSTEM = ("You interpret Indian health-insurance policy wording for a claims officer. Answer only from the clauses "
          "given. For every answer, quote the exact words of the clause you relied on. Never calculate amounts. "
          "Return only JSON.")
_cache: dict[tuple, tuple[dict, dict | None]] = {}


def _norm(text: str | None) -> str:
    return " ".join(re.sub(r"[^a-z0-9%,.\- ]", " ", (text or "").lower()).split())


def verify(plan_key: str, clause: str, quote: str | None) -> bool:
    """True only if the quote is word for word inside that clause of this plan."""
    text = catalog.clause_text(plan_key, str(clause))
    q = _norm(quote)
    return bool(text) and len(q) >= 8 and q in _norm(text)


def _sort_key(c: str) -> list[int]:
    return [int(x) for x in c.split(".") if x.isdigit()]


def interpret(plan_key: str, diagnosis: str | None, procedure: str | None,
              unknown_lines: list[str]) -> tuple[dict, dict | None]:
    key = (plan_key, diagnosis, procedure, tuple(unknown_lines))
    if key in _cache:
        return _cache[key][0], None
    plan = catalog.plan(plan_key)
    clauses = "\n".join(f"[{k}] {v}" for k, v in sorted(plan["clauses"].items(), key=lambda kv: _sort_key(kv[0])))
    prompt = f"""Policy: {plan['name']}
Clauses:
{clauses}

Claim:
- Diagnosis: {diagnosis or 'not stated'}
- Procedure: {procedure or 'not stated'}
- Bill lines our rules did not recognise: {json.dumps(unknown_lines)}

Return JSON:
{{"condition": {{"value": one of {json.dumps(CONDITIONS)}, "clause": "3.2", "quote": "<exact words from the clause>"}},
 "accident": {{"value": true or false, "clause": "3.1", "quote": "<exact words>"}},
 "excluded": {{"value": true or false, "clause": "5.2", "quote": "<exact words>"}},
 "lines": [{{"description": "<the line as given>", "category": one of {json.dumps(LINE_CATEGORIES)}, "clause": "<clause id>", "quote": "<exact words>"}}]}}
Use an np_ category only for items named in 5.1. Use other_medical for a medical charge the clauses do not name."""
    data, usage = client.chat_json(SYSTEM, prompt, max_tokens=900)
    out: dict = {"condition": None, "accident": None, "excluded": None, "lines": {}, "rejected": []}
    if not data:
        return out, usage
    for name in ("condition", "accident", "excluded"):
        item = data.get(name) or {}
        value = item.get("value")
        valid = value in CONDITIONS if name == "condition" else isinstance(value, bool)
        if valid and verify(plan_key, item.get("clause", ""), item.get("quote")):
            out[name] = {"value": value, "clause": str(item["clause"]), "quote": item["quote"]}
        elif item:
            out["rejected"].append({"what": name, "answer": item, "why": "citation not found word for word in the clause"})
    for line in data.get("lines") or []:
        desc, cat = line.get("description", ""), line.get("category")
        if desc in unknown_lines and cat in LINE_CATEGORIES and verify(plan_key, line.get("clause", ""), line.get("quote")):
            out["lines"][desc] = {"category": cat, "clause": str(line["clause"]), "quote": line["quote"]}
        elif line:
            out["rejected"].append({"what": f"line:{desc}", "answer": line, "why": "unknown line, bad category or unverified citation"})
    _cache[key] = (out, usage)
    return out, usage


# --------------------------------------------------------------------------- explaining a finished decision
def _numbers(text: str) -> set[str]:
    return {n.replace(",", "").removesuffix(".00") for n in re.findall(r"\d[\d,]*(?:\.\d+)?", text)}


def explain(plan_key: str, steps: list[dict]) -> tuple[list[dict], dict | None]:
    """The applied clauses in plain words, for the officer and the member. Runs after the engine has finished.

    The model can explain the wording, but it never decides the money, and this code holds it to that:
    an explanation is shown only if its quote is word for word in the clause, and every number in it is
    already in the clause or in the engine's own result. Anything else is dropped and the clause itself is shown."""
    asked: dict[str, str] = {}
    for step in steps:
        for clause in (step["clause"] or "").split(", "):
            if step["applied"] and catalog.clause_text(plan_key, clause):
                asked[clause] = f"{asked.get(clause, '')} {step['explanation']} {step['before']} {step['after']}".strip()
    out = [{"clause": c, "text": catalog.clause_text(plan_key, c), "plain": None, "quote": None} for c in asked]
    if not out or not client.enabled():
        return out, None
    prompt = "Explain each clause and what it did on this claim, in one or two short sentences of simple English.\n" + "\n".join(
        f"[{c}] Clause: {catalog.clause_text(plan_key, c)}\n    On this claim: {result}" for c, result in asked.items())
    data, usage = client.chat_json(SYSTEM + " Use only numbers that are given to you.", prompt + """
Return JSON: {"points": [{"clause": "<id>", "plain": "<explanation>", "quote": "<exact words from the clause>"}]}""", max_tokens=900)
    for point in (data or {}).get("points") or []:
        clause, plain = str(point.get("clause", "")), str(point.get("plain") or "")
        row = next((r for r in out if r["clause"] == clause), None)
        if row and plain and verify(plan_key, clause, point.get("quote")) and _numbers(plain) <= _numbers(f"{row['text']} {asked[clause]} {clause}"):
            row["plain"], row["quote"] = plain, point["quote"]
    return out, usage
