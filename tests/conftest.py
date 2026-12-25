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
