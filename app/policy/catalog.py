"""Load the structured policy rules and answer 'what does clause X say?'."""
from __future__ import annotations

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


def clause_text(key: str, clause: str) -> str:
    return plan(key)["clauses"].get(clause, "")


def citation(key: str, clause: str) -> dict[str, str]:
    p = plan(key)
    return {"clause": clause, "text": p["clauses"].get(clause, ""), "policy": p["name"], "document": p["wording_file"]}
