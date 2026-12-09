"""Background pipeline job triggers, dry-run preview, webhook, and SSE streaming routes."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from backend.api.deps import AppState, get_state
from backend.api.sse import stream_job_sse
from backend.core.models import MediaCategory
from backend.pipeline.nas_importer import import_nas_legacy
from backend.pipeline.scheduler import JobAlreadyRunningError

router = APIRouter(prefix="/api", tags=["jobs"])


class ScanJobRequest(BaseModel):
    """Parameters for triggering a source library scan & match job."""

    categories: list[MediaCategory] | None = None
    run_probe: bool = True
    auto_sync: bool = False


class SyncJobRequest(BaseModel):
    """Parameters for executing a dry-run preview or hardlink + NFO sync job."""

    categories: list[MediaCategory] | None = None
    item_ids: list[int] | None = None
    dry_run: bool = False
    only_unsynced: bool = False
    cleanup_orphans: bool | None = None
    refresh_jellyfin: bool = True
    force_artwork: bool = False


class ImportNasRequest(BaseModel):
    """Parameters for importing legacy NAS link trees and mv_metadata_cache.json."""

    cache_json_path: str | None = None
    dry_run: bool = True


class WebhookScanRequest(BaseModel):
    """Downloader/Media-manager webhook scan trigger body."""

    category: MediaCategory | None = None


@router.get("/jobs")
async def list_jobs(
    limit: int = Query(default=20, ge=1, le=100),
    state: AppState = Depends(get_state),
) -> list[dict[str, Any]]:
    """List recent orchestration jobs in reverse chronological order."""
    return [job.model_dump(mode="json") for job in state.db.list_jobs(limit=limit)]


@router.get("/jobs/{job_id}")
async def get_job_detail(
    job_id: int,
    state: AppState = Depends(get_state),
) -> dict[str, Any]:
    """Return a single job record and its persisted log entries."""
    job = state.db.get_job(job_id)
    if job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found")
    logs = state.db.list_job_logs(job_id)
    return {
        **job.model_dump(mode="json"),
        "logs": [entry.model_dump(mode="json") for entry in logs],
    }


@router.post("/jobs/scan")
async def trigger_scan_job(
    body: ScanJobRequest | None = None,
    state: AppState = Depends(get_state),
) -> dict[str, Any]:
    """Execute a source scan + provider match job under the single-flight lock."""
    req = body or ScanJobRequest()

    async def _runner(_job_id: int, log_cb: Any) -> dict[str, Any]:
        summary = await state.orchestrator.scan(
            categories=req.categories,
            run_probe=req.run_probe,
            auto_sync=req.auto_sync,
            log_cb=log_cb,
        )
        return summary.model_dump(mode="json")

    try:
        job = await state.scheduler.run_job("scan", _runner)
    except JobAlreadyRunningError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return job.model_dump(mode="json")


@router.post("/jobs/sync")
async def trigger_sync_job(
    body: SyncJobRequest | None = None,
    state: AppState = Depends(get_state),
) -> dict[str, Any]:
    """Execute a dry-run preview or real hardlink + NFO + Jellyfin sync job."""
    req = body or SyncJobRequest()

    async def _runner(_job_id: int, log_cb: Any) -> dict[str, Any]:
        summary = await state.orchestrator.sync(
            item_ids=req.item_ids,
            categories=req.categories,
            dry_run=req.dry_run,
            only_unsynced=req.only_unsynced,
            cleanup_orphans_flag=req.cleanup_orphans,
            refresh_jellyfin=req.refresh_jellyfin,
            force_artwork=req.force_artwork,
            log_cb=log_cb,
        )
        return summary.model_dump(mode="json")

    try:
        job = await state.scheduler.run_job("sync", _runner, dry_run=req.dry_run)
    except JobAlreadyRunningError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return job.model_dump(mode="json")


@router.post("/jobs/import-nas")
async def trigger_import_nas_job(
    body: ImportNasRequest | None = None,
    state: AppState = Depends(get_state),
) -> dict[str, Any]:
    """Import existing NAS link/{bd,concerts,mv} files via inode matching and cache JSON."""
    req = body or ImportNasRequest()
    cache_path = Path(req.cache_json_path) if req.cache_json_path and req.cache_json_path.strip() else None
    if cache_path is not None and (cache_path.suffix.lower() != ".json" or not cache_path.is_file()):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Specified cache path must be an existing .json file",
        )

    async def _runner(_job_id: int, log_cb: Any) -> dict[str, Any]:
        await log_cb("INFO", f"Running NAS legacy import (dry_run={req.dry_run})...")
        report = import_nas_legacy(
            state.config,
            state.db,
            cache_json_path=cache_path,
            dry_run=req.dry_run,
        )
        await log_cb(
            "INFO",
            f"NAS import complete: matched={report.matched_items}, "
            f"unmatched={report.unmatched_targets}, cache_entries={report.cache_entries}",
        )
        return report.model_dump(mode="json")

    try:
        job = await state.scheduler.run_job("import_nas", _runner, dry_run=req.dry_run)
    except JobAlreadyRunningError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return job.model_dump(mode="json")


@router.post("/webhooks/scan")
async def webhook_scan(
    body: WebhookScanRequest | None = None,
    state: AppState = Depends(get_state),
) -> dict[str, Any]:
    """Webhook endpoint for qBittorrent / Transmission / MoviePilot completion triggers."""
    req = body or WebhookScanRequest()
    try:
        job = await state.scheduler.trigger_webhook_scan(category=req.category)
    except JobAlreadyRunningError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return job.model_dump(mode="json")


@router.get("/jobs/{job_id}/events")
async def stream_job_events(
    job_id: int,
    state: AppState = Depends(get_state),
) -> StreamingResponse:
    """Stream Server-Sent Events (SSE) for job log lines and completion status."""
    job = state.db.get_job(job_id)
    if job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found")

    return StreamingResponse(
        stream_job_sse(job_id, state.scheduler, state.db),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
