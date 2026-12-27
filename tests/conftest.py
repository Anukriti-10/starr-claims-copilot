import os, sys, tempfile
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
_tmp = tempfile.mkdtemp()
os.environ.setdefault("DATABASE_URL", f"sqlite:///{_tmp}/test.db")
os.environ.setdefault("SECRET_KEY", "test-secret")
os.environ.setdefault("EVAL_HOOK_ENABLED", "true")
os.environ["CORE_MODE"] = "mock"
os.environ.setdefault("START_WORKERS", "false")
os.environ.setdefault("MOCK_CORE_LATENCY", "0-0.01")
# a developer's .env must not leak into the tests (real core, real model, 45 MB demo download)
os.environ["LLM_PROVIDER"] = "none"
os.environ["SEED_DEMO"] = "false"
os.environ["CORE_AUTO_PUSH"] = "false"
os.environ["FUTURE_DATE_GRACE_DAYS"] = "1"

import pytest


@pytest.fixture(autouse=True)
def every_test_starts_without_claims():
    """All tests share one database. A claim left behind would make the next test's bill a real duplicate."""
    from app.db import Base, engine, init_db
    init_db()
    with engine.begin() as db:
        for table in reversed(Base.metadata.sorted_tables):
            if table.name != "users":
                db.execute(table.delete())
