"""Tables. JSON columns hold the extraction / adjudication documents shown in the workbench."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from threading import Lock

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Integer, LargeBinary, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


_clock, _last = Lock(), datetime.min.replace(tzinfo=timezone.utc)


def now() -> datetime:
    """The time, but never the same time twice. The Windows clock can stand still for 16 ms, and of two claims
    with one arrival time nobody could say which bill came first."""
    global _last
    with _clock:
        t = datetime.now(timezone.utc)
        if timedelta(0) <= _last - t < timedelta(seconds=1):
            t = _last + timedelta(microseconds=1)
        _last = t
        return t


class Claim(Base):
    __tablename__ = "claims"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)          # claim_id
    policy_number: Mapped[str | None] = mapped_column(String(32), index=True)
    network: Mapped[bool | None] = mapped_column(Boolean, nullable=True)       # as stated; None = nobody said
    claim_type: Mapped[str] = mapped_column(String(32), default="inpatient")   # inpatient | daycare, set by the pipeline
    source: Mapped[str] = mapped_column(String(16), default="upload")       # eval | upload | seed
    status: Mapped[str] = mapped_column(String(16), default="queued", index=True)  # queued|processing|ready|failed
    stage: Mapped[str] = mapped_column(String(32), default="queued")
    progress: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    files_digest: Mapped[str | None] = mapped_column(String(64))
    decision: Mapped[str | None] = mapped_column(String(16), index=True)    # automated decision
    payable_amount: Mapped[int | None] = mapped_column(Integer)
    total_billed: Mapped[int | None] = mapped_column(Integer)
    fraud_flags: Mapped[list | None] = mapped_column(JSON)
    result: Mapped[dict | None] = mapped_column(JSON)                       # test-hook result shape
    detail: Mapped[dict | None] = mapped_column(JSON)                       # everything the workbench shows
    review_status: Mapped[str] = mapped_column(String(16), default="pending", index=True)  # pending|approved|overridden
    final_decision: Mapped[str | None] = mapped_column(String(16))
    final_payable: Mapped[int | None] = mapped_column(Integer)
    reviewed_by: Mapped[str | None] = mapped_column(String(64))
    core_status: Mapped[str | None] = mapped_column(String(32))
    cost_inr: Mapped[float] = mapped_column(Float, default=0.0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, index=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ready_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, onupdate=now)


class ClaimFile(Base):
    __tablename__ = "claim_files"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    claim_id: Mapped[str] = mapped_column(ForeignKey("claims.id", ondelete="CASCADE"), index=True)
    position: Mapped[int] = mapped_column(Integer)
    filename: Mapped[str] = mapped_column(String(255))
    url: Mapped[str | None] = mapped_column(Text)
    sha256: Mapped[str | None] = mapped_column(String(64))
    size: Mapped[int | None] = mapped_column(Integer)
    content: Mapped[bytes | None] = mapped_column(LargeBinary)


class PageAsset(Base):
    __tablename__ = "page_assets"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    claim_id: Mapped[str] = mapped_column(ForeignKey("claims.id", ondelete="CASCADE"), index=True)
    file_index: Mapped[int] = mapped_column(Integer)
    page_index: Mapped[int] = mapped_column(Integer)
    doc_type: Mapped[str] = mapped_column(String(16))
    jpeg: Mapped[bytes] = mapped_column(LargeBinary)
    width: Mapped[int] = mapped_column(Integer)
    height: Mapped[int] = mapped_column(Integer)
    ocr_text: Mapped[str | None] = mapped_column(Text)


class Job(Base):
    __tablename__ = "jobs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    claim_id: Mapped[str] = mapped_column(String(64), index=True)
    kind: Mapped[str] = mapped_column(String(32), default="process")      # process | core_push | core_reconcile
    priority: Mapped[int] = mapped_column(Integer, default=5, index=True)  # 0 = test hook first, 9 = demo seed last
    status: Mapped[str] = mapped_column(String(16), default="queued", index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=4)
    run_after: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, index=True)
    locked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(Text)
    payload: Mapped[dict | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class BillFingerprint(Base):
    """One row per distinct bill we have seen: lets us spot the same bill on another claim."""
    __tablename__ = "bill_fingerprints"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    claim_id: Mapped[str] = mapped_column(String(64), index=True)
    bill_no: Mapped[str | None] = mapped_column(String(64), index=True)
    hospital: Mapped[str | None] = mapped_column(String(255))
    items_total: Mapped[float | None] = mapped_column(Float)
    dhash: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Hospital(Base):
    """Network status somebody stated for a hospital: used when a claim arrives without one (CR-2)."""
    __tablename__ = "hospitals"
    name_key: Mapped[str] = mapped_column(String(200), primary_key=True)
    name: Mapped[str] = mapped_column(String(255))
    network: Mapped[bool] = mapped_column(Boolean)
    source: Mapped[str] = mapped_column(String(64))                        # 'claim' or the officer who set it
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, onupdate=now)


class AuditEvent(Base):
    """Append-only, hash-chained log of every automated and human decision (G2)."""
    __tablename__ = "audit_events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, index=True)
    actor: Mapped[str] = mapped_column(String(64))
    action: Mapped[str] = mapped_column(String(64))
    claim_id: Mapped[str | None] = mapped_column(String(64), index=True)
    payload: Mapped[dict | None] = mapped_column(JSON)
    prev_hash: Mapped[str] = mapped_column(String(64))
    hash: Mapped[str] = mapped_column(String(64))


class CoreOutbox(Base):
    """Decisions to push to the core system, with an idempotency key (M6)."""
    __tablename__ = "core_outbox"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    claim_id: Mapped[str] = mapped_column(String(64), index=True)
    idempotency_key: Mapped[str] = mapped_column(String(64), unique=True)
    payload: Mapped[dict] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(16), default="pending")    # pending|sent|confirmed|mismatch|failed
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    core_reference: Mapped[str | None] = mapped_column(String(128))
    last_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, onupdate=now)


class User(Base):
    __tablename__ = "users"
    username: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(128))
    role: Mapped[str] = mapped_column(String(16))        # officer | supervisor
    password_hash: Mapped[str] = mapped_column(String(256))


class LlmUsage(Base):
    __tablename__ = "llm_usage"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    claim_id: Mapped[str | None] = mapped_column(String(64), index=True)
    step: Mapped[str] = mapped_column(String(32))
    provider: Mapped[str] = mapped_column(String(32))
    model: Mapped[str] = mapped_column(String(64))
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cost_inr: Mapped[float] = mapped_column(Float, default=0.0)
    latency_s: Mapped[float] = mapped_column(Float, default=0.0)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
