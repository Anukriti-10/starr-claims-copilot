"""The model is optional, limited and checked: it can explain the wording, but it never decides the money."""
import httpx
import pytest

from app.llm import clauses, client

STEPS = [{"rule": "Co-payment", "clause": "6.1", "applied": True, "before": "₹50,000.00", "after": "₹40,000.00",
          "explanation": "Co-payment of 20% applied after all other deductions."},
         {"rule": "Room rent limit", "clause": "4.1", "applied": False, "before": "₹50,000.00", "after": "₹50,000.00", "explanation": "Within the limit."}]


@pytest.fixture(autouse=True)
def model(monkeypatch):
    client._calls.clear()
    client._accepted.clear()
    for k, v in {"llm_provider": "openai", "llm_model": "in.openai.gpt-5.6-luna", "llm_api_key": "test", "llm_base_url": "https://model.example/openai/v1"}.items():
        monkeypatch.setattr(client.settings, k, v)


def server(monkeypatch, answer):
    seen, real = [], httpx.Client

    def handle(request):
        import json
        body = json.loads(request.content)
        seen.append(body)
        return answer(body)
    monkeypatch.setattr(client.httpx, "Client", lambda **k: real(transport=httpx.MockTransport(handle), **k))
    return seen


def reply(text):
    return httpx.Response(200, json={"choices": [{"message": {"content": text}}], "usage": {"prompt_tokens": 1000, "completion_tokens": 100}})


def test_an_option_the_server_does_not_know_is_left_out_and_remembered(monkeypatch):
    seen = server(monkeypatch, lambda b: httpx.Response(400) if "response_format" in b else reply('{"ok": true}'))
    assert client.chat_json("s", "p")[0] == {"ok": True}
    assert client.chat_json("s", "p")[0] == {"ok": True}
    assert ["response_format" in b for b in seen] == [True, False, False]
    assert all("max_completion_tokens" in b for b in seen)


def test_a_wrong_key_is_an_error_not_a_retry(monkeypatch):
    seen = server(monkeypatch, lambda b: httpx.Response(401))
    with pytest.raises(httpx.HTTPStatusError):
        client.chat_json("s", "p")
    assert len(seen) == 1


def test_calls_stop_at_the_daily_limit(monkeypatch):
    server(monkeypatch, lambda b: reply("{}"))
    monkeypatch.setattr(client.settings, "llm_max_calls_per_day", 2)
    client.chat_json("s", "p")
    client.chat_json("s", "p")
    with pytest.raises(RuntimeError, match="daily limit"):
        client.chat_json("s", "p")


def explain(monkeypatch, plain, quote="20% of the admissible amount"):
    import json
    server(monkeypatch, lambda b: reply(json.dumps({"points": [{"clause": "6.1", "plain": plain, "quote": quote}]})))
    points, _ = clauses.explain("senior", STEPS)
    assert [p["clause"] for p in points] == ["6.1"]               # only clauses that changed the amount
    return points[0]["plain"]


def test_a_true_explanation_is_shown(monkeypatch):
    quote = clauses.catalog.clause_text("senior", "6.1")[:40]
    assert explain(monkeypatch, "The member pays 20% of the bill, so ₹50,000 becomes ₹40,000.", quote)


def test_an_explanation_with_a_new_number_is_dropped(monkeypatch):
    quote = clauses.catalog.clause_text("senior", "6.1")[:40]
    assert explain(monkeypatch, "The member pays 20%, so ₹45,000 is payable.", quote) is None


def test_an_explanation_with_an_invented_quote_is_dropped(monkeypatch):
    assert explain(monkeypatch, "The member pays 20%.", "the insurer may reduce any claim at will") is None


@pytest.mark.parametrize("diagnosis,asked", [("Dengue fever", 0), ("Ureteric stone", 1)])
def test_the_model_is_asked_only_what_the_tables_do_not_know(monkeypatch, diagnosis, asked):
    from pathlib import Path

    import app.pipeline as pipeline
    from app.db import init_db, session_scope
    from app.models import Claim, ClaimFile
    seen, ocr = [], pipeline.extract_file

    def read(data, pos, name):
        pages = ocr(data, pos, name)
        for p in pages:
            if "diagnosis" in p.extraction.fields:
                p.extraction.fields["diagnosis"].value = {"name": diagnosis, "icd10": None}
        return pages
    monkeypatch.setattr(pipeline, "extract_file", read)
    monkeypatch.setattr(pipeline, "needs_vision", lambda ex: [])
    monkeypatch.setattr(pipeline.settings, "future_date_grace_days", 3650)
    monkeypatch.setattr(clauses, "interpret", lambda *a: seen.append(a) or ({}, None))
    init_db()
    with session_scope() as s:
        s.query(Claim).filter(Claim.id == "ASK").delete()
        s.query(ClaimFile).filter(ClaimFile.claim_id == "ASK").delete()
        s.add(Claim(id="ASK", policy_number="STH2402479", network=True))
        s.flush()
        for i, f in enumerate(sorted((Path(__file__).parent / "fixtures/cr/CRD2").glob("*.pdf"))):
            s.add(ClaimFile(claim_id="ASK", position=i, filename=f.name, content=f.read_bytes(), size=1))
    pipeline.process_claim("ASK")
    assert len(seen) == asked


def test_the_model_cannot_tidy_up_a_tampered_bill_and_its_readings_are_confirmed(monkeypatch):
    import json

    from app.ingestion.parsers import Evidence, Field, LineItem, PageExtraction
    from app.llm import assist
    ev = Evidence(0, 0, None, "")
    server(monkeypatch, lambda b: reply(json.dumps({"doc_type": "bill", "fields": {"total": 97250, "room_rate_per_day": 4000, "room_days": 2},
                                                    "line_items": [{"description": "Room rent", "amount": 97250}]})))
    bill = PageExtraction(0, 0, "bill", 0.9, fields={"total": Field(97250.0, 1.0, ev)}, line_items=[LineItem("Room rent", 57250.0, 1.0, ev)])
    page, _ = assist.read_page(bill, b"jpg")
    assert [li.amount for li in page.line_items] == [57250.0]                 # still a mismatch, still a fraud flag
    assert assist.read_by_model([page]) == ["room"]                           # the gap it filled goes to an officer
    empty = PageExtraction(0, 0, "bill", 0.9)
    page, _ = assist.read_page(empty, b"jpg")
    assert assist.read_by_model([page]) == ["total", "room", "bill lines"]


def test_without_a_model_the_wording_itself_is_shown(monkeypatch):
    monkeypatch.setattr(client.settings, "llm_provider", "none")
    points, usage = clauses.explain("senior", STEPS)
    assert usage is None and points[0]["text"] == clauses.catalog.clause_text("senior", "6.1")
