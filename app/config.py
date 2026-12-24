"""All settings come from environment variables (see .env.example). No secrets in code."""
from __future__ import annotations

import os
import secrets
from dataclasses import dataclass, field


def _bool(name: str, default: bool = False) -> bool:
    return os.getenv(name, str(default)).strip().lower() in ("1", "true", "yes", "on")


@dataclass
class Settings:
    database_url: str = field(default_factory=lambda: os.getenv("DATABASE_URL", "sqlite:///./data/starr.db"))
    secret_key: str = field(default_factory=lambda: os.getenv("SECRET_KEY") or secrets.token_hex(32))
    public_base_url: str = field(default_factory=lambda: os.getenv("PUBLIC_BASE_URL", "").rstrip("/"))
    eval_hook_enabled: bool = field(default_factory=lambda: _bool("EVAL_HOOK_ENABLED"))
    worker_threads: int = field(default_factory=lambda: int(os.getenv("WORKER_THREADS", "2")))
    max_file_mb: int = field(default_factory=lambda: int(os.getenv("MAX_FILE_MB", "25")))
    allow_private_urls: bool = field(default_factory=lambda: _bool("ALLOW_PRIVATE_URLS"))
    # core system (SOAP). mode: soap | mock | documents
    core_mode: str = field(default_factory=lambda: os.getenv("CORE_MODE", "mock"))
    core_url: str = field(default_factory=lambda: os.getenv("CORE_URL", "https://d1zpa9eaxy19y4.cloudfront.net/core"))
    core_username: str = field(default_factory=lambda: os.getenv("CORE_USERNAME", "sandbox"))
    core_password: str = field(default_factory=lambda: os.getenv("CORE_PASSWORD", ""))
    core_timeout_s: float = field(default_factory=lambda: float(os.getenv("CORE_TIMEOUT_S", "15")))
    core_auto_push: bool = field(default_factory=lambda: _bool("CORE_AUTO_PUSH"))
    mock_core_latency: str = field(default_factory=lambda: os.getenv("MOCK_CORE_LATENCY", "0.05-0.2"))
    # LLM (optional). provider: none | anthropic | gemini | openai
    llm_provider: str = field(default_factory=lambda: os.getenv("LLM_PROVIDER", "none"))
    llm_model: str = field(default_factory=lambda: os.getenv("LLM_MODEL", ""))
    llm_api_key: str = field(default_factory=lambda: os.getenv("LLM_API_KEY", ""))
    llm_base_url: str = field(default_factory=lambda: os.getenv("LLM_BASE_URL", ""))
    llm_price_in_usd_per_mtok: float = field(default_factory=lambda: float(os.getenv("LLM_PRICE_IN_USD_PER_MTOK", "1.0")))
    llm_price_out_usd_per_mtok: float = field(default_factory=lambda: float(os.getenv("LLM_PRICE_OUT_USD_PER_MTOK", "5.0")))
    usd_inr: float = field(default_factory=lambda: float(os.getenv("USD_INR", "85")))
    # demo logins (README lists them). Override in production.
    officer_password: str = field(default_factory=lambda: os.getenv("OFFICER_PASSWORD", "officer-demo-2026"))
    supervisor_password: str = field(default_factory=lambda: os.getenv("SUPERVISOR_PASSWORD", "supervisor-demo-2026"))


settings = Settings()
