"""A small job queue stored in the database, run by worker threads.

Why not Celery/Redis: one container is easier to deploy and keep up until 31 Jan,
and the database already survives restarts. Jobs are claimed with an atomic
UPDATE, retried with exponential backoff, and a job stuck 'running' after a crash
is picked up again. For 40,000 claims a month (~1 per minute) this is plenty;
the swap to SQS or Celery is one class (see ARCHITECTURE.md).
"""
from __future__ import annotations

import logging
import random
import threading
import time
import traceback
from datetime import timedelta
from typing import Callable

from sqlalchemy import select, update

from app.db import session_scope
from app.models import Job, now

log = logging.getLogger("jobs")
HANDLERS: dict[str, Callable[[str, dict | None], None]] = {}
STALE_AFTER = timedelta(minutes=10)


def handler(kind: str):
    def wrap(fn):
        HANDLERS[kind] = fn
        return fn
    return wrap


def enqueue(s, claim_id: str, kind: str = "process", payload: dict | None = None, delay_s: float = 0,
            max_attempts: int = 4, priority: int = 5) -> Job:
    job = Job(claim_id=claim_id, kind=kind, payload=payload, run_after=now() + timedelta(seconds=delay_s),
              max_attempts=max_attempts, priority=priority)
    s.add(job)
    s.flush()
    return job


def _claim_next() -> Job | None:
    with session_scope() as s:
        # recover jobs whose worker died mid-run
        s.execute(update(Job).where(Job.status == "running", Job.locked_at < now() - STALE_AFTER)
                  .values(status="queued", locked_at=None))
        candidate = s.execute(select(Job).where(Job.status == "queued", Job.run_after <= now())
                              .order_by(Job.priority, Job.run_after, Job.id).limit(1)).scalar_one_or_none()
        if candidate is None:
            return None
        res = s.execute(update(Job).where(Job.id == candidate.id, Job.status == "queued")
                        .values(status="running", locked_at=now(), attempts=Job.attempts + 1))
        if res.rowcount != 1:      # another worker took it first
            return None
        return s.get(Job, candidate.id)


def run_one() -> bool:
    job = _claim_next()
    if job is None:
        return False
    fn = HANDLERS.get(job.kind)
    try:
        if fn is None:
            raise RuntimeError(f"no handler for {job.kind}")
        fn(job.claim_id, job.payload)
        with session_scope() as s:
            s.execute(update(Job).where(Job.id == job.id).values(status="done", last_error=None))
    except Exception as exc:  # retry with backoff, then give up
        err = f"{type(exc).__name__}: {exc}"
        log.warning("job %s (%s %s) failed attempt %s: %s", job.id, job.kind, job.claim_id, job.attempts, err)
        gave_up = job.attempts >= job.max_attempts
        with session_scope() as s:
            if gave_up:
                s.execute(update(Job).where(Job.id == job.id).values(status="failed", last_error=err + "\n" + traceback.format_exc()[-2000:]))
            else:
                backoff = min(300, 2 ** job.attempts * 5) + random.uniform(0, 3)
                s.execute(update(Job).where(Job.id == job.id).values(status="queued", last_error=err,
                                                                   run_after=now() + timedelta(seconds=backoff)))
        on_fail = HANDLERS.get(job.kind + ":failed") if gave_up else None
        if on_fail:      # after the commit above: the handler writes in its own session and would wait on our lock
            on_fail(job.claim_id, {**(job.payload or {}), "error": err})
    return True


class WorkerPool:
    def __init__(self, threads: int):
        self.threads = threads
        self._stop = threading.Event()
        self._workers: list[threading.Thread] = []

    def start(self) -> None:
        for i in range(self.threads):
            t = threading.Thread(target=self._loop, name=f"worker-{i}", daemon=True)
            t.start()
            self._workers.append(t)

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                if not run_one():
                    self._stop.wait(0.5)
            except Exception:   # never let a worker thread die
                log.exception("worker loop error")
                time.sleep(2)
