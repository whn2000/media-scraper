"""Media item inspection, live provider search, review actions, and safe artwork serving."""

from __future__ import annotations

import io
import mimetypes
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile, status
from fastapi.responses import FileResponse
from PIL import Image, UnidentifiedImageError
from pydantic import BaseModel, Field

from backend.api.deps import (
    AppState,
    encode_artwork_key,
    get_state,
    is_artwork_path_allowed,
    resolve_safe_artwork_path,
)
from backend.core.config import AppConfig
from backend.core.models import ManualOverrideRecord, MediaCategory, MediaItemRecord
from backend.pipeline.rules import ApprovePayload, reconstruct_unit

router = APIRouter(prefix="/api", tags=["items"])

MAX_UPLOAD_BYTES = 10 * 1024 * 1024  # 10 MiB


class SearchRequest(BaseModel):
    """Live multi-provider candidate search request."""

    query: str = Field(min_length=1, max_length=256)
    category: MediaCategory | None = None
    provider: str | None = None
    bypass_cache: bool = True


class BatchApproveRequest(BaseModel):
    """Batch approval payload for confident queue items."""

    item_ids: list[int] = Field(min_length=1, max_length=500)
    min_confidence: float = Field(default=0.70, ge=0.0, le=1.0)


class GrabFrameRequest(BaseModel):
    """FFmpeg timestamp frame extraction request."""

    timestamp_sec: float | None = Field(default=None, ge=0.0)


def _find_preview_artwork(
    item: MediaItemRecord,
    override: ManualOverrideRecord | None,
    config: AppConfig,
) -> Path | None:
    if override and override.poster_path:
        ov_path = Path(override.poster_path)
        if ov_path.is_file() and is_artwork_path_allowed(ov_path, config):
            return ov_path

    if item.target_files_json:
        for raw in item.target_files_json:
            cand = Path(raw)
            if cand.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp"} and (
                "poster" in cand.stem.lower() or "cover" in cand.stem.lower()
            ):
                if cand.is_file() and is_artwork_path_allowed(cand, config):
                    return cand

    if item.target_dir:
        tdir = Path(item.target_dir)
        for name in (
            "poster.jpg",
            "poster.png",
            "poster.webp",
            "cover.jpg",
            "cover.png",
            "cover.webp",
        ):
            cand = tdir / name
            if cand.is_file() and is_artwork_path_allowed(cand, config):
                return cand

    unit = reconstruct_unit(item)
    if unit.poster_src and unit.poster_src.is_file() and is_artwork_path_allowed(unit.poster_src, config):
        return unit.poster_src
    return None


def _serialize_item_summary(
    item: MediaItemRecord,
    state: AppState,
) -> dict[str, Any]:
    override = state.db.get_override(item.source_key)
    art_path = _find_preview_artwork(item, override, state.config)
    data = item.model_dump(mode="json")
    data["artwork_url"] = f"/api/artwork/{encode_artwork_key(art_path)}" if art_path else None
    return data


@router.get("/items")
async def list_items(
    category: MediaCategory | None = None,
    status_filter: str | None = Query(default=None, alias="status"),
    review_reason: str | None = None,
    q: str | None = None,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
    state: AppState = Depends(get_state),
) -> dict[str, Any]:
    """List paginated media items filtered by category, status, review reason, or text query."""
    items, total = state.db.list_media_items(
        category=category,
        status=status_filter,
        review_reason=review_reason,
        query=q,
        page=page,
        page_size=page_size,
    )
    return {
        "items": [_serialize_item_summary(it, state) for it in items],
        "total": total,
        "page": page,
        "page_size": page_size,
    }


@router.post("/items/batch-approve")
async def batch_approve_items(
    body: BatchApproveRequest,
    state: AppState = Depends(get_state),
) -> dict[str, Any]:
    """Batch-approve items whose top candidate meets min_confidence and sync immediately."""
    res = await state.orchestrator.batch_approve(
        body.item_ids,
        min_confidence=body.min_confidence,
        auto_sync=True,
    )
    return res.model_dump(mode="json")


@router.get("/items/{item_id}")
async def get_item_detail(
    item_id: int,
    state: AppState = Depends(get_state),
) -> dict[str, Any]:
    """Return full inspection payload including probe metadata, candidates, override, and NFO XML."""
    item = state.db.get_media_item(item_id)
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Item not found")

    override = state.db.get_override(item.source_key)
    art_path = _find_preview_artwork(item, override, state.config)
    parsed_raw = item.parsed_json or {}
    matched_raw = item.matched_json or {}

    return {
        **item.model_dump(mode="json"),
        "parsed": parsed_raw,
        "probe_info": parsed_raw.get("probe") or {},
        "candidates": matched_raw.get("candidates") or [],
        "selected": matched_raw.get("selected"),
        "override": override.model_dump(mode="json") if override else None,
        "nfo_preview": state.orchestrator.preview_nfo_xml(item_id),
        "artwork_url": f"/api/artwork/{encode_artwork_key(art_path)}" if art_path else None,
    }


@router.post("/items/{item_id}/search")
async def search_item_candidates(
    item_id: int,
    body: SearchRequest,
    state: AppState = Depends(get_state),
) -> dict[str, Any]:
    """Run live multi-provider search for the Review Workbench candidate picker."""
    item = state.db.get_media_item(item_id)
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Item not found")

    candidates = await state.orchestrator.re_search_item(
        item_id,
        body.query,
        category=body.category,
        provider_filter=body.provider,
        bypass_cache=body.bypass_cache,
    )
    return {"candidates": [c.model_dump(mode="json") for c in candidates]}


@router.post("/items/{item_id}/approve")
async def approve_item(
    item_id: int,
    body: ApprovePayload,
    state: AppState = Depends(get_state),
) -> dict[str, Any]:
    """Persist manual override/aliases and hardlink + write NFO/artwork immediately."""
    updated = await state.orchestrator.approve_item(item_id, body, auto_sync=True)
    if updated is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Item not found")
    return _serialize_item_summary(updated, state)


@router.post("/items/{item_id}/ignore")
async def ignore_item(
    item_id: int,
    state: AppState = Depends(get_state),
) -> dict[str, Any]:
    """Mark a media item ignored and clean any managed target links without touching sources."""
    updated = await state.orchestrator.ignore_item(item_id)
    if updated is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Item not found")
    return _serialize_item_summary(updated, state)


@router.post("/items/{item_id}/grab-frame")
async def grab_item_frame(
    item_id: int,
    body: GrabFrameRequest | None = None,
    state: AppState = Depends(get_state),
) -> dict[str, Any]:
    """Capture an FFmpeg preview JPEG frame inside data_dir/previews and return its artwork URL."""
    item = state.db.get_media_item(item_id)
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Item not found")

    ts = body.timestamp_sec if body else None
    preview = state.orchestrator.grab_frame_preview(item_id, timestamp_sec=ts)
    if preview is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Failed to grab video frame via ffmpeg",
        )
    key = encode_artwork_key(preview)
    return {
        "preview_key": key,
        "preview_path": str(preview),
        "artwork_url": f"/api/artwork/{key}",
        "timestamp_sec": ts,
    }


@router.post("/items/{item_id}/upload-poster")
async def upload_item_poster(
    item_id: int,
    file: UploadFile = File(...),
    state: AppState = Depends(get_state),
) -> dict[str, Any]:
    """Validate and save a custom JPEG/PNG/WEBP poster image inside data_dir/custom_art."""
    item = state.db.get_media_item(item_id)
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Item not found")

    raw = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(raw) > MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail="Uploaded poster exceeds 10 MiB limit",
        )

    try:
        with Image.open(io.BytesIO(raw)) as probe_img:
            probe_img.verify()
        with Image.open(io.BytesIO(raw)) as img:
            fmt = (img.format or "").upper()
            if fmt not in {"JPEG", "PNG", "WEBP"}:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Only JPEG, PNG, or WEBP images are supported",
                )
            ext = "jpg" if fmt == "JPEG" else fmt.lower()
            dest = state.config.data_dir / "custom_art" / f"item_{item_id}_poster.{ext}"
            dest.parent.mkdir(parents=True, exist_ok=True)
            out_img = img.convert("RGB") if fmt == "JPEG" and img.mode not in ("RGB", "L") else img
            save_kwargs: dict[str, Any] = {"quality": 92} if fmt == "JPEG" else {}
            out_img.save(dest, format=fmt, **save_kwargs)
    except HTTPException:
        raise
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or corrupted image file",
        ) from exc

    key = encode_artwork_key(dest)
    return {
        "preview_key": key,
        "poster_path": str(dest),
        "artwork_url": f"/api/artwork/{key}",
    }


@router.get("/artwork/{key}")
async def serve_artwork(
    key: str,
    state: AppState = Depends(get_state),
) -> FileResponse:
    """Safely serve an allowlisted local/cached poster or frame preview image."""
    resolved = resolve_safe_artwork_path(key, state.config)
    media_type, _ = mimetypes.guess_type(resolved.name)
    return FileResponse(
        resolved,
        media_type=media_type or "image/jpeg",
        headers={"Cache-Control": "private, max-age=300"},
    )
