"""Health check and library statistics endpoints."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends

from backend.api.deps import AppState, get_state
from backend.core.hardlink import verify_hardlinks
from backend.core.models import MediaCategory

router = APIRouter(prefix="/api", tags=["health"])


@router.get("/health")
async def get_health(state: AppState = Depends(get_state)) -> dict[str, Any]:
    """Return service liveness, ffmpeg availability, and optional Jellyfin 12.4 status."""
    ffmpeg_available = shutil.which("ffmpeg") is not None
    jf_ok: bool | None = None
    jf_version: str | None = None
    jf_server: str | None = None
    jf_error: str | None = None

    if state.orchestrator.jellyfin.configured:
        jf_status = await state.orchestrator.jellyfin.health_check()
        jf_ok = jf_status.ok
        jf_version = jf_status.version
        jf_server = jf_status.server_name
        jf_error = jf_status.error

    nv_ok: bool | None = None
    nv_version: str | None = None
    nv_error: str | None = None
    if state.orchestrator.navidrome.configured:
        nv_status = await state.orchestrator.navidrome.health_check()
        nv_ok = nv_status.ok
        nv_version = nv_status.server_version
        nv_error = nv_status.error

    return {
        "status": "ok",
        "version": "1.2.0",
        "ffmpeg_available": ffmpeg_available,
        "jellyfin_ok": jf_ok,
        "jellyfin_version": jf_version,
        "jellyfin_server": jf_server,
        "jellyfin_error": jf_error,
        "navidrome_ok": nv_ok,
        "navidrome_version": nv_version,
        "navidrome_error": nv_error,
        "job_running": state.scheduler.is_running,
    }


@router.get("/stats")
async def get_stats(state: AppState = Depends(get_state)) -> dict[str, Any]:
    """Return DB counts, hardlink audit totals across configured drives, and last job status."""
    stats = state.db.get_stats()
    total_files = 0
    bad_nlink = 0
    bad_paths: list[str] = []

    for drive in state.config.drives:
        for lib_key, lib in state.config.libraries.items():
            if lib_key == MediaCategory.MUSIC.value:
                continue
            target_root = Path(drive) / lib.target_rel
            if not target_root.is_dir():
                continue
            audit = verify_hardlinks(target_root)
            total_files += audit.total_files
            bad_nlink += audit.bad_nlink
            bad_paths.extend(str(p) for p in audit.bad_paths[:20])

    jobs = state.db.list_jobs(limit=1)
    last_job = jobs[0].model_dump(mode="json") if jobs else None
    return {
        **stats,
        "bad_nlink": {
            "total_files": total_files,
            "bad_nlink": bad_nlink,
            "bad_paths": bad_paths[:20],
        },
        "last_job": last_job,
    }
