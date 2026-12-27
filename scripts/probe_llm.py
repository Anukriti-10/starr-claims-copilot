"""Test the model settings in .env with two small calls, before switching the model on.

    python -m scripts.probe_llm                      (server: sudo docker compose exec app python -m scripts.probe_llm)

1. Text: explain one policy clause. The quote must be word for word in the clause.
2. Picture: read a Hindi discharge summary from tests/fixtures (made-up patient).
Costs well under one rupee with a small model. It never prints the key.
"""
from __future__ import annotations

from pathlib import Path

from app.config import settings
from app.llm import assist, client, clauses

PAGE = Path(__file__).resolve().parent.parent / "tests/fixtures/hindi/HI1_handwriting_joined/discharge.jpg"
STEP = [{"rule": "Co-payment", "clause": "6.1", "applied": True, "before": "₹50,000.00", "after": "₹40,000.00",
         "explanation": "Co-payment of 20% applied after all other deductions."}]


def main() -> int:
    if not client.enabled():
        print("No model is configured: LLM_PROVIDER is none, or LLM_API_KEY is empty. Nothing was sent.")
        return 1
    print("model:", settings.llm_model or "(default)", "at", settings.llm_base_url or "(default address)")
    try:
        points, usage = clauses.explain("senior", STEP)
        print("1. text   :", points[0]["plain"] or "ANSWER REFUSED BY OUR CHECKS (wrong quote or a new number)")
        print("   cost   : ₹", usage["cost_inr"], " time:", usage["latency_s"], "s")
        data, usage = client.chat_json(assist.VISION_SYSTEM, assist.VISION_PROMPT, [PAGE.read_bytes()])
        fields = (data or {}).get("fields") or {}
        print("2. picture:", {k: fields.get(k) for k in ("patient_name", "admission_date", "discharge_date", "diagnosis")})
        print("   should be: Anita Joshi, 2026-12-10, 2026-12-13, asthma")
        print("   cost   : ₹", usage["cost_inr"], " time:", usage["latency_s"], "s")
    except Exception as exc:
        body = getattr(getattr(exc, "response", None), "text", "")
        print("FAILED:", type(exc).__name__, str(exc)[:300], body[:500])
        return 1
    print("Both calls worked.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
