"""Optional LLM access through plain HTTPS (no vendor SDKs).

The LLM is used only where language or vision help: reading pages local OCR
could not, reading or explaining clause wording, and the officer chat.
The model can explain the wording, but it never decides the money.
Every call is metered (tokens, ₹, latency) for G1, and there is a limit per day.

Data residency: choose an endpoint hosted in India (e.g. Gemini on Vertex AI
asia-south1, GPT-5.6 on Amazon Bedrock in Mumbai, Azure OpenAI Central India, or a
self-hosted model) via LLM_PROVIDER / LLM_BASE_URL. With LLM_PROVIDER=none
nothing leaves the server.
"""
from __future__ import annotations

import base64
import json
import re
import threading
import time
from datetime import date

import httpx

from app.config import settings

DEFAULT_MODELS = {"anthropic": "claude-haiku-5-5", "gemini": "gemini-2.5-flash", "openai": "gpt-4o-mini"}


def enabled() -> bool:
    return settings.llm_provider != "none" and bool(settings.llm_api_key or settings.llm_base_url)


_calls: dict[date, int] = {}
_lock = threading.Lock()
_accepted: dict[str, int] = {}          # model → the first request shape it accepted (openai-compatible servers differ)


def _count_call() -> None:
    """A cap on calls per day: a mistake or a curious visitor must not run up a bill."""
    with _lock:
        n = _calls.get(date.today(), 0)
        if n >= settings.llm_max_calls_per_day:
            raise RuntimeError("the daily limit of model calls is reached")
        _calls.clear()
        _calls[date.today()] = n + 1


def _openai_post(http: httpx.Client, model: str, messages: list[dict], max_tokens: int) -> dict:
    """OpenAI, Bedrock, Azure, vLLM and Ollama share one API but not every option. Try the full request
    first; a 400 means an option is unknown there, so try a plainer one, and remember what worked."""
    newest = {"model": model, "messages": messages, "max_completion_tokens": max_tokens + 2000}     # room to think
    shapes = [newest | {"response_format": {"type": "json_object"}, "reasoning_effort": "low"}, newest,
              {"model": model, "messages": messages, "max_tokens": max_tokens, "response_format": {"type": "json_object"}},
              {"model": model, "messages": messages, "max_tokens": max_tokens}]
    order = shapes if re.search(r"gpt-5|gpt-6|\bo\d", model) else shapes[2:] + shapes[:2]
    url, headers = (settings.llm_base_url or "https://api.openai.com/v1") + "/chat/completions", {"Authorization": f"Bearer {settings.llm_api_key}"}
    for i in range(_accepted.get(model, 0), len(order)):
        r = http.post(url, headers=headers, json=order[i])
        if r.status_code != 400 or i == len(order) - 1:
            break
    r.raise_for_status()
    _accepted[model] = i
    return r.json()


def _model() -> str:
    return settings.llm_model or DEFAULT_MODELS.get(settings.llm_provider, "")


def _parse_json(text: str) -> dict | None:
    text = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.M).strip()
    m = re.search(r"\{.*\}", text, re.S)
    try:
        return json.loads(m.group(0) if m else text)
    except (json.JSONDecodeError, AttributeError):
        return None


def chat_json(system: str, prompt: str, images: list[bytes] | None = None, max_tokens: int = 1500) -> tuple[dict | None, dict]:
    """Ask for a JSON object. Returns (parsed or None, usage dict)."""
    _count_call()
    images = images or []
    provider, model = settings.llm_provider, _model()
    t0 = time.perf_counter()
    with httpx.Client(timeout=90) as http:
        if provider == "anthropic":
            content = [{"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                                    "data": base64.b64encode(i).decode()}} for i in images]
            content.append({"type": "text", "text": prompt})
            r = http.post((settings.llm_base_url or "https://api.anthropic.com") + "/v1/messages",
                          headers={"x-api-key": settings.llm_api_key, "anthropic-version": "2023-06-01"},
                          json={"model": model, "max_tokens": max_tokens, "system": system,
                                "messages": [{"role": "user", "content": content}]})
            r.raise_for_status()
            d = r.json()
            text = "".join(b.get("text", "") for b in d.get("content", []))
            tin, tout = d.get("usage", {}).get("input_tokens", 0), d.get("usage", {}).get("output_tokens", 0)
        elif provider == "gemini":
            parts = [{"inline_data": {"mime_type": "image/jpeg", "data": base64.b64encode(i).decode()}} for i in images]
            parts.append({"text": prompt})
            base = settings.llm_base_url or "https://generativelanguage.googleapis.com/v1beta"
            r = http.post(f"{base}/models/{model}:generateContent", params={"key": settings.llm_api_key},
                          json={"systemInstruction": {"parts": [{"text": system}]}, "contents": [{"parts": parts}],
                                "generationConfig": {"responseMimeType": "application/json", "maxOutputTokens": max_tokens}})
            r.raise_for_status()
            d = r.json()
            text = "".join(p.get("text", "") for p in d["candidates"][0]["content"]["parts"])
            um = d.get("usageMetadata", {})
            tin, tout = um.get("promptTokenCount", 0), um.get("candidatesTokenCount", 0)
        else:  # openai-compatible (OpenAI, Bedrock, Azure, vLLM, Ollama...)
            content = [{"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(i).decode()}} for i in images]
            content.append({"type": "text", "text": prompt})
            d = _openai_post(http, model, [{"role": "system", "content": system}, {"role": "user", "content": content}], max_tokens)
            text = d["choices"][0]["message"]["content"] or ""
            tin, tout = d.get("usage", {}).get("prompt_tokens", 0), d.get("usage", {}).get("completion_tokens", 0)
    usd = tin / 1e6 * settings.llm_price_in_usd_per_mtok + tout / 1e6 * settings.llm_price_out_usd_per_mtok
    usage = {"provider": provider, "model": model, "input_tokens": tin, "output_tokens": tout,
             "cost_inr": round(usd * settings.usd_inr, 4), "latency_s": round(time.perf_counter() - t0, 3)}
    return _parse_json(text), usage
