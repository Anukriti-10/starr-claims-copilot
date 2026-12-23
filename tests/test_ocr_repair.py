from app.ingestion.bill_table import repair_to_total
from app.ingestion.ocr import parse_money
from app.ingestion.parsers import norm_age_sex, norm_date, norm_name


def test_money_tokens():
    assert parse_money("30, 000.00") == 30000.0
    assert parse_money("1,20,000.00") == 120000.0
    assert parse_money("TOTAL") is None


def test_dates():
    assert norm_date("2026- 11- 22")[0] == "2026-11-22"
    v, c = norm_date("3026-10-09")          # leading digit misread: repaired, trusted less
    assert v == "2026-10-09" and c < 1


def test_name_fixes_lowercase_l():
    assert norm_name("Anita lyer")[0] == "Anita Iyer"


def test_age_slash_read_as_seven():
    v, c = norm_age_sex("357M")
    assert v == {"age": 35, "sex": "M"} and c < 1


def test_paise_noise_is_repaired():
    assert repair_to_total([12600.99, 1000.0], [[], []], 13600.0)[1] == "dropped_misread_paise"


def test_single_digit_repair_only_on_uncertain_rows():
    fixed = repair_to_total([25000.0, 4900.0, 6000.0], [[], [], []], 35000.0, [1.0, 0.8, 1.0])
    assert fixed and fixed[0] == [25000.0, 4000.0, 6000.0]


def test_tampered_total_is_not_repaired():
    # CLM008: confident reads that sum to 57,250 against a printed 97,250 stay a mismatch
    assert repair_to_total([35000.0, 22250.0], [[], []], 97250.0, [1.0, 1.0]) is None
