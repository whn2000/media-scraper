"""Async Navidrome Subsonic REST API client for health checks and music library scans."""

from __future__ import annotations

import hashlib
import secrets
from typing import Any

import httpx
from pydantic import BaseModel

from backend.output.jellyfin import should_bypass_proxy


class NavidromeStatus(BaseModel):
    """Health and server version information reported by Navidrome Subsonic API."""

    ok: bool
    server_version: str | None = None
    type: str | None = None
    error: str | None = None


class NavidromeClient:
    """Navidrome client authenticating via Subsonic salted MD5 tokens (v1.16.1)."""

    def __init__(
        self,
        base_url: str,
        username: str,
        password: str,
        *,
        proxy_url: str | None = None,
        timeout: float = 10.0,
    ) -> None:
        self.base_url = base_url.strip().rstrip("/")
        self.username = username.strip()
        self.password = password.strip()
        effective_proxy = None if not proxy_url or should_bypass_proxy(self.base_url) else proxy_url
        self._client = httpx.AsyncClient(
            base_url=self.base_url or "http://127.0.0.1:4533",
            timeout=timeout,
            proxy=effective_proxy,
            trust_env=False,
        )

    @property
    def configured(self) -> bool:
        """Return True when URL, username, and password are all configured."""
        return bool(self.base_url and self.username and self.password)

    async def aclose(self) -> None:
        """Close the underlying async HTTP client."""
        await self._client.aclose()

    def _auth_params(self) -> dict[str, str]:
        salt = secrets.token_hex(6)
        token = hashlib.md5((self.password + salt).encode("utf-8")).hexdigest()
        return {
            "u": self.username,
            "s": salt,
            "t": token,
            "v": "1.16.1",
            "c": "media-scraper",
            "f": "json",
        }

    async def health_check(self) -> NavidromeStatus:
        """Call Subsonic `/rest/ping` to check Navidrome connectivity and credentials."""
        if not self.configured:
            return NavidromeStatus(ok=False, error="Navidrome not configured")
        try:
            resp = await self._client.get("/rest/ping", params=self._auth_params())
            if resp.status_code != 200:
                return NavidromeStatus(ok=False, error=f"HTTP {resp.status_code}")
            sub = (resp.json() or {}).get("subsonic-response") or {}
            if sub.get("status") != "ok":
                err = (sub.get("error") or {}).get("message") or "Subsonic auth failed"
                return NavidromeStatus(ok=False, error=str(err))
            return NavidromeStatus(
                ok=True,
                server_version=str(sub.get("serverVersion") or sub.get("version") or ""),
                type=str(sub.get("type") or "navidrome"),
            )
        except httpx.HTTPError as exc:
            return NavidromeStatus(ok=False, error=f"{type(exc).__name__}: {exc}")

    async def start_scan(self, *, full_scan: bool = False) -> bool:
        """Trigger a Navidrome media library scan (optionally forcing a full rescan)."""
        if not self.configured:
            return False
        params = self._auth_params()
        if full_scan:
            params["fullScan"] = "true"
        try:
            resp = await self._client.get("/rest/startScan", params=params)
            if resp.status_code != 200:
                return False
            sub = (resp.json() or {}).get("subsonic-response") or {}
            return sub.get("status") == "ok"
        except httpx.HTTPError:
            return False

    async def get_scan_status(self) -> dict[str, Any]:
        """Fetch current Navidrome scan status dictionary."""
        if not self.configured:
            return {}
        try:
            resp = await self._client.get("/rest/getScanStatus", params=self._auth_params())
            if resp.status_code != 200:
                return {}
            sub = (resp.json() or {}).get("subsonic-response") or {}
            return dict(sub.get("scanStatus") or {})
        except httpx.HTTPError:
            return {}
