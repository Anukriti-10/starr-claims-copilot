"""Load the structured policy rules and answer 'what does clause X say?'."""
from __future__ import annotations

from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

POLICY_FILE = Path(__file__).with_name("policies.yaml")
PLAN_ALIASES = {
    "starr smart health": "smart", "smart": "smart", "smart health": "smart",
    "starr family floater": "family", "family": "family", "family floater": "family",
    "starr senior care": "senior", "senior": "senior", "senior care": "senior",
}


@lru_cache(maxsize=1)
def load() -> dict[str, Any]:
    with POLICY_FILE.open() as fh:
        return yaml.safe_load(fh)


def plan_key(name: str | None) -> str | None:
    if not name:
        return None
    return PLAN_ALIASES.get(" ".join(name.lower().split()))


def plan(key: str) -> dict[str, Any]:
    return load()["plans"][key]


def settings() -> dict[str, Any]:
    return load()["settings"]


def rule_versions() -> list[dict[str, Any]]:
    """Oldest first. The first version has no start date: it covers everything before the second."""
    return load()["rule_versions"]


def rules_for(on: date | None) -> dict[str, Any]:
    """The rules in force on an admission date. Without a date: the oldest version (the engine also asks an officer)."""
    chosen = rule_versions()[0]
    for v in rule_versions():
        if on and v["effective_from"] and on >= v["effective_from"]:
            chosen = v
    return chosen


def rules_by_id(version_id: str) -> dict[str, Any]:
    return next(v for v in rule_versions() if v["id"] == version_id)


def _amendment(clause: str) -> dict[str, Any] | None:
    return next((v for v in rule_versions() if clause in v.get("clauses", {})), None)


def clause_text(key: str, clause: str) -> str:
    v = _amendment(clause)
    return v["clauses"][clause] if v else plan(key)["clauses"].get(clause, "")


def citation(key: str, clause: str) -> dict[str, str]:
    p, v = plan(key), _amendment(clause)
    return {"clause": clause, "text": clause_text(key, clause),
            "policy": v["document_name"] if v else p["name"], "document": v["wording_file"] if v else p["wording_file"]}


def clause_order(clause: str) -> tuple:
    """Sort 4.1 < 4.2 < 6.1 < CR-1 < CR-2. Amendment ids are not numbers."""
    parts = clause.split(".")
    return (0, [int(x) for x in parts], "") if all(x.isdigit() for x in parts) else (1, [], clause)
