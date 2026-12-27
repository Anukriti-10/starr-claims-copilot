"""The claim pipeline, run by a worker for each claim.

  download → per page: render, OCR, classify, parse (+ vision for weak pages)
  → reconcile documents → member from core (SOAP) → fraud signals
  → deterministic adjudication → decision → audit → (optional) push to core
Every step records its latency; LLM calls record tokens and ₹ cost.
"""
from __future__ import annotations

import copy
import hashlib
import logging
import time
from dataclasses import asdict
from datetime import date

from sqlalchemy import delete, select, and_, or_

from app import audit, hospitals
from app.adjudication import complete
from app.adjudication.categorize import categorize
from app.adjudication.engine import adjudicate
from app.adjudication.facts import build_facts
from app.core.service import member_for
from app.db import session_scope
from app.config import settings
from app.fraud.signals import detect, flag_names, future_dates, same_bill
from app.ingestion.extract import extract_file, needs_vision
from app.ingestion.fetch import download
from app.ingestion.hindi_check import doubts, use_official_name
from app.ingestion.parsers import KNOWN_DIAGNOSES
from app.ingestion.reconcile import reconcile
from app.ingestion.render import DamagedFile, to_jpeg_bytes
from app.jobs import enqueue, handler
from app.llm import assist, clauses
from app.llm import client as llm
from app.models import BillFingerprint, Claim, ClaimFile, LlmUsage, PageAsset, now
from app.policy import catalog

log = logging.getLogger("pipeline")
# what the engine could not settle alone → the sentence the officer sees; any of these means "query"
HARD_BLOCKERS = {
    "plan_unknown": "The member's plan could not be found.",
    "sum_insured_unknown": "The sum insured could not be found.",
    "network_unknown": "Set whether the hospital is in Starr's network: a non-network hospital carries a 15% co-pay (CR-2).",
    "rules_date_unknown": "The admission date could not be read, so the policy year is not certain.",
    "possible_exclusion": "The treatment may be excluded under clause 5.2. An officer must confirm.",
    "no_final_bill": "There is no final bill on the claim.",
    "core_unavailable": "The member's record could not be read from the core system, so the policy start date and the waiting periods are not checked. Process the claim again when the core is back.",
    "incomplete": "The claim is not complete, so ask for the missing part (policy clauses 7.1 and 7.2)",
    "hindi_page_check": "A Hindi page could not be read with certainty",
    "read_by_model": "Read from the page by the model, so an officer must compare it with the document",
    "changed_by_model": "The amount depends on how the model reads the policy wording, so an officer must confirm it",
}


def _stage(claim_id: str, stage: str, progress: int) -> None:
    with session_scope() as s:
        c = s.get(Claim, claim_id)
        c.stage, c.progress = stage, progress


def _usage(s, claim_id: str, step: str, usage: dict | None) -> float:
    if not usage:
        return 0.0
    s.add(LlmUsage(claim_id=claim_id, step=step, **{k: usage[k] for k in ("provider", "model", "input_tokens", "output_tokens", "cost_inr", "latency_s")}))
    return usage["cost_inr"]


def _other_bills(s, claim_id: str, earlier: bool) -> list[dict]:
    """Bills on claims received before (or after) this one. The first claim with a bill is the original."""
    received = s.get(Claim, claim_id).created_at
    if earlier:
        order = or_(Claim.created_at < received, and_(Claim.created_at == received, Claim.id < claim_id))
    else:
        order = or_(Claim.created_at > received, and_(Claim.created_at == received, Claim.id > claim_id))
    rows = s.execute(select(BillFingerprint, Claim.result).join(Claim, Claim.id == BillFingerprint.claim_id).where(order))
    return [{"claim_id": b.claim_id, "bill_no": b.bill_no, "hospital": b.hospital, "items_total": b.items_total, "dhash": b.dhash,
             "admission_date": ((res or {}).get("fields") or {}).get("admission_date")} for b, res in rows]


@handler("process")
def process_claim(claim_id: str, payload: dict | None = None) -> None:
    t_all = time.perf_counter()
    timings: dict[str, float] = {}
    with session_scope() as s:
        c = s.get(Claim, claim_id)
        c.status, c.stage, c.progress, c.started_at, c.error = "processing", "downloading", 5, now(), None
        policy_number, network, source = c.policy_number, c.network, c.source

    # 1. download
    t = time.perf_counter()
    with session_scope() as s:
        files = s.execute(select(ClaimFile).where(ClaimFile.claim_id == claim_id).order_by(ClaimFile.position)).scalars().all()
        for f in files:
            if f.content is None and f.url:
                data, name = download(f.url)
                f.content, f.size, f.sha256 = data, len(data), hashlib.sha256(data).hexdigest()
                f.filename = f.filename or name
        blobs = [(f.position, f.filename, f.content) for f in files]
    timings["download_s"] = round(time.perf_counter() - t, 3)

    # 2. extract every page
    t = time.perf_counter()
    extracted, damaged, cost, vision_pages = [], [], 0.0, 0
    for n, (pos, name, data) in enumerate(blobs):
        try:
            pages = extract_file(data, pos, name)
        except DamagedFile as exc:              # one broken photo must not stop the other documents
            log.warning("%s: %s", claim_id, exc)
            damaged.append(name or f"file {pos + 1}")
            pages = []
        for page in pages:
            reasons = needs_vision(page.extraction)
            if llm.enabled() and any(r != "items_do_not_sum_to_total" for r in reasons):     # a bill that does not add up is for an officer
                try:
                    jpeg = to_jpeg_bytes(page.image.image, 85)
                    page.extraction, usage = assist.read_page(page.extraction, jpeg)
                    vision_pages += 1
                    with session_scope() as s:
                        cost += _usage(s, claim_id, "vision_page", usage)
                except Exception as exc:  # the model is an enhancer; OCR result stands if it fails
                    log.warning("vision failed on %s p%s: %s", claim_id, pos, exc)
            page.extraction.issues += [f"weak_ocr:{r}" for r in reasons]
            extracted.append(page)
        _stage(claim_id, "extracting", 10 + int(60 * (n + 1) / max(1, len(blobs))))
    if damaged and not extracted:
        raise DamagedFile(f"No document could be opened: {', '.join(damaged)}")
    timings["extract_s"] = round(time.perf_counter() - t, 3)
    with session_scope() as s:
        s.execute(delete(PageAsset).where(PageAsset.claim_id == claim_id))
        for p in extracted:
            prev = p.image.preview
            s.add(PageAsset(claim_id=claim_id, file_index=p.image.file_index, page_index=p.image.page_index,
                            doc_type=p.extraction.doc_type, jpeg=to_jpeg_bytes(prev, 82), width=prev.width,
                            height=prev.height, ocr_text=p.extraction.text))

    # 3. one view of the claim
    t = time.perf_counter()
    view = reconcile([(p.extraction, p.dhash) for p in extracted])
    timings["reconcile_s"] = round(time.perf_counter() - t, 3)

    # network status (CR-2): as stated on the claim, else what we know about this hospital, else unknown
    network_source = "stated on the claim" if network is not None else "unknown"
    try:
        with session_scope() as s:
            if network is None:
                known = hospitals.find(s, view.value("hospital"))
                if known:
                    network, network_source = known.network, f"known for {known.name}"
            elif source in ("eval", "upload"):
                hospitals.remember(s, view.value("hospital"), network, "claim")
    except Exception as exc:      # the list is a convenience: two workers adding one hospital must not fail a claim
        log.warning("hospital list: %s", exc)

    # 4. member record from the core system (fallback: ID card)
    _stage(claim_id, "core_lookup", 75)
    t = time.perf_counter()
    id_card = {"name": view.value("patient_name"), "plan": view.value("plan"), "sum_insured": view.value("sum_insured"),
               "dob": view.value("dob"), "first_policy_start": None}
    member, member_source, core_error = member_for(policy_number or view.value("policy_number"), id_card)
    timings["core_s"] = round(time.perf_counter() - t, 3)
    use_official_name(view, member if member_source != "id_card" else {})

    # 5. fraud signals (compare with bills on claims received before this one)
    _stage(claim_id, "fraud_checks", 85)
    t = time.perf_counter()
    with session_scope() as s:
        prior = _other_bills(s, claim_id, earlier=True)
    flags = detect(view, today=date.today(), prior_bills=prior,
                   member=member if member_source in ("core", "cache") else None,
                   future_grace_days=settings.future_date_grace_days)
    timings["fraud_s"] = round(time.perf_counter() - t, 3)

    # 6. adjudicate (deterministic)
    _stage(claim_id, "adjudicating", 92)
    t = time.perf_counter()
    discharge_text = "\n".join(p.extraction.text for p in extracted if p.extraction.doc_type == "discharge")
    facts = build_facts(view, member, network=network, discharge_text=discharge_text)
    interpretation, without_model = None, copy.deepcopy(facts)
    unknown = [ln.description for ln in facts.lines if categorize(ln.description)[0] == "unknown"]
    if llm.enabled() and facts.plan and (unknown or facts.diagnosis not in KNOWN_DIAGNOSES):
        # M3: the model reads the clause wording only for what the tables could not decide; citations are verified
        try:
            interpretation, usage = clauses.interpret(facts.plan, facts.diagnosis, facts.procedure, unknown)
            facts.interpretation = interpretation
            with session_scope() as s:
                cost += _usage(s, claim_id, "clause_interpretation", usage)
        except Exception as exc:  # the rules still decide on their own
            log.warning("clause interpretation failed for %s: %s", claim_id, exc)
    adj = adjudicate(facts)
    by_rules = adjudicate(without_model) if interpretation else adj      # did the model's reading change the money?
    adj.notes += future_dates(view, today=date.today())
    suggestions = {}
    if llm.enabled():
        for b in adj.blockers:
            if b.startswith("uncategorised_item:"):
                try:
                    cat, usage = assist.suggest_category(b.split(":", 1)[1])
                    suggestions[b.split(":", 1)[1]] = cat
                    with session_scope() as s:
                        cost += _usage(s, claim_id, "categorise", usage)
                except Exception as exc:
                    log.warning("category suggestion failed: %s", exc)
    timings["adjudicate_s"] = round(time.perf_counter() - t, 3)

    hard = [b for b in adj.blockers if b in HARD_BLOCKERS]
    if "bill" in view.missing_documents:
        hard.append("no_final_bill")
    if member_source == "id_card" and settings.core_mode != "documents":
        hard.append("core_unavailable")          # an ID card does not say when the policy started
    pages, confirmed = [p.extraction for p in extracted], member_source in ("core", "cache")
    to_check = {"incomplete": complete.gaps(view, facts, adj.blockers, damaged, confirmed),
                "hindi_page_check": doubts(pages, view, member), "read_by_model": assist.read_by_model(pages),
                "changed_by_model": [f"our own tables alone give {by_rules.base_decision}, ₹{by_rules.payable:,}"]
                if (by_rules.base_decision, by_rules.payable) != (adj.base_decision, adj.payable) else []}
    hard += [name for name, what in to_check.items() if what]
    decision = "query" if (flags or hard) else adj.base_decision
    day_care = adj.claim_type == "daycare"
    reasons = [f"Claim type: day-care, because {facts.claim_type_reason}." if day_care else "Claim type: inpatient."]
    if adj.base_decision == "reject" and adj.steps and adj.steps[-1].applied:
        reasons.append(adj.steps[-1].explanation)
    elif day_care:
        reasons.append("Room rent limit not applied to a day-care claim (CR-1).")
    if "CR-2" in adj.clauses_applied:
        reasons.append("Non-network hospital: 15% co-pay added, 30% at most in total (CR-2).")
    reasons += [f["detail"] for f in flags]
    reasons += complete.remarks(view, confirmed)
    reasons += [HARD_BLOCKERS[h] + (f": {'; '.join(to_check[h])}." if h in to_check else "") for h in hard]
    fields = {"patient_name": view.value("patient_name"), "admission_date": view.value("admission_date"),
              "discharge_date": view.value("discharge_date"), "diagnosis": view.value("diagnosis"),
              "total_billed": adj.total_billed}
    result = {"decision": decision, "payable_amount": adj.payable, "fields": fields, "fraud_flags": flag_names(flags),
              "claim_type": adj.claim_type}
    timings["total_s"] = round(time.perf_counter() - t_all, 3)
    detail = {
        "fields": {k: (asdict(v) if v else None) for k, v in view.fields.items()},
        "alternatives": {k: [asdict(c) for c in v] for k, v in view.alternatives.items()},
        "bills": view.bills, "duplicate_pages": view.duplicate_pages, "page_types": view.page_types,
        "missing_documents": view.missing_documents,
        "pages": [{"file_index": p.extraction.file_index, "page_index": p.extraction.page_index,
                   "doc_type": p.extraction.doc_type, "type_confidence": p.extraction.type_confidence,
                   "engine": p.extraction.engine, "language": p.extraction.language, "issues": p.extraction.issues,
                   "fields": {k: asdict(v) for k, v in p.extraction.fields.items()},
                   "timings": p.timings} for p in extracted],
        "member": member, "member_source": member_source, "core_error": core_error,
        "plan": facts.plan, "plan_name": catalog.plan(facts.plan)["name"] if facts.plan else None,
        "age_at_admission": facts.age_at_admission, "network": network, "network_source": network_source,
        "claim_type": adj.claim_type, "rules_version": adj.rules_version,
        "adjudication": adj.to_dict(), "fraud": flags, "reasons": reasons, "hard_blockers": hard,
        "category_suggestions": suggestions, "timings": timings, "vision_pages": vision_pages,
        "interpretation": interpretation,
        "citations": {cl: catalog.citation(facts.plan, cl) for cl in adj.clauses_applied + (["7.4"] if flags else [])} if facts.plan else {},
    }

    with session_scope() as s:
        c = s.get(Claim, claim_id)
        c.status, c.stage, c.progress, c.ready_at = "ready", "ready", 100, now()
        c.decision, c.payable_amount, c.total_billed = decision, adj.payable, adj.total_billed
        c.fraud_flags, c.result, c.detail, c.cost_inr = flag_names(flags), result, detail, round(cost, 4)
        c.claim_type = adj.claim_type
        c.review_status, c.final_decision, c.final_payable = "pending", None, None
        s.execute(delete(BillFingerprint).where(BillFingerprint.claim_id == claim_id))
        for b in view.bills:
            s.add(BillFingerprint(claim_id=claim_id, bill_no=b["bill_no"], hospital=b["hospital"],
                                  items_total=b["items_total"], dhash=b.get("dhash")))
        # Two workers can finish out of order: a copy that was ready before this original is looked at again.
        for other in _other_bills(s, claim_id, earlier=False):
            twin = s.get(Claim, other["claim_id"])
            if (twin.status == "ready" and twin.review_status == "pending" and "duplicate_bill" not in (twin.fraud_flags or [])
                    and any(same_bill(b, other) for b in view.bills)):
                enqueue(s, twin.id, "process", priority=1)
        audit.record(s, "system", "auto_decision", claim_id, {
            "decision": decision, "payable_amount": adj.payable, "fraud_flags": flag_names(flags),
            "clauses": adj.clauses_applied, "member_source": member_source, "engine": "rules-v2",
            "rules_version": adj.rules_version, "claim_type": adj.claim_type, "network": network})
        if settings.core_auto_push and decision == "approve":
            enqueue(s, claim_id, "core_push", {"by": "system"}, priority=3)


@handler("process:failed")
def process_failed(claim_id: str, payload: dict | None) -> None:
    with session_scope() as s:
        c = s.get(Claim, claim_id)
        if c:
            c.status, c.stage, c.error = "failed", "failed", (payload or {}).get("error")
            audit.record(s, "system", "processing_failed", claim_id, payload)


@handler("core_push")
def core_push(claim_id: str, payload: dict | None = None) -> None:
    """Push the final decision to the core, booked once: the RequestId is saved before the first send, so
    every retry repeats it and the core returns its first answer."""
    from app.core.service import client
    from app.models import CoreOutbox
    with session_scope() as s:
        c = s.get(Claim, claim_id)
        decision = c.final_decision or c.decision
        amount = c.final_payable if c.final_payable is not None else c.payable_amount
        key = hashlib.sha256(f"{claim_id}|{decision}|{amount}|{c.reviewed_at or c.ready_at}".encode()).hexdigest()[:40]
        ob = s.execute(select(CoreOutbox).where(CoreOutbox.idempotency_key == key)).scalar_one_or_none()
        if ob is None:
            ob = CoreOutbox(claim_id=claim_id, idempotency_key=key, payload={"decision": decision, "payable": amount})
            s.add(ob)
            s.flush()
        if ob.status == "confirmed":
            return
        ob.attempts += 1
        policy = c.policy_number
        reason = "; ".join((c.detail or {}).get("reasons", [])) or "Payable as per policy"
    core = client()
    res = core.submit_decision(claim_id, policy or "", decision, int(amount or 0), reason, key)
    with session_scope() as s:
        ob = s.execute(select(CoreOutbox).where(CoreOutbox.idempotency_key == key)).scalar_one()
        ob.status, ob.core_reference = "sent", res.get("reference")
        c = s.get(Claim, claim_id)
        c.core_status = res.get("status") or "sent"
        audit.record(s, "system", "core_push", claim_id, {"key": key, "reference": res.get("reference"), "decision": decision, "payable": amount})
        enqueue(s, claim_id, "core_reconcile", {"key": key}, delay_s=20, priority=4)


@handler("core_push:failed")
@handler("core_reconcile:failed")
def core_gave_up(claim_id: str, payload: dict | None = None) -> None:
    """All attempts used up. Say so on the claim, so an officer can send it again (same RequestId)."""
    from app.models import CoreOutbox
    with session_scope() as s:
        c = s.get(Claim, claim_id)
        ob = s.execute(select(CoreOutbox).where(CoreOutbox.claim_id == claim_id).order_by(CoreOutbox.id.desc()).limit(1)).scalar_one_or_none()
        if ob and ob.status != "confirmed":
            ob.status, ob.last_error = "failed", (payload or {}).get("error")
        if c:
            c.core_status = "failed"
            audit.record(s, "system", "core_push_failed", claim_id, {"error": (payload or {}).get("error")})


@handler("core_reconcile")
def core_reconcile(claim_id: str, payload: dict | None = None) -> None:
    """Ask the core what it holds and compare it with what we sent.

    The core answers PENDING for a claim it has never seen, so a status alone proves nothing:
    only a reference number does. Without one the job is retried."""
    from app.core.service import client
    from app.models import CoreOutbox
    res = client().claim_status(claim_id)
    if not res.get("reference"):
        raise RuntimeError(f"the core has no decision for {claim_id} yet (status {res.get('status')})")
    with session_scope() as s:
        c = s.get(Claim, claim_id)
        ob = s.execute(select(CoreOutbox).where(CoreOutbox.idempotency_key == (payload or {}).get("key"))).scalar_one_or_none()
        sent = (ob.payload or {}).get("payable") if ob else None
        same = res.get("payable_amount") is None or sent is None or res["payable_amount"] == sent
        same = same and not (ob and ob.core_reference and ob.core_reference != res["reference"])
        if ob:
            ob.status = "confirmed" if same else "mismatch"
        c.core_status = (res.get("status") or "received") if same else "mismatch"
        audit.record(s, "system", "core_reconcile", claim_id, res | {"matches_what_we_sent": same})
