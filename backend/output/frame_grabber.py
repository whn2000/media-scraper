"""Smart multi-point ffmpeg frame grabber avoiding black intro/fade frames."""

from __future__ import annotations

import os
import subprocess
import tempfile
from pathlib import Path

from PIL import Image, ImageStat

from backend.scanner.bdmv import find_main_m2ts, is_bdmv_root
from backend.scanner.probe import probe_media


def score_frame_image(image_path: Path) -> float:
    """Score frame visual richness (penalizing near-black/solid frames)."""
    with Image.open(image_path) as raw:
        rgb = raw.convert("RGB")
        luma_stat = ImageStat.Stat(rgb.convert("L"))
        rgb_stat = ImageStat.Stat(rgb)
        mean_luma = float(luma_stat.mean[0])
        rgb_std = sum(float(s) for s in rgb_stat.stddev) / 3.0
    if mean_luma < 15.0:
        return mean_luma * 0.1
    return rgb_std + (mean_luma * 0.25)


def _extract_single_frame(video_path: Path, out_jpg: Path, timestamp_sec: float) -> bool:
    cmd = [
        "ffmpeg",
        "-y",
        "-ss",
        f"{max(0.0, timestamp_sec):.3f}",
        "-i",
        str(video_path),
        "-frames:v",
        "1",
        "-q:v",
        "2",
        str(out_jpg),
    ]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            check=False,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return False
    return proc.returncode == 0 and out_jpg.is_file() and out_jpg.stat().st_size > 0


def _save_resized_jpeg(src_jpg: Path, dst_path: Path, max_width: int) -> None:
    dst_path.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
    with Image.open(src_jpg) as img:
        rgb = img.convert("RGB")
        if rgb.width > max_width:
            new_h = int(rgb.height * (max_width / rgb.width))
            rgb = rgb.resize((max_width, max(new_h, 1)), Image.Resampling.LANCZOS)
        rgb.save(dst_path, format="JPEG", quality=92)
    try:
        os.chmod(dst_path, 0o644)
    except OSError:
        pass


def grab_frame(
    video_path: Path,
    dst_path: Path,
    *,
    timestamp_sec: float | None = None,
    duration_sec: float | None = None,
    max_width: int = 1280,
    dry_run: bool = False,
) -> bool:
    """Capture an exact or highest-variance non-black video frame as JPEG poster."""
    target_vid = find_main_m2ts(video_path) if is_bdmv_root(video_path) else video_path
    if target_vid is None or not target_vid.is_file() or target_vid.suffix.lower() == ".iso":
        return False
    if dry_run:
        return True

    if timestamp_sec is not None:
        timestamps = [max(0.0, float(timestamp_sec))]
    else:
        dur = duration_sec
        if dur is None:
            info = probe_media(target_vid)
            dur = info.duration_sec if info else None
        if dur and dur > 1.0:
            timestamps = [
                min(max(0.2, dur * ratio), max(0.2, dur - 0.1)) for ratio in (0.15, 0.30, 0.50, 0.65)
            ]
        else:
            timestamps = [1.0, 3.0, 8.0]

    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_root = Path(tmp_dir)
        best_path: Path | None = None
        best_score = -1.0
        for idx, ts in enumerate(timestamps):
            cand = tmp_root / f"frame_{idx}.jpg"
            if not _extract_single_frame(target_vid, cand, ts):
                continue
            try:
                sc = score_frame_image(cand)
            except Exception:
                continue
            if sc > best_score:
                best_score = sc
                best_path = cand

        if best_path is None:
            return False
        _save_resized_jpeg(best_path, dst_path, max_width=max_width)
    return True
