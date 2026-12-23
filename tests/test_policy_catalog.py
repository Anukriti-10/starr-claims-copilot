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
