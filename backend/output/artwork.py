"""Artwork resolution priority pipeline (custom -> local hardlink -> online -> ffmpeg)."""

from __future__ import annotations

import hashlib
import io
import os
from pathlib import Path

from PIL import Image
from pydantic import BaseModel

from backend.core.hardlink import safe_hardlink
from backend.output.frame_grabber import grab_frame
from backend.output.layout import PlannedOutput
from backend.providers.http_client import ProviderHttpClient
from backend.scanner.models import DiscoveredUnit


class ArtworkResult(BaseModel):
    """Resolved artwork target paths and selected source type."""

    poster_path: Path | None = None
    fanart_path: Path | None = None
    source: str = "none"


def _validate_image_bytes(raw: bytes) -> str | None:
    if len(raw) <= 2048:
        return None
    try:
        with Image.open(io.BytesIO(raw)) as img:
            img.verify()
            fmt = (img.format or "").upper()
        if fmt == "PNG":
            return ".png"
        if fmt in {"JPEG", "JPG"}:
            return ".jpg"
    except Exception:
        return None
    return None


def _copy_verified_image(src: Path, dst_stem: Path, *, dry_run: bool) -> Path | None:
    if not src.is_file():
        return None
    try:
        raw = src.read_bytes()
    except OSError:
        return None
    ext = _validate_image_bytes(raw)
    if ext is None:
        return None
    dst = dst_stem.with_suffix(ext)
    if dry_run:
        return dst
    dst.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
    dst.write_bytes(raw)
    try:
        os.chmod(dst, 0o644)
    except OSError:
        pass
    return dst


async def _fetch_online_image(
    url: str,
    dst_stem: Path,
    *,
    client: ProviderHttpClient | None,
    cache_dir: Path | None,
    dry_run: bool,
) -> Path | None:
    if client is None and cache_dir is None:
        return None
    url_hash = hashlib.sha256(url.encode("utf-8")).hexdigest()[:24]
    if cache_dir is not None:
        for ext in (".jpg", ".png"):
            cached = cache_dir / f"{url_hash}{ext}"
            if cached.is_file():
                res = _copy_verified_image(cached, dst_stem, dry_run=dry_run)
                if res is not None:
                    return res

    if client is None:
        return None
    try:
        raw = await client.get_bytes("artwork", url)
    except Exception:
        return None

    ext = _validate_image_bytes(raw)
    if ext is None:
        return None
    if cache_dir is not None and not dry_run:
        cache_dir.mkdir(parents=True, exist_ok=True, mode=0o755)
        (cache_dir / f"{url_hash}{ext}").write_bytes(raw)
    dst = dst_stem.with_suffix(ext)
    if dry_run:
        return dst
    dst.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
    dst.write_bytes(raw)
    try:
        os.chmod(dst, 0o644)
    except OSError:
        pass
    return dst


async def resolve_artwork(
    unit: DiscoveredUnit,
    planned: PlannedOutput,
    *,
    custom_poster_path: Path | None = None,
    custom_fanart_path: Path | None = None,
    online_poster_url: str | None = None,
    online_backdrop_url: str | None = None,
    frame_timestamp_sec: float | None = None,
    enable_frame_grab: bool = True,
    client: ProviderHttpClient | None = None,
    cache_dir: Path | None = None,
    allowed_target_root: Path,
    dry_run: bool = False,
) -> ArtworkResult:
    """Resolve poster and optional fanart strictly following priority hierarchy."""
    poster_path: Path | None = None
    source = "none"

    if custom_poster_path is not None:
        poster_path = _copy_verified_image(custom_poster_path, planned.poster_stem, dry_run=dry_run)
        if poster_path is not None:
            source = "custom"

    if poster_path is None and unit.poster_src is not None and unit.poster_src.is_file():
        ext = unit.poster_src.suffix.lower() or ".jpg"
        dst = planned.poster_stem.with_suffix(ext)
        safe_hardlink(unit.poster_src, dst, allowed_target_root, dry_run=dry_run)
        poster_path = dst
        source = "local_hardlink"

    if poster_path is None and online_poster_url:
        poster_path = await _fetch_online_image(
            online_poster_url,
            planned.poster_stem,
            client=client,
            cache_dir=cache_dir,
            dry_run=dry_run,
        )
        if poster_path is not None:
            source = "online"

    if poster_path is None and enable_frame_grab:
        dst_jpg = planned.poster_stem.with_suffix(".jpg")
        dur = unit.probe.duration_sec if unit.probe else None
        if grab_frame(
            unit.source_path,
            dst_jpg,
            timestamp_sec=frame_timestamp_sec,
            duration_sec=dur,
            dry_run=dry_run,
        ):
            poster_path = dst_jpg
            source = "frame_grab"

    fanart_path: Path | None = None
    if planned.fanart_stem is not None:
        if custom_fanart_path is not None:
            fanart_path = _copy_verified_image(custom_fanart_path, planned.fanart_stem, dry_run=dry_run)
        if fanart_path is None and unit.fanart_src is not None and unit.fanart_src.is_file():
            fext = unit.fanart_src.suffix.lower() or ".jpg"
            fdst = planned.fanart_stem.with_suffix(fext)
            safe_hardlink(unit.fanart_src, fdst, allowed_target_root, dry_run=dry_run)
            fanart_path = fdst
        if fanart_path is None and online_backdrop_url:
            fanart_path = await _fetch_online_image(
                online_backdrop_url,
                planned.fanart_stem,
                client=client,
                cache_dir=cache_dir,
                dry_run=dry_run,
            )

    return ArtworkResult(poster_path=poster_path, fanart_path=fanart_path, source=source)
