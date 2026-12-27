"""FastAPI app: API routes, the officer workbench (static files), the mock core and the workers."""
from __future__ import annotations

import logging
import os
import threading
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app import pipeline  # noqa: F401  (registers job handlers)
from app.api import claims, eval_hook, metrics
from app.auth import seed_users
from app.config import settings
from app.core import mock_core, service as core
from app.db import SessionLocal, init_db
from app.jobs import WorkerPool
from app.rollout import requeue_outdated

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s: %(message)s")
WEB = Path(__file__).resolve().parent.parent / "web"
pool = WorkerPool(settings.worker_threads)


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    with SessionLocal() as s:
        seed_users(s)
        again = requeue_outdated(s)
        if again:
            logging.getLogger("rollout").info("new rules: %s finished claims queued again: %s", len(again), again[:20])
    if os.getenv("START_WORKERS", "true").lower() == "true":
        pool.start()
    if settings.core_mode == "soap":
        threading.Thread(target=core.check, daemon=True).start()
    if os.getenv("SEED_DEMO", "false").lower() == "true":
        from scripts.seed_demo import seed_in_background
        threading.Thread(target=seed_in_background, daemon=True).start()
    yield
    pool.stop()


app = FastAPI(title="Starr Claims Copilot", version="1.2.0", lifespan=lifespan)
app.include_router(eval_hook.router)
app.include_router(claims.router)
app.include_router(metrics.router)
if settings.core_mode == "mock":
    app.include_router(mock_core.router)


@app.get("/healthz")
def health() -> dict:
    """"ok" says the app is running. "core" says if Starr's core system lets us in: look at both after a deploy."""
    return {"ok": True, "eval_hook": settings.eval_hook_enabled, "core_mode": settings.core_mode, "core": core.status(), "llm": settings.llm_provider,
            "future_date_grace_days": settings.future_date_grace_days}


app.mount("/static", StaticFiles(directory=WEB), name="static")


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(WEB / "index.html")


@app.exception_handler(Exception)
async def unhandled(_, exc: Exception):
    logging.getLogger("api").exception("unhandled error")
    return JSONResponse({"detail": "internal error"}, status_code=500)
