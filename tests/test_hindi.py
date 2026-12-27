"""Bonus: Hindi pages. A doubtful reading asks an officer; it never accuses anyone and never changes the money silently."""
from pathlib import Path

import pytest

from app.ingestion import hindi
from app.ingestion.hindi import DIAGNOSES, LABELS, _date, lookup, transliterate
from app.ingestion.hindi_check import close_names, doubts, use_official_name
from app.ingestion.parsers import Evidence, Field, LineItem, PageExtraction
from app.ingestion.reconcile import reconcile

FIXTURES = Path(__file__).parent / "fixtures" / "hindi"
needs_hindi = pytest.mark.skipif(not hindi.available(), reason="Tesseract's Hindi data is not installed")


def test_hindi_words_become_the_words_our_parser_knows():
    assert LABELS[lookup("भरती की तारीखः", LABELS)[0]][1]["bill"] == "Admitted"       # OCR dropped the halant
    assert DIAGNOSES[lookup("डेंगु बुखार", DIAGNOSES)[0]] == "Dengue fever"
    assert lookup("कुछ और", DIAGNOSES)[0] is None                                     # unknown stays unknown
    assert (transliterate("मोहन"), transliterate("जोशी")) == ("Mohan", "Joshi")


def test_a_damaged_date_is_refused_not_repaired():
    assert _date("०५/१२/२०२६") == _date("2026-12-05") == "2026-12-05"
    assert _date("2026-2-0") is None and _date("२०२६-१३-०५") is None


def page(doc_type, fields, items=(), index=0, method="ocr-hindi"):
    ev = Evidence(index, 0, None, "")
    return PageExtraction(index, 0, doc_type, 0.9, language="hi", fields={k: Field(v, c, ev, method) for k, (v, c) in fields.items()},
                          line_items=[LineItem(d, a, c, ev) for d, a, c in items])


def claim(items, total, name="Mohan Joshi", days=5, discharge="2026-12-10"):
    stay = {"admission_date": ("2026-12-05", 0.9), "discharge_date": (discharge, 0.9), "patient_name": (name, 0.75)}
    room = {"room": ({"room_type": "normal", "label": "Single", "rate_per_day": 5000.0, "days": days}, 0.9), "total": (total, 1.0)}
    pages = [page("bill", stay | room, items), page("discharge", stay | {"diagnosis": ({"name": "Dengue fever", "icd10": None}, 0.9)}, index=1)]
    return pages, reconcile([(p, f"{i:064x}") for i, p in enumerate(pages)])


GOOD = [("Room rent", 25000.0, 1.0), ("Pharmacy", 4000.0, 1.0)]
MEMBER = {"name": "Mohan Joshi"}


def test_a_clean_hindi_claim_has_no_doubts():
    pages, view = claim(GOOD, 29000.0, name="Mohan Noshi")
    assert doubts(pages, view, MEMBER) == []
    use_official_name(view, MEMBER)
    assert view.value("patient_name") == "Mohan Joshi"            # the core's spelling, not ours


@pytest.mark.parametrize("items,total,extra,expect", [
    (GOOD, 29500.0, {}, "add up to"),
    ([("Room rent", 25000.0, 0.7), ("Pharmacy", 4000.0, 0.7)], 29000.0, {}, "amounts unclear"),      # two misreads can cancel out
    ([("Room rent", 25000.0, 1.0), ("Gargar", 4000.0, 1.0)], 29000.0, {}, "not recognised"),
    (GOOD, 29000.0, {"name": "Suresh Kumar"}, "the member is"),
    (GOOD, 29000.0, {"discharge": "2026-12-12"}, "room days"),
    (GOOD, 29000.0, {"discharge": "2026-12-01"}, "earlier than the admission"),
])
def test_each_doubt_is_named(items, total, extra, expect):
    pages, view = claim(items, total, **extra)
    assert any(expect in d for d in doubts(pages, view, MEMBER))


def test_a_doubt_never_becomes_a_fraud_flag():
    from datetime import date

    from app.fraud.signals import detect
    pages, view = claim(GOOD, 99000.0, name="Suresh Kumar", discharge="2026-12-01")
    assert detect(view, today=date(2026, 12, 27), prior_bills=[], member=MEMBER) == []
    assert not close_names("Suresh Kumar", "Mohan Joshi")


@needs_hindi
def test_printed_hindi_claim_end_to_end(monkeypatch):
    """Three scans in, the right decision out, through the whole pipeline. The amounts are written ०१२३४५६७८९."""
    import app.pipeline as pipeline
    from app.db import init_db, session_scope
    from app.models import Claim, ClaimFile
    monkeypatch.setattr(pipeline.settings, "future_date_grace_days", 3650)
    init_db()
    with session_scope() as s:
        s.query(Claim).filter(Claim.id == "HINDI3").delete()
        s.add(Claim(id="HINDI3", policy_number="STH2402072", network=True))
        s.flush()
        for i, f in enumerate(sorted((FIXTURES / "HI3_printed").glob("*.jpg"))):
            s.add(ClaimFile(claim_id="HINDI3", position=i, filename=f.name, content=f.read_bytes(), size=1))
    pipeline.process_claim("HINDI3")
    with session_scope() as s:
        c = s.get(Claim, "HINDI3")
        assert (c.decision, c.payable_amount, c.fraud_flags) == ("partial", 46601, [])
        assert c.result["fields"]["patient_name"] == "Arvind Rao" and c.result["fields"]["diagnosis"] == "Dengue fever"
        assert {p["language"] for p in c.detail["pages"]} == {"hi"}
        assert "[In English]" in s.query(pipeline.PageAsset).filter_by(claim_id="HINDI3").first().ocr_text


@needs_hindi
def test_english_pages_never_take_the_hindi_path():
    from app.ingestion.extract import extract_file
    f = FIXTURES.parent / "CLM001" / "scan_01.pdf"
    assert extract_file(f.read_bytes(), 0, f.name)[0].extraction.language == "en"
