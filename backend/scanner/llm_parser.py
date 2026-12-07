"""Optional cached LLM fallback parser for low-confidence PT filenames."""

from __future__ import annotations

import json
import re

import httpx
from pydantic import BaseModel

from backend.core.config import AppConfig
from backend.core.db import Database
from backend.scanner.models import DiscoveredUnit, ParsedMedia


class LLMParseResult(BaseModel):
    """Strict JSON schema expected from LLM filename extraction."""

    artists: list[str] = []
    title: str
    year: int | None = None
    version_tag: str | None = None


def is_gemini_native(provider: str, base_url: str) -> bool:
    """Return True when LLM calls should use Google Gemini's native x-goog-api-key protocol."""
    low_url = base_url.strip().lower()
    return provider == "gemini" or (
        "generativelanguage.googleapis.com" in low_url and "/openai" not in low_url
    )


def _extract_json_block(raw: str) -> dict:
    txt = raw.strip()
    m = re.search(r"\{.*\}", txt, re.DOTALL)
    if m:
        txt = m.group(0)
    return json.loads(txt)


async def _call_openai_compatible(prompt: str, config: AppConfig) -> LLMParseResult:
    base = config.llm.base_url.rstrip("/")
    url = f"{base}/chat/completions"
    headers = {"Authorization": f"Bearer {config.llm.api_key}", "Content-Type": "application/json"}
    payload = {
        "model": config.llm.model,
        "temperature": 0.0,
        "response_format": {"type": "json_object"},
        "messages": [
            {
                "role": "system",
                "content": (
                    "Extract media metadata from filename. Return ONLY JSON with keys: "
                    "artists (array of strings), title (string), year (integer or null), "
                    "version_tag (string or null)."
                ),
            },
            {"role": "user", "content": prompt},
        ],
    }
    async with httpx.AsyncClient(proxy=config.proxy_url or None, timeout=30.0) as client:
        resp = await client.post(url, headers=headers, json=payload)
        resp.raise_for_status()
        data = resp.json()
    content = data["choices"][0]["message"]["content"]
    return LLMParseResult.model_validate(_extract_json_block(content))


async def _call_gemini(prompt: str, config: AppConfig) -> LLMParseResult:
    base = (config.llm.base_url or "https://generativelanguage.googleapis.com/v1beta").strip().rstrip("/")
    if base.lower().endswith("/openai"):
        base = base[:-7]
    model = (config.llm.model or "gemini-2.5-flash").strip().removeprefix("models/")
    url = f"{base}/models/{model}:generateContent"
    headers = {"x-goog-api-key": config.llm.api_key, "Content-Type": "application/json"}
    payload = {
        "contents": [
            {
                "parts": [
                    {
                        "text": (
                            "Extract media metadata as JSON with keys artists (list[str]), title (str), "
                            f"year (int|null), version_tag (str|null).\n{prompt}"
                        )
                    }
                ]
            }
        ],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0.0},
    }
    async with httpx.AsyncClient(proxy=config.proxy_url or None, timeout=30.0) as client:
        resp = await client.post(url, headers=headers, json=payload)
        resp.raise_for_status()
        data = resp.json()
    content = data["candidates"][0]["content"]["parts"][0]["text"]
    return LLMParseResult.model_validate(_extract_json_block(content))


async def parse_with_llm_fallback(
    unit: DiscoveredUnit,
    parsed: ParsedMedia,
    config: AppConfig,
    db: Database,
) -> ParsedMedia:
    """Invoke cached LLM extraction only when enabled and rule confidence < 0.70."""
    if not config.llm.enabled or not config.llm.api_key:
        return parsed
    if parsed.confidence >= 0.70 and (parsed.artists or unit.category.value == "bd"):
        return parsed

    cache_key = (
        f"llm:{config.llm.provider}:{unit.category.value}:{unit.parent_dir_name}/{unit.source_path.name}"
    )
    cached = db.get_cache(cache_key, ignore_expiry=True)
    result: LLMParseResult | None = None

    if cached is not None and isinstance(cached.response_json, dict):
        result = LLMParseResult.model_validate(cached.response_json)
    else:
        prompt = (
            f"Category: {unit.category.value}\n"
            f"Parent folder: {unit.parent_dir_name}\n"
            f"Filename: {unit.source_path.name}\n"
            f"Duration sec: {unit.probe.duration_sec if unit.probe else 'unknown'}"
        )
        try:
            if is_gemini_native(config.llm.provider, config.llm.base_url):
                result = await _call_gemini(prompt, config)
            else:
                result = await _call_openai_compatible(prompt, config)
            db.set_cache(cache_key, f"llm:{config.llm.provider}", prompt, result.model_dump(), ttl_days=None)
        except Exception:
            return parsed

    if result is None:
        return parsed

    artists = result.artists or parsed.artists
    title = result.title.strip() or parsed.title
    year = result.year if result.year is not None else parsed.year
    version_tag = result.version_tag or parsed.version_tag
    clean_query = f"{' '.join(artists)} {title}".strip() if artists else title
    return parsed.model_copy(
        update={
            "artists": artists,
            "title": title,
            "year": year,
            "version_tag": version_tag,
            "clean_query": clean_query,
            "confidence": max(parsed.confidence, 0.75),
            "used_llm": True,
            "parse_reasons": [*parsed.parse_reasons, "llm_fallback"],
        }
    )
