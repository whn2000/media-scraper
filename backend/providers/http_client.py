"""Proxy-aware, rate-limited, retrying, and SQLite-cached HTTP client."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Mapping
from typing import Any

import httpx

from backend.core.db import Database

DEFAULT_MIN_INTERVALS: dict[str, float] = {
    "tmdb": 0.25,
    "itunes": 0.50,
    "musicbrainz": 1.05,
    "vgmdb": 1.00,
    "imvdb": 0.50,
    "netease": 0.40,
    "lrclib": 0.30,
    "deezer": 0.30,
    "wikidata": 0.40,
}

_RETRY_STATUSES = {429, 502, 503, 504}


class ProviderHttpClient:
    """Shared async HTTP transport with per-provider throttling, retry, proxy, and cache."""

    def __init__(
        self,
        db: Database | None = None,
        *,
        proxy_url: str | None = None,
        cache_ttl_days: int = 30,
        min_intervals: Mapping[str, float] | None = None,
        timeout: float = 12.0,
        user_agent: str = "media-scraper/1.0 (+https://github.com/local/media-scraper)",
    ) -> None:
        self.db = db
        self.proxy_url = proxy_url or None
        self.cache_ttl_days = cache_ttl_days
        self.user_agent = user_agent
        self.min_intervals = dict(DEFAULT_MIN_INTERVALS)
        if min_intervals:
            self.min_intervals.update(min_intervals)
        self._last_request_at: dict[str, float] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._client = httpx.AsyncClient(
            proxy=self.proxy_url,
            timeout=timeout,
            headers={"User-Agent": self.user_agent},
            follow_redirects=True,
        )

    async def __aenter__(self) -> ProviderHttpClient:
        return self

    async def __aexit__(self, *args: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _throttle(self, provider: str) -> None:
        lock = self._locks.setdefault(provider, asyncio.Lock())
        min_gap = self.min_intervals.get(provider, 0.25)
        async with lock:
            now = time.monotonic()
            last = self._last_request_at.get(provider)
            if last is not None and min_gap > 0:
                wait = min_gap - (now - last)
                if wait > 0:
                    await asyncio.sleep(wait)
            self._last_request_at[provider] = time.monotonic()

    async def _request(
        self,
        provider: str,
        method: str,
        url: str,
        *,
        params: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> httpx.Response:
        merged_headers = {"User-Agent": self.user_agent}
        if headers:
            merged_headers.update(headers)

        last_exc: Exception | None = None
        for attempt in range(3):
            await self._throttle(provider)
            try:
                resp = await self._client.request(method, url, params=params, headers=merged_headers)
                if resp.status_code in _RETRY_STATUSES and attempt < 2:
                    retry_after = resp.headers.get("Retry-After")
                    delay = (
                        float(retry_after) if retry_after and retry_after.isdigit() else 0.25 * (2**attempt)
                    )
                    await asyncio.sleep(min(delay, 2.0))
                    continue
                resp.raise_for_status()
                return resp
            except (httpx.TransportError, httpx.HTTPStatusError) as exc:
                last_exc = exc
                if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code not in _RETRY_STATUSES:
                    raise
                if attempt < 2:
                    await asyncio.sleep(0.2 * (2**attempt))
                    continue
                raise
        assert last_exc is not None
        raise last_exc

    async def get_json(
        self,
        provider: str,
        url: str,
        *,
        params: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
        cache_key: str | None = None,
        bypass_cache: bool = False,
    ) -> Any:
        """Perform a cached/throttled JSON GET request."""
        if self.db is not None and cache_key and not bypass_cache:
            cached = self.db.get_cache(cache_key)
            if cached is not None:
                return cached.response_json

        resp = await self._request(provider, "GET", url, params=params, headers=headers)
        data = resp.json()
        if self.db is not None and cache_key:
            self.db.set_cache(cache_key, provider, url, data, ttl_days=self.cache_ttl_days)
        return data

    async def get_text(
        self,
        provider: str,
        url: str,
        *,
        params: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> str:
        """Perform a throttled text GET request."""
        resp = await self._request(provider, "GET", url, params=params, headers=headers)
        return resp.text

    async def get_bytes(
        self,
        provider: str,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
    ) -> bytes:
        """Perform a throttled binary GET request (e.g. artwork download)."""
        resp = await self._request(provider, "GET", url, headers=headers)
        return resp.content
