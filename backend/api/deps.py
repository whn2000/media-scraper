"""Shared FastAPI state container, dependency providers, and safe artwork path helpers."""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
from fastapi import HTTPException, Request, status

from backend.core.config import AppConfig
from backend.core.db import Database
from backend.output.jellyfin import JellyfinClient
from backend.output.navidrome import NavidromeClient
from backend.pipeline.engine import PipelineOrchestrator
from backend.pipeline.scheduler import PipelineScheduler
from backend.providers.aggregator import MetadataAggregator
from backend.providers.http_client import ProviderHttpClient

ARTWORK_EXTS = {".jpg", ".jpeg", ".png", ".webp"}


@dataclass
class AppState:
    """Mutable runtime dependencies stored on app.state.ms_state."""

    config: AppConfig
    db: Database
    yaml_path: Path | None
    orchestrator: PipelineOrchestrator
    scheduler: PipelineScheduler
    owns_db: bool = False
    owns_orchestrator: bool = True
    injected_transport: httpx.AsyncBaseTransport | None = None
    extra_clients_to_close: list[Any] = field(default_factory=list)


def get_state(request: Request) -> AppState:
    """Return the active AppState attached to the FastAPI application."""
    return request.app.state.ms_state


def get_config(request: Request) -> AppConfig:
    """FastAPI dependency returning active AppConfig."""
    return get_state(request).config


def get_db(request: Request) -> Database:
    """FastAPI dependency returning initialized SQLite Database."""
    return get_state(request).db


def get_orchestrator(request: Request) -> PipelineOrchestrator:
    """FastAPI dependency returning active PipelineOrchestrator."""
    return get_state(request).orchestrator


def get_scheduler(request: Request) -> PipelineScheduler:
    """FastAPI dependency returning active PipelineScheduler."""
    return get_state(request).scheduler


def build_orchestrator(
    config: AppConfig,
    db: Database,
    *,
    injected_client: ProviderHttpClient | httpx.AsyncClient | None = None,
) -> tuple[PipelineOrchestrator, httpx.AsyncBaseTransport | None, list[Any]]:
    """Construct PipelineOrchestrator cleanly, sharing optional injected mock transport."""
    extra_close: list[Any] = []
    transport: httpx.AsyncBaseTransport | None = None

    if isinstance(injected_client, ProviderHttpClient):
        p_client = injected_client
        jf_client = JellyfinClient(
            base_url=config.jellyfin.url,
            api_key=config.jellyfin.api_key,
            proxy_url=config.proxy_url,
        )
        nv_client = NavidromeClient(
            base_url=config.navidrome.url,
            username=config.navidrome.username,
            password=config.navidrome.password,
            proxy_url=config.proxy_url,
        )
    elif isinstance(injected_client, httpx.AsyncClient):
        transport = getattr(injected_client, "_transport", None)
        p_client = ProviderHttpClient(
            db=db,
            proxy_url=config.proxy_url,
            cache_ttl_days=config.providers.cache_ttl_days,
        )
        extra_close.append(p_client._client)
        p_client._client = httpx.AsyncClient(
            transport=transport,
            timeout=12.0,
            headers={"User-Agent": p_client.user_agent},
            follow_redirects=True,
        )
        jf_client = JellyfinClient(
            base_url=config.jellyfin.url,
            api_key=config.jellyfin.api_key,
            proxy_url=config.proxy_url,
        )
        extra_close.append(jf_client._client)
        jf_client._client = httpx.AsyncClient(
            base_url=jf_client.base_url or "http://127.0.0.1:8097",
            transport=transport,
            timeout=10.0,
            headers={"Authorization": f'MediaBrowser Token="{jf_client.api_key}"'},
        )
        nv_client = NavidromeClient(
            base_url=config.navidrome.url,
            username=config.navidrome.username,
            password=config.navidrome.password,
            proxy_url=config.proxy_url,
        )
        extra_close.append(nv_client._client)
        nv_client._client = httpx.AsyncClient(
            base_url=nv_client.base_url or "http://127.0.0.1:4533",
            transport=transport,
            timeout=10.0,
        )
    else:
        p_client = ProviderHttpClient(
            db=db,
            proxy_url=config.proxy_url,
            cache_ttl_days=config.providers.cache_ttl_days,
        )
        jf_client = JellyfinClient(
            base_url=config.jellyfin.url,
            api_key=config.jellyfin.api_key,
            proxy_url=config.proxy_url,
        )
        nv_client = NavidromeClient(
            base_url=config.navidrome.url,
            username=config.navidrome.username,
            password=config.navidrome.password,
            proxy_url=config.proxy_url,
        )

    orchestrator = PipelineOrchestrator(
        config,
        db,
        http_client=p_client,
        aggregator=MetadataAggregator(config, db, client=p_client),
        jellyfin=jf_client,
        navidrome=nv_client,
    )
    orchestrator._owns_client = not isinstance(injected_client, ProviderHttpClient)
    orchestrator._owns_jf = True
    orchestrator._owns_navidrome = True
    return orchestrator, transport, extra_close


async def reconfigure_state(state: AppState, new_config: AppConfig) -> None:
    """Apply updated AppConfig to live orchestrator and scheduler without dropping active DB."""
    old_orch = state.orchestrator
    transport = state.injected_transport
    mock_holder: httpx.AsyncClient | None = None
    if transport is not None:
        mock_holder = httpx.AsyncClient(transport=transport)

    new_orch, _, extra_close = build_orchestrator(new_config, state.db, injected_client=mock_holder)
    if mock_holder is not None:
        extra_close.append(mock_holder)

    state.config = new_config
    state.orchestrator = new_orch
    state.scheduler.config = new_config
    state.scheduler.orchestrator = new_orch
    state.extra_clients_to_close.extend(extra_close)
    await old_orch.aclose()


def encode_artwork_key(path: Path) -> str:
    """Encode an artwork path into a URL-safe base64 token."""
    return base64.urlsafe_b64encode(str(path).encode("utf-8")).decode("ascii")


def _allowed_artwork_roots(config: AppConfig) -> list[Path]:
    roots = [
        config.data_dir / "previews",
        config.data_dir / "custom_art",
        config.data_dir / "poster_cache",
    ]
    for drive in config.drives:
        d_path = Path(drive)
        for lib in config.libraries.values():
            roots.append(d_path / lib.source_rel)
            roots.append(d_path / lib.target_rel)
    return [r.resolve(strict=False) for r in roots]


def is_artwork_path_allowed(path: Path, config: AppConfig) -> bool:
    """Return True if path resolves inside an allowlisted artwork/media directory and has image suffix."""
    if path.suffix.lower() not in ARTWORK_EXTS:
        return False
    resolved = path.resolve(strict=False)
    return any(resolved.is_relative_to(root) for root in _allowed_artwork_roots(config))


def resolve_safe_artwork_path(key: str, config: AppConfig) -> Path:
    """Decode and strictly verify an artwork key against allowlisted roots."""
    if not key or "\x00" in key:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid artwork key")

    padded = key + "=" * (-len(key) % 4)
    try:
        raw_path = base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8")
    except (ValueError, UnicodeDecodeError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Malformed artwork key") from exc

    if not raw_path or "\x00" in raw_path:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid artwork path")

    candidate = Path(raw_path).resolve(strict=False)
    if not is_artwork_path_allowed(candidate, config):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Artwork path outside allowlisted directories",
        )
    if not candidate.is_file():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Artwork file not found")
    return candidate
