"""Missing papers, cut-off photos and damaged files: a question for an officer, never an approval or a rejection."""
import io
from pathlib import Path

import pypdfium2 as pdfium
import pytest

from app import pipeline
from app.db import session_scope
from app.models import Claim, ClaimFile

FOLDER = Path(__file__).parent / "fixtures/CLM001"
BILL, DISCHARGE, ID_CARD = "scan_01.pdf", "scan_03.pdf", "IMG_5569.jpg"
real_extract, seen = pipeline.extract_file, {}


@pytest.fixture(autouse=True)
def read_each_file_once(monkeypatch):
    def extract(data, pos, name):
        if (data, pos) not in seen:
            seen[data, pos] = real_extract(data, pos, name)
        return seen[data, pos]
    monkeypatch.setattr(pipeline, "extract_file", extract)
    monkeypatch.setattr(pipeline.settings, "future_date_grace_days", 3650)


def process(files: dict[str, bytes]):
    with session_scope() as s:
        s.query(ClaimFile).delete()
        s.query(Claim).delete()
        s.add(Claim(id="PART", policy_number="STH2400074", network=True))
        s.flush()
        for name, data in files.items():          # each file keeps its position, so it is read only once
            s.add(ClaimFile(claim_id="PART", position=sorted(p.name for p in FOLDER.iterdir()).index(name), filename=name, content=data, size=len(data)))
    pipeline.process_claim("PART")
    with session_scope() as s:
        c = s.get(Claim, "PART")
        return c.decision, c.payable_amount, c.fraud_flags, " ".join(c.detail["reasons"])


def claim(without: str = "", **changed) -> dict[str, bytes]:
    files = {p.name: p.read_bytes() for p in FOLDER.iterdir() if p.name in (BILL, DISCHARGE, ID_CARD)}
    files.update(changed.get("files", {}))
    files.pop(without, None)
    return files


def photo_of_bill(left=0.0, top=0.0, right=1.0, bottom=1.0) -> bytes:
    page = pdfium.PdfDocument((FOLDER / BILL).read_bytes())[0].render(scale=2.5).to_pil().convert("RGB")
    w, h = page.size
    out = io.BytesIO()
    page.crop((int(w * left), int(h * top), int(w * right), int(h * bottom))).save(out, "JPEG", quality=85)
    return out.getvalue()


def test_a_missing_document_is_a_question():
    assert process(claim())[:3] == ("approve", 51300, [])
    decision, payable, _, why = process(claim(without=DISCHARGE))
    assert (decision, payable) == ("query", 51300) and "no discharge summary" in why and "7.1" in why
    decision, _, _, why = process(claim(without=BILL))
    assert decision == "query" and "no final bill" in why
    decision, payable, _, why = process(claim(without=ID_CARD))          # the core system knows the member
    assert (decision, payable) == ("approve", 51300) and "ID card is not on the claim" in why


@pytest.mark.parametrize("part, reason", [
    (dict(right=0.62), "no amounts can be read on the bill"),            # used to be a rejection of 0 rupees
    (dict(bottom=0.42), "the total is not on the bill page"),            # used to look like a changed total
    (dict(top=0.27), "no patient name and no bill number"),
], ids=["amounts cut off", "total cut off", "top cut off"])
def test_a_cut_off_bill_is_a_question(part, reason):
    decision, _, flags, why = process(claim(files={BILL: photo_of_bill(**part)}))
    assert decision == "query" and flags == [] and reason in why


def test_a_damaged_file_does_not_stop_the_other_documents():
    half = (FOLDER / ID_CARD).read_bytes()
    decision, payable, _, why = process(claim(files={ID_CARD: half[:len(half) // 3]}))
    assert (decision, payable) == ("query", 51300) and f"'{ID_CARD}' is damaged" in why
    with pytest.raises(Exception, match="No document could be opened"):
        process({BILL: b"%PDF-1.4 cut off"})
