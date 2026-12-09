"""Proxy-aware, rate-limited, retrying, and SQLite-cached HTTP client."""

from __future__ import annotations

import asyncio
import logging
import time
import urllib.parse
from collections.abc import Callable, Iterable, Mapping
from contextlib import suppress
from typing import Any

import httpcore
import httpx
from httpcore._async.http_proxy import AsyncTunnelHTTPConnection
from httpcore._synchronization import AsyncShieldCancellation

from backend.core.db import Database

logger = logging.getLogger(__name__)

DEFAULT_MIN_INTERVALS: dict[str, float] = {
    "tmdb": 0.25,
    "itunes": 0.50,
    "musicbrainz": 1.05,
    "vgmdb": 1.00,
    "imvdb": 0.50,
    "netease": 0.15,
    "lrclib": 0.20,
    "deezer": 0.20,
    "wikidata": 0.40,
}

DEFAULT_DIRECT_PROVIDERS: frozenset[str] = frozenset({"netease"})
DEFAULT_DIRECT_HOST_SUFFIXES: tuple[str, ...] = ("music.163.com", "music.126.net")

DEFAULT_CIRCUIT_COOLDOWN_SEC = 60.0
DEFAULT_CIRCUIT_COOLDOWNS: dict[str, float] = {
    "vgmdb": 300.0,
}

_RETRY_STATUSES = {429, 502, 503, 504}


class ProviderCircuitOpenError(httpx.TransportError):
    """Raised when a provider circuit breaker is temporarily open due to repeated failures."""


class _SafeAsyncTunnelHTTPConnection(AsyncTunnelHTTPConnection):
    """Close aborted CONNECT tunnels when TLS upgrade fails before tunnel establishment."""

    async def handle_async_request(self, request: httpcore.Request) -> httpcore.Response:
        was_connected = self._connected
        try:
            return await super().handle_async_request(request)
        except BaseException:
            if not was_connected and not self._connected:
                with AsyncShieldCancellation(), suppress(Exception):
                    await self._connection.aclose()
            raise


class _SafeAsyncHTTPProxy(httpcore.AsyncHTTPProxy):
    """HTTP proxy pool using _SafeAsyncTunnelHTTPConnection to prevent pool slot leaks."""

    def create_connection(self, origin: httpcore.Origin) -> Any:
        if origin.scheme == b"http":
            return super().create_connection(origin)
        return _SafeAsyncTunnelHTTPConnection(
            proxy_origin=self._proxy_url.origin,
            proxy_headers=self._proxy_headers,
            remote_origin=origin,
            ssl_context=self._ssl_context,
            proxy_ssl_context=self._proxy_ssl_context,
            keepalive_expiry=self._keepalive_expiry,
            http1=self._http1,
            http2=self._http2,
            network_backend=self._network_backend,
            socket_options=getattr(self, "_socket_options", None),
        )


def _patch_proxy_pools(client: httpx.AsyncClient) -> None:
    transports: list[Any] = [getattr(client, "_transport", None)]
    mounts = getattr(client, "_mounts", None)
    if isinstance(mounts, dict):
        transports.extend(mounts.values())

    for transport in transports:
        if transport is None:
            continue
        pool = getattr(transport, "_pool", None)
        if isinstance(pool, httpcore.AsyncHTTPProxy) and not isinstance(pool, _SafeAsyncHTTPProxy):
            transport._pool = _SafeAsyncHTTPProxy(
                proxy_url=pool._proxy_url,
                proxy_headers=pool._proxy_headers,
                ssl_context=pool._ssl_context,
                proxy_ssl_context=pool._proxy_ssl_context,
                max_connections=pool._max_connections,
                max_keepalive_connections=pool._max_keepalive_connections,
                keepalive_expiry=pool._keepalive_expiry,
                http1=pool._http1,
                http2=pool._http2,
                retries=getattr(pool, "_retries", 0),
                local_address=pool._local_address,
                uds=pool._uds,
                network_backend=pool._network_backend,
                socket_options=getattr(pool, "_socket_options", None),
            )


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
        limits: httpx.Limits | None = None,
        circuit_failure_threshold: int = 5,
        circuit_cooldown_sec: float | None = None,
        direct_providers: Iterable[str] | None = None,
        direct_host_suffixes: Iterable[str] | None = None,
        user_agent: str = "media-scraper/1.0 (+https://github.com/local/media-scraper)",
    ) -> None:
        self.db = db
        self.proxy_url = proxy_url or None
        self.cache_ttl_days = cache_ttl_days
        self.user_agent = user_agent
        self._timeout = timeout
        self._limits = limits
        self.circuit_failure_threshold = max(1, circuit_failure_threshold)
        self.circuit_cooldown_sec = circuit_cooldown_sec
        self.direct_providers = (
            frozenset(direct_providers) if direct_providers is not None else DEFAULT_DIRECT_PROVIDERS
        )
        raw_suffixes = (
            direct_host_suffixes if direct_host_suffixes is not None else DEFAULT_DIRECT_HOST_SUFFIXES
        )
        self.direct_host_suffixes = tuple(s.lower().lstrip(".") for s in raw_suffixes if s.strip())
        self.min_intervals = dict(DEFAULT_MIN_INTERVALS)
        if min_intervals:
            self.min_intervals.update(min_intervals)
        self._last_request_at: dict[str, float] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._client_reset_lock = asyncio.Lock()
        self._consecutive_failures: dict[str, int] = {}
        self._circuit_open_until: dict[str, float] = {}
        self._client = self._build_client(use_proxy=True)
        self._direct_client: httpx.AsyncClient | None = (
            self._build_client(use_proxy=False) if self.proxy_url else None
        )

    def _build_client(self, *, use_proxy: bool = True) -> httpx.AsyncClient:
        kwargs: dict[str, Any] = {
            "proxy": self.proxy_url if use_proxy else None,
            "timeout": self._timeout,
            "headers": {"User-Agent": self.user_agent},
            "follow_redirects": True,
        }
        if not use_proxy:
            kwargs["trust_env"] = False
        if self._limits is not None:
            kwargs["limits"] = self._limits
        client = httpx.AsyncClient(**kwargs)
        if use_proxy:
            _patch_proxy_pools(client)
        return client

    def _should_bypass_proxy(self, provider: str, url: str) -> bool:
        if provider in self.direct_providers:
            return True
        host = (urllib.parse.urlparse(url).hostname or "").lower()
        if not host:
            return False
        return any(host == suf or host.endswith(f".{suf}") for suf in self.direct_host_suffixes)

    def _select_client(self, provider: str, url: str) -> httpx.AsyncClient:
        if self._direct_client is not None and self._should_bypass_proxy(provider, url):
            return self._direct_client
        return self._client

    async def _reset_client(self, failed_client: httpx.AsyncClient) -> bool:
        async with self._client_reset_lock:
            if failed_client is self._client:
                use_proxy = True
            elif failed_client is self._direct_client:
                use_proxy = False
            else:
                return True
            if not isinstance(getattr(failed_client, "_transport", None), httpx.AsyncHTTPTransport):
                return False
            new_client = self._build_client(use_proxy=use_proxy)
            if use_proxy:
                self._client = new_client
            else:
                self._direct_client = new_client
        with suppress(Exception):
            await failed_client.aclose()
        return True

    def _check_circuit(self, provider: str) -> None:
        open_until = self._circuit_open_until.get(provider)
        if open_until is None:
            return
        remaining = open_until - time.monotonic()
        if remaining > 0:
            raise ProviderCircuitOpenError(
                f"Circuit breaker open for provider '{provider}' ({remaining:.1f}s remaining)"
            )
        self._circuit_open_until.pop(provider, None)

    def _record_provider_success(self, provider: str) -> None:
        self._consecutive_failures.pop(provider, None)
        self._circuit_open_until.pop(provider, None)

    def _record_provider_failure(self, provider: str, exc: Exception) -> None:
        failures = self._consecutive_failures.get(provider, 0) + 1
        self._consecutive_failures[provider] = failures
        if failures >= self.circuit_failure_threshold:
            cooldown = (
                self.circuit_cooldown_sec
                if self.circuit_cooldown_sec is not None
                else DEFAULT_CIRCUIT_COOLDOWNS.get(provider, DEFAULT_CIRCUIT_COOLDOWN_SEC)
            )
            if cooldown > 0:
                self._circuit_open_until[provider] = time.monotonic() + cooldown
                logger.warning(
                    "Provider '%s' circuit open for %.1fs after %d consecutive failures (%s)",
                    provider,
                    cooldown,
                    failures,
                    type(exc).__name__,
                )

    async def __aenter__(self) -> ProviderHttpClient:
        return self

    async def __aexit__(self, *args: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._client.aclose()
        if self._direct_client is not None:
            await self._direct_client.aclose()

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
        timeout: float | None = None,
        max_attempts: int = 3,
    ) -> httpx.Response:
        merged_headers = {"User-Agent": self.user_agent}
        if headers:
            merged_headers.update(headers)

        self._check_circuit(provider)
        last_exc: Exception | None = None
        pool_recycled = False
        attempts = max(1, max_attempts)
        for attempt in range(attempts):
            await self._throttle(provider)
            active_client = self._select_client(provider, url)
            req_kwargs: dict[str, Any] = {"params": params, "headers": merged_headers}
            if timeout is not None:
                req_kwargs["timeout"] = timeout
            try:
                resp = await active_client.request(method, url, **req_kwargs)
                if resp.status_code in _RETRY_STATUSES and attempt < attempts - 1:
                    retry_after = resp.headers.get("Retry-After")
                    delay = (
                        float(retry_after) if retry_after and retry_after.isdigit() else 0.25 * (2**attempt)
                    )
                    await asyncio.sleep(min(delay, 2.0))
                    continue
                resp.raise_for_status()
                self._record_provider_success(provider)
                return resp
            except httpx.PoolTimeout as exc:
                last_exc = exc
                logger.warning("Provider '%s' hit PoolTimeout; recycling HTTP client", provider)
                if not pool_recycled and await self._reset_client(active_client):
                    pool_recycled = True
                    continue
                self._record_provider_failure(provider, exc)
                raise
            except (httpx.TransportError, httpx.HTTPStatusError) as exc:
                last_exc = exc
                if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code not in _RETRY_STATUSES:
                    raise
                if attempt < attempts - 1:
                    await asyncio.sleep(0.2 * (2**attempt))
                    continue
                self._record_provider_failure(provider, exc)
                logger.warning(
                    "Provider '%s' request failed after retries: %s",
                    provider,
                    type(exc).__name__,
                )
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
        cache_validator: Callable[[Any], bool] | None = None,
        timeout: float | None = None,
        max_attempts: int = 3,
    ) -> Any:
        """Perform a cached/throttled JSON GET request."""
        if self.db is not None and cache_key and not bypass_cache:
            cached = self.db.get_cache(cache_key)
            if cached is not None and (cache_validator is None or cache_validator(cached.response_json)):
                return cached.response_json

        resp = await self._request(
            provider,
            "GET",
            url,
            params=params,
            headers=headers,
            timeout=timeout,
            max_attempts=max_attempts,
        )
        data = resp.json()
        if self.db is not None and cache_key and (cache_validator is None or cache_validator(data)):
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
        timeout: float | None = None,
        max_attempts: int = 3,
    ) -> bytes:
        """Perform a throttled binary GET request (e.g. artwork download)."""
        resp = await self._request(
            provider,
            "GET",
            url,
            headers=headers,
            timeout=timeout,
            max_attempts=max_attempts,
        )
        return resp.content
