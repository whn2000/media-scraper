"""ffprobe JSON metadata wrapper with SQLite caching and graceful fallback."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

from backend.core.db import Database
from backend.scanner.bdmv import find_main_m2ts, is_bdmv_root
from backend.scanner.models import ProbeInfo


def _detect_hdr(stream: dict) -> str | None:
    side_data = json.dumps(stream.get("side_data_list", [])).lower()
    if "dovi" in side_data or "dolby vision" in side_data:
        return "DV"
    transfer = str(stream.get("color_transfer", "")).lower()
    if transfer in {"smpte2084", "arib-std-b67"}:
        return "HDR10"
    return None


def _parse_ffprobe_json(payload: dict) -> ProbeInfo:
    fmt = payload.get("format") or {}
    duration_raw = fmt.get("duration")
    duration_sec = float(duration_raw) if duration_raw not in (None, "", "N/A") else None

    video_codec: str | None = None
    audio_codec: str | None = None
    width: int | None = None
    height: int | None = None
    hdr_type: str | None = None

    for stream in payload.get("streams") or []:
        stype = stream.get("codec_type")
        if stype == "video" and video_codec is None:
            video_codec = stream.get("codec_name")
            width = stream.get("width")
            height = stream.get("height")
            hdr_type = _detect_hdr(stream)
        elif stype == "audio" and audio_codec is None:
            audio_codec = stream.get("codec_name")

    return ProbeInfo(
        duration_sec=duration_sec,
        width=width,
        height=height,
        video_codec=video_codec,
        audio_codec=audio_codec,
        hdr_type=hdr_type,
    )


def probe_media(path: Path, db: Database | None = None, timeout: float = 10.0) -> ProbeInfo | None:
    """Probe a video file (or BDMV main m2ts) via ffprobe, caching by size and mtime_ns."""
    target = find_main_m2ts(path) if is_bdmv_root(path) else path
    if target is None or not target.is_file():
        return None
    if target.suffix.lower() == ".iso":
        return None

    try:
        st = os.stat(target)
    except OSError:
        return None

    cache_key = f"ffprobe:{target.resolve(strict=False)}:{st.st_size}:{st.st_mtime_ns}"
    if db is not None:
        cached = db.get_cache(cache_key, ignore_expiry=True)
        if cached is not None and isinstance(cached.response_json, dict):
            return ProbeInfo.model_validate(cached.response_json)

    cmd = [
        "ffprobe",
        "-v",
        "quiet",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(target),
    ]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return None

    if proc.returncode != 0 or not (proc.stdout or "").strip():
        return None

    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return None

    info = _parse_ffprobe_json(payload)
    if db is not None:
        db.set_cache(cache_key, "ffprobe", str(target), info.model_dump(mode="json"), ttl_days=None)
    return info
