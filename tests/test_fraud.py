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


def image_twin(**change):
    bill = {"file_index": 0, "page_index": 0, "bill_no": "GRV/1", "stated_total": 27000.0, "items_total": 27000.0, "hospital": "Green Valley",
            "bill_date": None, "dhash": "f" * 16, "admission_date": "2026-11-08"}
    prior = {"claim_id": "A", "bill_no": "GRV/2", "items_total": 27000.0, "hospital": "Green Valley", "dhash": "f" * 16, "admission_date": "2026-11-08"}
    return [f["flag"] for f in detect(ClaimView(bills=[bill]), today=date(2026, 12, 21), prior_bills=[prior | change])]


def test_altered_bill_number_is_caught_but_repeat_visits_are_not():
    assert image_twin() == ["duplicate_bill"]                                  # same paper, new number
    assert image_twin(admission_date="2026-11-01") == []                       # last week's dialysis session
    assert image_twin(items_total=35000.0) == []                               # another patient's bill on the same template


def test_name_and_age_mismatch():
    from app.ingestion.reconcile import Candidate
    ev = {"file_index": 0, "page_index": 0}
    v = ClaimView(alternatives={"patient_name": [Candidate("Rekha Rao", 0.95, "bill", ev), Candidate("Rekha Bhatt", 0.95, "id", ev)],
                                "age": [Candidate(34, 0.95, "discharge", ev), Candidate({"age": 51, "sex": "F"}, 0.95, "bill", ev)]})
    flags = detect(v, today=date(2026, 12, 21), prior_bills=[])
    assert [f["flag"] for f in flags] == ["name_age_mismatch", "name_age_mismatch"]
