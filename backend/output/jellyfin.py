"""Jellyfin 12.4+ API client using MediaBrowser Token authentication."""

from __future__ import annotations

import ipaddress
from urllib.parse import urlparse

import httpx
from pydantic import BaseModel, Field

_TAILSCALE_NET = ipaddress.ip_network("100.64.0.0/10")


def should_bypass_proxy(url: str) -> bool:
    """Return True for local, LAN, Docker-internal, Tailscale, or single-label hosts."""
    host = (urlparse(url).hostname or "").strip().lower()
    if not host:
        return True
    if host in {"localhost", "host.docker.internal"}:
        return True
    if host.endswith((".local", ".internal", ".lan", ".home.arpa")):
        return True
    if "." not in host:
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return bool(
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or (isinstance(ip, ipaddress.IPv4Address) and ip in _TAILSCALE_NET)
    )


class JellyfinStatus(BaseModel):
    """Connectivity and server version check result."""

    ok: bool
    version: str | None = None
    server_name: str | None = None
    error: str | None = None


class JellyfinLibrary(BaseModel):
    """Virtual folder / library metadata returned by Jellyfin."""

    name: str
    item_id: str
    collection_type: str | None = None
    locations: list[str] = Field(default_factory=list)


class JellyfinClient:
    """Async REST client for Jellyfin 12.4+ (strictly MediaBrowser Token auth)."""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        *,
        proxy_url: str | None = None,
        timeout: float = 10.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key.strip()
        self.effective_proxy = None if (not proxy_url or should_bypass_proxy(self.base_url)) else proxy_url
        self._client = httpx.AsyncClient(
            base_url=self.base_url or "http://127.0.0.1:8097",
            proxy=self.effective_proxy,
            trust_env=False,
            timeout=timeout,
            headers={"Authorization": f'MediaBrowser Token="{self.api_key}"'},
        )

    @property
    def configured(self) -> bool:
        return bool(self.base_url and self.api_key)

    async def aclose(self) -> None:
        await self._client.aclose()

    async def health_check(self) -> JellyfinStatus:
        if not self.configured:
            return JellyfinStatus(ok=False, error="Jellyfin URL or API key not configured")
        try:
            resp = await self._client.get("/System/Info")
            resp.raise_for_status()
            data = resp.json()
            return JellyfinStatus(
                ok=True,
                version=data.get("Version"),
                server_name=data.get("ServerName"),
            )
        except Exception as exc:
            return JellyfinStatus(ok=False, error=str(exc))

    async def list_libraries(self) -> list[JellyfinLibrary]:
        if not self.configured:
            return []
        resp = await self._client.get("/Library/VirtualFolders")
        resp.raise_for_status()
        out: list[JellyfinLibrary] = []
        for row in resp.json() or []:
            item_id = str(row.get("ItemId") or "")
            name = str(row.get("Name") or "")
            if item_id and name:
                out.append(
                    JellyfinLibrary(
                        name=name,
                        item_id=item_id,
                        collection_type=row.get("CollectionType"),
                        locations=list(row.get("Locations") or []),
                    )
                )
        return out

    async def refresh_library(self, library_name: str) -> bool:
        """Trigger a library scan/refresh for the virtual folder matching library_name."""
        if not self.configured:
            return False
        libs = await self.list_libraries()
        target = next((lib for lib in libs if lib.name == library_name), None)
        if target is None:
            return False
        resp = await self._client.post(
            f"/Items/{target.item_id}/Refresh",
            params={
                "Recursive": "true",
                "MetadataRefreshMode": "Default",
                "ImageRefreshMode": "Default",
                "ReplaceAllMetadata": "false",
                "ReplaceAllImages": "false",
            },
        )
        return resp.status_code in (200, 204)

    async def notify_media_updated(self, paths: list[str]) -> bool:
        """Notify Jellyfin 12.4+ about specific updated media paths."""
        if not self.configured or not paths:
            return False
        payload = {"Updates": [{"Path": p, "UpdateType": "Modified"} for p in paths]}
        resp = await self._client.post("/Library/Media/Updated", json=payload)
        return resp.status_code in (200, 204)
