"""A citation must quote the policy wording exactly; this test reads the PDFs to prove it."""
import re
from pathlib import Path

import pypdf

from app.policy import catalog

POLICIES = Path(__file__).resolve().parent.parent / "policies"


def _text(pdf: Path) -> str:
    t = " ".join(p.extract_text() for p in pypdf.PdfReader(pdf).pages)
    return re.sub(r"\s+", " ", t)


def test_every_clause_is_verbatim_in_its_wording():
    for key, plan in catalog.load()["plans"].items():
        wording = _text(POLICIES / plan["wording_file"])
        for clause, text in plan["clauses"].items():
            assert re.sub(r"\s+", " ", text) in wording, f"{key} {clause} not found in {plan['wording_file']}"


def test_amendment_clauses_are_verbatim_and_cite_their_own_document():
    for version in catalog.rule_versions():
        if "clauses" not in version:
            continue
        wording = re.sub(r"\s+", " ", (POLICIES / version["wording_file"]).read_text(encoding="utf-8"))
        for clause, text in version["clauses"].items():
            for part in text.split(" [...] "):
                assert part in wording, f"{clause} not found in {version['wording_file']}"
            assert catalog.citation("smart", clause)["document"] == version["wording_file"]


def test_rules_version_boundary():
    from datetime import date
    assert catalog.rules_for(date(2026, 12, 31))["id"] == "2026"
    assert catalog.rules_for(date(2027, 1, 1))["id"] == "2027"
