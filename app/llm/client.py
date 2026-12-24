"""Optional LLM access through plain HTTPS (no vendor SDKs).

The LLM is used only where language or vision help: reading pages local OCR
could not, suggesting a category for an unknown bill line, and the officer chat.
It never computes money. Every call is metered (tokens, ₹, latency) for G1.

Data residency: choose an endpoint hosted in India (e.g. Gemini on Vertex AI
asia-south1, Claude on Bedrock ap-south-1, Azure OpenAI Central India, or a
self-hosted model) via LLM_PROVIDER / LLM_BASE_URL. With LLM_PROVIDER=none
nothing leaves the server.
"""
from __future__ import annotations

import base64
import json
import re
import time

import httpx

from app.config import settings

DEFAULT_MODELS = {"anthropic": "claude-haiku-5-5", "gemini": "gemini-2.5-flash", "openai": "gpt-4o-mini"}


def enabled() -> bool:
    return settings.llm_provider != "none" and bool(settings.llm_api_key or settings.llm_base_url)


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
        else:  # openai-compatible (OpenAI, Azure, vLLM, Ollama...)
            content = [{"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(i).decode()}} for i in images]
            content.append({"type": "text", "text": prompt})
            r = http.post((settings.llm_base_url or "https://api.openai.com/v1") + "/chat/completions",
                          headers={"Authorization": f"Bearer {settings.llm_api_key}"},
                          json={"model": model, "max_tokens": max_tokens, "response_format": {"type": "json_object"},
                                "messages": [{"role": "system", "content": system}, {"role": "user", "content": content}]})
            r.raise_for_status()
            d = r.json()
            text = d["choices"][0]["message"]["content"]
            tin, tout = d.get("usage", {}).get("prompt_tokens", 0), d.get("usage", {}).get("completion_tokens", 0)
    usd = tin / 1e6 * settings.llm_price_in_usd_per_mtok + tout / 1e6 * settings.llm_price_out_usd_per_mtok
    usage = {"provider": provider, "model": model, "input_tokens": tin, "output_tokens": tout,
             "cost_inr": round(usd * settings.usd_inr, 4), "latency_s": round(time.perf_counter() - t0, 3)}
    return _parse_json(text), usage
