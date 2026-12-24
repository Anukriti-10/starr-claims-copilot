from datetime import date

from app.fraud.signals import detect, name_similarity
from app.ingestion.reconcile import ClaimView


def test_dropped_word_is_not_a_different_person():
    assert name_similarity("Lalitha", "Lalitha Chauhan") == 1.0
    assert name_similarity("Rekha Rao", "Rekha Bhatt") < 0.75


def test_total_mismatch_and_duplicate():
    v = ClaimView(bills=[{"file_index": 0, "page_index": 0, "bill_no": "SUN/2026/91722", "stated_total": 97250.0,
                          "items_total": 57250.0, "hospital": "Sunrise", "bill_date": None, "dhash": None}])
    flags = detect(v, today=date(2026, 12, 21), prior_bills=[{"claim_id": "CLM004", "bill_no": "SUN/2026/91722",
                                                              "items_total": 57250.0, "hospital": "Sunrise"}])
    assert {f["flag"] for f in flags} == {"total_mismatch", "duplicate_bill"}
