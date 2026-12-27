"""The three places the LLM helps. Each returns data the deterministic code checks."""
from __future__ import annotations

from app.adjudication.categorize import CATEGORIES
from app.ingestion.parsers import Evidence, Field, LineItem, PageExtraction

from . import client

VISION_SYSTEM = ("You read Indian hospital claim documents. Return ONLY JSON. Copy values exactly as printed; "
                 "do not calculate or correct anything. Use null when a value is not on the page. "
                 "Documents may be in English or Hindi (Devanagari); give names transliterated to English.")
VISION_PROMPT = """Read this page and return:
{"doc_type": "bill|discharge|prescription|id|lab|other",
 "fields": {"patient_name": str|null, "age": int|null, "sex": "M|F"|null, "policy_number": str|null,
            "admission_date": "YYYY-MM-DD"|null, "discharge_date": "YYYY-MM-DD"|null, "diagnosis": str|null,
            "bill_no": str|null, "bill_date": "YYYY-MM-DD"|null, "room_type": "normal|icu"|null,
            "room_rate_per_day": number|null, "room_days": int|null, "total": number|null,
            "member_name": str|null, "plan": str|null, "dob": "YYYY-MM-DD"|null, "sum_insured": number|null},
 "line_items": [{"description": str, "amount": number}]}"""


def read_page(ex: PageExtraction, jpeg: bytes) -> tuple[PageExtraction, dict | None]:
    """Fill gaps in a page that local OCR could not read well. OCR values with high confidence are
    kept; the model only fills missing or low-confidence fields. Bill amounts we did read are never
    replaced: if they do not add up, that is a sign for an officer and not a mistake to tidy away.
    Whatever is filled in here is marked "vision", and read_by_model() sends the claim to an officer."""
    data, usage = client.chat_json(VISION_SYSTEM, VISION_PROMPT, [jpeg])
    if not data:
        return ex, usage
    ev = Evidence(ex.file_index, ex.page_index, None, "read by vision model")
    if ex.doc_type in ("unknown", "other") and data.get("doc_type"):
        ex.doc_type, ex.type_confidence = data["doc_type"], 0.8
    f = data.get("fields") or {}
    mapping = {"patient_name": "patient_name", "member_name": "member_name", "policy_number": "policy_number",
               "admission_date": "admission_date", "discharge_date": "discharge_date", "bill_no": "bill_no",
               "bill_date": "bill_date", "plan": "plan", "dob": "dob", "sum_insured": "sum_insured", "total": "total",
               "age": "age"}
    for src, dst in mapping.items():
        v = f.get(src)
        cur = ex.fields.get(dst)
        if v not in (None, "") and (cur is None or cur.confidence < 0.6):
            in_hindi = ex.language == "hi" and dst in ("patient_name", "member_name")
            ex.fields[dst] = Field(v, 0.8 if in_hindi else 0.85, ev, "ocr-hindi" if in_hindi else "vision")
    if f.get("diagnosis") and ("diagnosis" not in ex.fields or ex.fields["diagnosis"].confidence < 0.6):
        ex.fields["diagnosis"] = Field({"name": f["diagnosis"], "icd10": None}, 0.85, ev, "vision")
    if f.get("room_rate_per_day") and "room" not in ex.fields:
        ex.fields["room"] = Field({"room_type": f.get("room_type") or "normal", "label": "", "rate_per_day": float(f["room_rate_per_day"]),
                                   "days": int(f.get("room_days") or 1)}, 0.85, ev, "vision")
    items = data.get("line_items") or []
    total = ex.get("total")
    llm_sum = sum(float(i.get("amount") or 0) for i in items)
    if items and not ex.line_items and (total is None or abs(llm_sum - total) <= 0.5):
        ex.line_items = [LineItem(str(i["description"]), float(i["amount"]), 0.75, ev, method="vision") for i in items]
        ex.issues.append("line_items_from_vision")
    ex.engine = "tesseract+vision"
    return ex, usage


DECIDES_MONEY = ("total", "room", "admission_date", "discharge_date", "diagnosis")


def read_by_model(pages: list[PageExtraction]) -> list[str]:
    """What the payable amount depends on and only the model has read. An officer confirms it before money moves."""
    out = []
    for p in pages:
        if p.doc_type in ("bill", "discharge"):
            out += [name.replace("_", " ") for name in DECIDES_MONEY if name in p.fields and p.fields[name].method == "vision"]
            out += ["bill lines"] if any(li.method == "vision" for li in p.line_items) else []
    return list(dict.fromkeys(out))


def suggest_category(description: str) -> tuple[str | None, dict | None]:
    cats = ", ".join(CATEGORIES)
    data, usage = client.chat_json("You classify hospital bill lines. Return only JSON.",
                                   f'Line: "{description}". Pick one category from: {cats}, unknown. '
                                   'Return {"category": "...", "why": "..."}', max_tokens=200)
    cat = (data or {}).get("category")
    return (cat if cat in CATEGORIES else None), usage


def answer_question(question: str, pages: list[dict]) -> tuple[dict | None, dict | None]:
    context = "\n\n".join(f"[file {p['file_index'] + 1} page {p['page_index'] + 1} – {p['doc_type']}]\n{p['text']}" for p in pages)
    return client.chat_json(
        "You answer an insurance claims officer's questions using ONLY the claim documents given. "
        "Cite the page for every fact as [file N page M]. If the documents do not say, answer 'Not in the documents.' Return JSON.",
        f"Documents:\n{context}\n\nQuestion: {question}\nReturn {{\"answer\": \"...\", \"citations\": [\"file N page M\"]}}",
        max_tokens=600)
