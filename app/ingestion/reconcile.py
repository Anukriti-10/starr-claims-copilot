"""Merge many pages into one view of the claim.

Each claim field is picked from the most reliable document for it:
  dates and diagnosis  → discharge summary first, then the bill
  money and room       → the final bill
  plan / sum insured   → core system first (see pipeline), the ID card as fallback
The other documents' values are kept as 'alternatives' so the officer sees
every place a field appears, and the fraud checks can compare them.
Duplicate copies of the same page inside one claim are folded together
(the brief warns about duplicated pages; that is not fraud by itself).
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from .extract import hamming
from .parsers import Field, LineItem, PageExtraction

SOURCE_PRIORITY = {
    "patient_name": [("discharge", "patient_name"), ("bill", "patient_name"), ("id", "member_name"), ("lab", "patient_name"), ("prescription", "patient_name")],
    "admission_date": [("discharge", "admission_date"), ("bill", "admission_date")],
    "discharge_date": [("discharge", "discharge_date"), ("bill", "discharge_date")],
    "diagnosis": [("discharge", "diagnosis")],
    "procedure": [("discharge", "procedure")],
    "age": [("discharge", "age"), ("bill", "age_sex")],
    "policy_number": [("bill", "policy_number"), ("id", "policy_number")],
    "plan": [("id", "plan")],
    "sum_insured": [("id", "sum_insured")],
    "dob": [("id", "dob")],
    "hospital": [("bill", "header"), ("discharge", "header")],
    "bill_no": [("bill", "bill_no")],
    "bill_date": [("bill", "bill_date")],
    "room": [("bill", "room")],
}


@dataclass
class Candidate:
    value: Any
    confidence: float
    doc_type: str
    evidence: dict


@dataclass
class ClaimView:
    fields: dict[str, Candidate | None] = field(default_factory=dict)
    alternatives: dict[str, list[Candidate]] = field(default_factory=dict)
    bills: list[dict] = field(default_factory=list)          # distinct bills with their items
    line_items: list[LineItem] = field(default_factory=list)
    stated_total: float | None = None
    items_total: float | None = None
    duplicate_pages: list[dict] = field(default_factory=list)
    page_types: list[dict] = field(default_factory=list)
    missing_documents: list[str] = field(default_factory=list)

    def value(self, name: str) -> Any:
        c = self.fields.get(name)
        v = c.value if c else None
        if name == "age" and isinstance(v, dict):
            return v.get("age")
        if name == "diagnosis" and isinstance(v, dict):
            return v.get("name")
        return v

    def to_dict(self) -> dict:
        return asdict(self)


def _cand(ex: PageExtraction, f: Field) -> Candidate:
    return Candidate(f.value, f.confidence, ex.doc_type, asdict(f.evidence) | {"method": f.method})


def fold_duplicates(pages: list[tuple[PageExtraction, str]]) -> tuple[list[PageExtraction], list[dict]]:
    """pages = (extraction, dhash). Same doc type + same bill number, or near-identical
    pixels, means the same paper scanned twice: keep the best-read copy."""
    kept: list[tuple[PageExtraction, str]] = []
    dups = []
    for ex, dh in pages:
        twin = None
        for i, (k, kdh) in enumerate(kept):
            if k.doc_type != ex.doc_type:
                continue
            same_no = ex.doc_type == "bill" and ex.get("bill_no") and ex.get("bill_no") == k.get("bill_no")
            if same_no or hamming(dh, kdh) <= 12:
                twin = i
                break
        if twin is None:
            kept.append((ex, dh))
            continue
        k = kept[twin][0]
        score = lambda e: sum(f.confidence for f in e.fields.values()) + sum(li.confidence for li in e.line_items)
        better, worse = (ex, k) if score(ex) > score(k) else (k, ex)
        if better is ex:
            kept[twin] = (ex, dh)
        dups.append({"kept": [better.file_index, better.page_index], "dropped": [worse.file_index, worse.page_index],
                     "doc_type": ex.doc_type})
    return [k for k, _ in kept], dups


def _vote(cands: list[Candidate]) -> Candidate | None:
    """OCR misreads one copy ('Lyer' for 'Iyer'); the spelling most documents agree on wins."""
    weight = {"id": 1.3, "bill": 1.1, "discharge": 1.0, "lab": 0.5, "prescription": 0.3}
    tally: dict[str, float] = {}
    for c in cands:
        if c.value:
            tally[c.value.lower()] = tally.get(c.value.lower(), 0) + c.confidence * weight.get(c.doc_type, 0.5)
    if not tally:
        return None
    best = max(tally, key=tally.get)
    return next(c for c in cands if c.value and c.value.lower() == best)


def _repair_dates(view: "ClaimView", by_type: dict) -> None:
    """If discharge is before admission on the documents, recover the likely true discharge
    date from the days billed for the room and the prescription date (written at discharge).
    The fraud check still raises impossible_dates; this only fixes the reported field."""
    from datetime import date, timedelta
    try:
        adm = date.fromisoformat(view.value("admission_date") or "")
        dis = date.fromisoformat(view.value("discharge_date") or "")
    except ValueError:
        return
    if dis >= adm:
        return
    room = view.value("room") or {}
    guesses = []
    if room.get("days"):
        guesses.append((adm + timedelta(days=int(room["days"]))).isoformat())
    for ex in by_type.get("prescription", []):
        if ex.get("rx_date") and ex.get("rx_date") >= adm.isoformat():
            guesses.append(ex.get("rx_date"))
    if guesses:
        best = max(set(guesses), key=guesses.count)
        old = view.fields["discharge_date"]
        view.fields["discharge_date"] = Candidate(best, 0.6, "derived", (old.evidence if old else {}) | {
            "method": "derived", "text": f"documents show {dis} (before admission); {best} from days billed / prescription date"})


def reconcile(pages: list[tuple[PageExtraction, str]]) -> ClaimView:
    view = ClaimView()
    view.page_types = [{"file_index": e.file_index, "page_index": e.page_index, "doc_type": e.doc_type,
                        "confidence": e.type_confidence} for e, _ in pages]
    unique, view.duplicate_pages = fold_duplicates(pages)
    by_type: dict[str, list[PageExtraction]] = {}
    for ex in unique:
        by_type.setdefault(ex.doc_type, []).append(ex)

    for name, sources in SOURCE_PRIORITY.items():
        cands = []
        for doc_type, fname in sources:
            for ex in by_type.get(doc_type, []):
                if fname in ex.fields:
                    cands.append(_cand(ex, ex.fields[fname]))
        view.alternatives[name] = cands
        # first source in priority order that read the field with reasonable confidence
        chosen = next((c for c in cands if c.confidence >= 0.5), cands[0] if cands else None)
        if name == "patient_name" and len(cands) >= 2:
            chosen = _vote(cands) or chosen
        view.fields[name] = chosen
    _repair_dates(view, by_type)

    hashes = {(e.file_index, e.page_index): dh for e, dh in pages}
    for ex in by_type.get("bill", []):
        items_sum = round(sum(li.amount for li in ex.line_items), 2)
        total = ex.get("total")
        if "total_label_unreadable" in ex.issues and total is not None and abs(total - items_sum) > 1:
            total = None         # no word "Total" on the page: this is the last line of a cut-off bill, not a changed total
        view.bills.append({"file_index": ex.file_index, "page_index": ex.page_index, "bill_no": ex.get("bill_no"),
                           "stated_total": total, "items_total": items_sum, "issues": ex.issues, "language": ex.language,
                           "admission_date": ex.get("admission_date"), "discharge_date": ex.get("discharge_date"),
                           "bill_date": ex.get("bill_date"), "hospital": ex.get("header"),
                           "patient_name": ex.get("patient_name"),
                           "dhash": hashes.get((ex.file_index, ex.page_index))})
        view.line_items.extend(ex.line_items)
    if view.bills:
        view.items_total = round(sum(b["items_total"] for b in view.bills), 2)
        totals = [b["stated_total"] for b in view.bills if b["stated_total"] is not None]
        view.stated_total = round(sum(totals), 2) if totals else None
    for needed in ("bill", "discharge", "id"):
        if needed not in by_type:
            view.missing_documents.append(needed)
    return view
