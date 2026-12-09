"""FastAPI application factory, security headers, lifespan management, and SPA serving."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from fastapi import FastAPI, HTTPException, Request, Response, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint

from backend.api.deps import AppState, build_orchestrator
from backend.api.routes import health, items, jobs, rules, settings
from backend.core.config import AppConfig, load_config
from backend.core.db import Database
from backend.pipeline.scheduler import PipelineScheduler
from backend.providers.http_client import ProviderHttpClient


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Attach standard browser hardening headers to every HTTP response."""

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        return response


def create_app(
    *,
    config: AppConfig | None = None,
    db: Database | None = None,
    yaml_path: Path | None = None,
    http_client: ProviderHttpClient | httpx.AsyncClient | None = None,
    static_dir: Path | None = None,
) -> FastAPI:
    """Create a configured FastAPI application for media-scraper."""
    resolved_yaml = yaml_path
    if resolved_yaml is None and config is None:
        env_cfg = os.environ.get("MS_CONFIG", "config.yaml")
        resolved_yaml = Path(env_cfg)

    owns_db = db is None
    if config is not None:
        active_config = config
        active_db = db or Database(active_config.db_path)
        active_db.initialize()
    else:
        bootstrap_yaml = resolved_yaml if (resolved_yaml and resolved_yaml.is_file()) else None
        bootstrap_cfg = load_config(yaml_path=bootstrap_yaml)
        active_db = db or Database(bootstrap_cfg.db_path)
        active_db.initialize()
        db_settings = active_db.get_all_settings()
        active_config = load_config(yaml_path=bootstrap_yaml, db_settings=db_settings)

    orchestrator, transport, extra_close = build_orchestrator(
        active_config,
        active_db,
        injected_client=http_client,
    )
    scheduler = PipelineScheduler(orchestrator, active_db, active_config)
    app_state = AppState(
        config=active_config,
        db=active_db,
        yaml_path=resolved_yaml,
        orchestrator=orchestrator,
        scheduler=scheduler,
        owns_db=owns_db,
        injected_transport=transport,
        extra_clients_to_close=extra_close,
    )

    @asynccontextmanager
    async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
        st: AppState = app.state.ms_state
        st.db.initialize()
        st.db.fail_interrupted_jobs()
        await st.scheduler.start()
        try:
            yield
        finally:
            await st.scheduler.stop()
            await st.orchestrator.aclose()
            for client in st.extra_clients_to_close:
                await client.aclose()

    app = FastAPI(title="media-scraper", version="1.2.0", lifespan=_lifespan)
    app.state.ms_state = app_state

    app.add_middleware(SecurityHeadersMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origin_regex=(
            r"^https?://(localhost|127\.0\.0\.1|10\.\d+\.\d+\.\d+|"
            r"192\.168\.\d+\.\d+|172\.(1[6-9]|2\d|3[01])\.\d+\.\d+|"
            r"100\.(6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d+\.\d+|\[::1\])(:\d+)?$"
        ),
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
        allow_headers=["*"],
    )

    app.include_router(health.router)
    app.include_router(items.router)
    app.include_router(jobs.router)
    app.include_router(rules.router)
    app.include_router(settings.router)

    resolved_static = static_dir
    if resolved_static is None:
        default_dist = Path(__file__).resolve().parents[2] / "web" / "dist"
        if (default_dist / "index.html").is_file():
            resolved_static = default_dist

    if resolved_static is not None and (resolved_static / "index.html").is_file():
        assets_dir = resolved_static / "assets"
        if assets_dir.is_dir():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

        static_root = resolved_static.resolve(strict=False)
        index_file = static_root / "index.html"

        @app.get("/{full_path:path}", include_in_schema=False)
        async def spa_fallback(full_path: str) -> FileResponse:
            clean = full_path.lstrip("/")
            if clean == "api" or clean.startswith("api/"):
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found")
            if clean:
                candidate = (static_root / clean).resolve(strict=False)
                if candidate.is_relative_to(static_root) and candidate.is_file():
                    return FileResponse(candidate)
            return FileResponse(index_file)

    return app
