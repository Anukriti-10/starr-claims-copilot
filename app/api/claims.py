"""Officer workbench API (M5): queue, claim view, source pages, review and override."""
from __future__ import annotations

import hashlib
import re
import secrets
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, File, Form, HTTPException, Response, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import audit
from app.auth import COOKIE, TTL_S, check_password, current_user, db, make_token
from app.jobs import enqueue
from app.llm import assist, client as llm
from app.models import AuditEvent, Claim, ClaimFile, LlmUsage, PageAsset, User
from app.policy import catalog

router = APIRouter(prefix="/api")


class Login(BaseModel):
    username: str
    password: str


@router.post("/auth/login")
def login(body: Login, response: Response, s: Session = Depends(db)) -> dict:
    u = s.get(User, body.username)
    if u is None or not check_password(body.password, u.password_hash):
        raise HTTPException(401, "wrong username or password")
    token = make_token(u.username)
    response.set_cookie(COOKIE, token, httponly=True, samesite="lax", max_age=TTL_S, secure=False)
    audit.record(s, u.username, "login", None, None)
    s.commit()
    return {"username": u.username, "name": u.name, "role": u.role, "token": token}


@router.post("/auth/logout")
def logout(response: Response) -> dict:
    response.delete_cookie(COOKIE)
    return {"ok": True}


@router.get("/auth/me")
def me(user: User = Depends(current_user)) -> dict:
    return {"username": user.username, "name": user.name, "role": user.role}


def _priority(c: Claim) -> int:
    if c.status != "ready":
        return 9
    return {"query": 0, "partial": 2, "reject": 1, "approve": 3}.get(c.decision or "", 5)


@router.get("/claims")
def queue(status: str | None = None, decision: str | None = None, review: str | None = None, q: str | None = None,
          user: User = Depends(current_user), s: Session = Depends(db)) -> dict:
    stmt = select(Claim)
    if status:
        stmt = stmt.where(Claim.status == status)
    if decision:
        stmt = stmt.where(Claim.decision == decision)
    if review:
        stmt = stmt.where(Claim.review_status == review)
    rows = s.execute(stmt.order_by(Claim.created_at)).scalars().all()
    if q:
        ql = q.lower()
        rows = [c for c in rows if ql in c.id.lower() or ql in (c.policy_number or "").lower()
                or ql in str(((c.result or {}).get("fields") or {}).get("patient_name") or "").lower()]
    rows.sort(key=lambda c: (c.review_status != "pending", _priority(c), c.created_at))
    return {"claims": [{
        "claim_id": c.id, "policy_number": c.policy_number, "status": c.status, "stage": c.stage, "progress": c.progress,
        "decision": c.decision, "payable_amount": c.payable_amount, "total_billed": c.total_billed,
        "fraud_flags": c.fraud_flags or [], "review_status": c.review_status, "final_decision": c.final_decision,
        "patient_name": ((c.result or {}).get("fields") or {}).get("patient_name"),
        "diagnosis": ((c.result or {}).get("fields") or {}).get("diagnosis"),
        "plan": (c.detail or {}).get("plan_name"), "source": c.source,
        "created_at": c.created_at.isoformat(), "ready_at": c.ready_at.isoformat() if c.ready_at else None,
    } for c in rows]}


@router.get("/claims/{claim_id}")
def claim_view(claim_id: str, user: User = Depends(current_user), s: Session = Depends(db)) -> dict:
    c = s.get(Claim, claim_id)
    if c is None:
        raise HTTPException(404, "unknown claim")
    files = s.execute(select(ClaimFile.position, ClaimFile.filename).where(ClaimFile.claim_id == claim_id).order_by(ClaimFile.position)).all()
    pages = s.execute(select(PageAsset.file_index, PageAsset.page_index, PageAsset.doc_type, PageAsset.width, PageAsset.height)
                      .where(PageAsset.claim_id == claim_id).order_by(PageAsset.file_index, PageAsset.page_index)).all()
    events = s.execute(select(AuditEvent).where(AuditEvent.claim_id == claim_id).order_by(AuditEvent.id)).scalars().all()
    usage = s.execute(select(func.coalesce(func.sum(LlmUsage.cost_inr), 0.0), func.count(LlmUsage.id))
                      .where(LlmUsage.claim_id == claim_id)).one()
    return {
        "claim_id": c.id, "policy_number": c.policy_number, "status": c.status, "stage": c.stage, "progress": c.progress,
        "error": c.error, "decision": c.decision, "payable_amount": c.payable_amount, "total_billed": c.total_billed,
        "fraud_flags": c.fraud_flags or [], "result": c.result, "detail": c.detail, "source": c.source,
        "review_status": c.review_status, "final_decision": c.final_decision, "final_payable": c.final_payable,
        "reviewed_by": c.reviewed_by, "core_status": c.core_status, "network": c.network, "claim_type": c.claim_type,
        "files": [{"position": f.position, "filename": f.filename} for f in files],
        "pages": [{"file_index": p.file_index, "page_index": p.page_index, "doc_type": p.doc_type, "width": p.width, "height": p.height} for p in pages],
        "audit": [{"ts": e.ts.isoformat(), "actor": e.actor, "action": e.action, "payload": e.payload, "hash": e.hash[:12]} for e in events],
        "llm": {"cost_inr": round(usage[0], 4), "calls": usage[1]},
        "created_at": c.created_at.isoformat(), "ready_at": c.ready_at.isoformat() if c.ready_at else None,
    }


@router.get("/claims/{claim_id}/pages/{file_index}/{page_index}.jpg")
def page_image(claim_id: str, file_index: int, page_index: int, user: User = Depends(current_user), s: Session = Depends(db)) -> Response:
    p = s.execute(select(PageAsset).where(PageAsset.claim_id == claim_id, PageAsset.file_index == file_index,
                                          PageAsset.page_index == page_index)).scalar_one_or_none()
    if p is None:
        raise HTTPException(404, "no such page")
    return Response(p.jpeg, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600"})


class Review(BaseModel):
    action: str = Field(pattern="^(approve|override)$")
    decision: str | None = Field(default=None, pattern="^(approve|partial|reject|query)$")
    payable_amount: int | None = Field(default=None, ge=0)
    reason: str = ""


@router.post("/claims/{claim_id}/review")
def review(claim_id: str, body: Review, user: User = Depends(current_user), s: Session = Depends(db)) -> dict:
    c = s.get(Claim, claim_id)
    if c is None or c.status != "ready":
        raise HTTPException(409, "claim is not ready for review")
    if body.action == "override":
        if not body.reason.strip() or len(body.reason.strip()) < 10:
            raise HTTPException(422, "an override needs a reason (at least 10 characters)")
        if body.decision is None or body.payable_amount is None:
            raise HTTPException(422, "an override needs the new decision and payable amount")
        if body.decision in ("approve", "partial") and c.total_billed and body.payable_amount > c.total_billed:
            raise HTTPException(422, "payable cannot exceed the amount billed")
        c.final_decision, c.final_payable, c.review_status = body.decision, body.payable_amount, "overridden"
    else:
        if c.decision == "query" and not body.reason.strip():
            raise HTTPException(422, "approving a queried claim needs a note")
        c.final_decision, c.final_payable, c.review_status = c.decision, c.payable_amount, "approved"
    c.reviewed_by, c.reviewed_at = user.username, datetime.now(timezone.utc)
    audit.record(s, user.username, f"officer_{body.action}", claim_id, {
        "automated": {"decision": c.decision, "payable_amount": c.payable_amount},
        "final": {"decision": c.final_decision, "payable_amount": c.final_payable}, "reason": body.reason.strip()})
    if c.final_decision in ("approve", "partial", "reject"):
        enqueue(s, claim_id, "core_push", {"by": user.username}, priority=2)
    s.commit()
    return {"ok": True, "final_decision": c.final_decision, "final_payable": c.final_payable}


@router.post("/claims/{claim_id}/reprocess")
def reprocess(claim_id: str, user: User = Depends(current_user), s: Session = Depends(db)) -> dict:
    c = s.get(Claim, claim_id)
    if c is None:
        raise HTTPException(404, "unknown claim")
    c.status, c.stage, c.progress = "queued", "queued", 0
    enqueue(s, claim_id, "process", priority=1)
    audit.record(s, user.username, "reprocess_requested", claim_id, None)
    s.commit()
    return {"ok": True}


@router.post("/claims")
async def upload(policy_number: str = Form(...), network: bool = Form(True), files: list[UploadFile] = File(...),
                 user: User = Depends(current_user), s: Session = Depends(db)) -> dict:
    if not re.fullmatch(r"[A-Z]{3}\d{7}", policy_number.strip().upper()):
        raise HTTPException(422, "policy number looks wrong (expected e.g. STH2400074)")
    claim_id = "UP" + datetime.now(timezone.utc).strftime("%y%m%d") + secrets.token_hex(3).upper()
    c = Claim(id=claim_id, policy_number=policy_number.strip().upper(), network=network, source="upload")
    s.add(c)
    s.flush()
    for i, f in enumerate(files):
        data = await f.read()
        if len(data) > 25 * 1024 * 1024:
            raise HTTPException(413, f"{f.filename} is larger than 25 MB")
        s.add(ClaimFile(claim_id=claim_id, position=i, filename=f.filename or f"file{i}", content=data,
                        size=len(data), sha256=hashlib.sha256(data).hexdigest()))
    enqueue(s, claim_id, "process", priority=1)
    audit.record(s, user.username, "claim_uploaded", claim_id, {"files": len(files)})
    s.commit()
    return {"claim_id": claim_id}


class Question(BaseModel):
    question: str = Field(min_length=3, max_length=500)


@router.post("/claims/{claim_id}/chat")
def chat(claim_id: str, body: Question, user: User = Depends(current_user), s: Session = Depends(db)) -> dict:
    """Bonus: officer chat grounded on this claim's documents only."""
    pages = [{"file_index": p.file_index, "page_index": p.page_index, "doc_type": p.doc_type, "text": p.ocr_text or ""}
             for p in s.execute(select(PageAsset).where(PageAsset.claim_id == claim_id)).scalars()]
    if not pages:
        raise HTTPException(404, "no documents for this claim")
    if llm.enabled():
        data, usage = assist.answer_question(body.question, pages)
        if usage:
            s.add(LlmUsage(claim_id=claim_id, step="chat", **{k: usage[k] for k in ("provider", "model", "input_tokens", "output_tokens", "cost_inr", "latency_s")}))
        audit.record(s, user.username, "chat", claim_id, {"question": body.question})
        s.commit()
        return {"answer": (data or {}).get("answer", "No answer."), "citations": (data or {}).get("citations", []), "mode": "llm"}
    # without an LLM: return the lines that best match the question words, with their page
    words = {w for w in re.findall(r"[a-z]{3,}", body.question.lower())} - {"what", "the", "was", "which", "how", "does", "this", "that", "for", "and"}
    hits = []
    for p in pages:
        for line in p["text"].splitlines():
            score = sum(1 for w in words if w in line.lower())
            if score:
                hits.append((score, line.strip(), f"file {p['file_index'] + 1} page {p['page_index'] + 1}"))
    hits.sort(key=lambda h: -h[0])
    return {"answer": "\n".join(f"{h[1]}  [{h[2]}]" for h in hits[:6]) or "Not in the documents.",
            "citations": [h[2] for h in hits[:6]], "mode": "keyword"}


@router.get("/policies")
def policies(user: User = Depends(current_user)) -> dict:
    data = catalog.load()
    return {k: {"name": v["name"], "clauses": v["clauses"], "document": v["wording_file"]} for k, v in data["plans"].items()}
