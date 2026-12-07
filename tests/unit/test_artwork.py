"""Unit tests for artwork resolution priority and real ffmpeg smart frame grabbing."""

from __future__ import annotations

import io
import os
import subprocess
from pathlib import Path

import httpx
import pytest
import respx
from PIL import Image, ImageStat

from backend.core import MediaCategory
from backend.output.artwork import resolve_artwork
from backend.output.frame_grabber import grab_frame
from backend.output.layout import plan_mv_layout
from backend.output.nfo import NfoData
from backend.providers.http_client import ProviderHttpClient
from backend.scanner.models import DiscoveredUnit


def _jpeg_bytes(color: tuple[int, int, int] = (20, 120, 220), size: tuple[int, int] = (400, 400)) -> bytes:
    buf = io.BytesIO()
    img = Image.new("RGB", size, color=color)
    # Draw stripes so file size > 2048 bytes reliably
    for x in range(0, size[0], 4):
        for y in range(0, size[1], 4):
            img.putpixel((x, y), ((x * 7) % 255, (y * 11) % 255, color[2]))
    img.save(buf, format="JPEG", quality=95)
    return buf.getvalue()


def _create_black_then_colorbars_mp4(dst: Path) -> None:
    """Create a 3s MP4 where [0..1s] is solid black and [1..3s] is smptebars."""
    cmd = [
        "ffmpeg",
        "-y",
        "-f",
        "lavfi",
        "-i",
        "color=c=black:s=640x360:d=1",
        "-f",
        "lavfi",
        "-i",
        "smptebars=s=640x360:d=2",
        "-filter_complex",
        "[0:v][1:v]concat=n=2:v=1:a=0[v]",
        "-map",
        "[v]",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        str(dst),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30, check=False)
    assert proc.returncode == 0, f"ffmpeg fixture generation failed: {proc.stderr}"


@pytest.mark.asyncio
async def test_artwork_priority_custom_local_online_and_invalid_payload_rejection(tmp_path: Path) -> None:
    target_root = tmp_path / "link" / "mv"
    src_dir = tmp_path / "mv"
    src_dir.mkdir(parents=True)
    vid = src_dir / "song.mkv"
    vid.write_bytes(b"vid")
    local_poster = src_dir / "cover.jpg"
    local_poster.write_bytes(_jpeg_bytes())
    custom_poster = tmp_path / "custom" / "my_poster.jpg"
    custom_poster.parent.mkdir(parents=True)
    custom_poster.write_bytes(_jpeg_bytes((200, 50, 50)))

    unit = DiscoveredUnit(
        source_key="mv:1",
        drive_root=tmp_path,
        category=MediaCategory.MV,
        source_path=vid,
        poster_src=local_poster,
    )
    planned = plan_mv_layout(
        unit, NfoData(kind="musicvideo", title="Song", artists=["Artist"], year=2024), target_root
    )

    # 1. Custom wins over local
    res_custom = await resolve_artwork(
        unit,
        planned,
        custom_poster_path=custom_poster,
        allowed_target_root=target_root,
    )
    assert res_custom.source == "custom"
    assert res_custom.poster_path is not None and res_custom.poster_path.exists()

    # 2. Local companion hardlinks with zero copy (st_nlink == 2)
    res_custom.poster_path.unlink()
    res_local = await resolve_artwork(
        unit,
        planned,
        allowed_target_root=target_root,
    )
    assert res_local.source == "local_hardlink"
    assert res_local.poster_path is not None
    assert os.stat(res_local.poster_path).st_nlink == 2
    assert os.stat(res_local.poster_path).st_ino == os.stat(local_poster).st_ino

    # 3. Online download validates via Pillow and rejects junk HTML
    res_local.poster_path.unlink()
    unit_no_local = unit.model_copy(update={"poster_src": None})
    async with ProviderHttpClient(min_intervals={"artwork": 0.0}) as client:
        with respx.mock() as mock_http:
            mock_http.get("https://img.test/bad.jpg").mock(
                return_value=httpx.Response(200, content=b"<html>404</html>")
            )
            res_bad = await resolve_artwork(
                unit_no_local,
                planned,
                online_poster_url="https://img.test/bad.jpg",
                client=client,
                cache_dir=tmp_path / "cache",
                allowed_target_root=target_root,
            )
            assert res_bad.poster_path is None

        valid_jpg = _jpeg_bytes()
        assert len(valid_jpg) > 2048
        with respx.mock() as mock_http2:
            mock_http2.get("https://img.test/good.jpg").mock(
                return_value=httpx.Response(200, content=valid_jpg)
            )
            res_online = await resolve_artwork(
                unit_no_local,
                planned,
                online_poster_url="https://img.test/good.jpg",
                client=client,
                cache_dir=tmp_path / "cache",
                allowed_target_root=target_root,
            )
            assert res_online.source == "online"
            assert res_online.poster_path is not None and res_online.poster_path.is_file()


@pytest.mark.asyncio
async def test_ffmpeg_smart_frame_grabber_skips_black_intro_and_supports_timestamp(tmp_path: Path) -> None:
    video = tmp_path / "mv" / "test_bars.mp4"
    video.parent.mkdir(parents=True)
    _create_black_then_colorbars_mp4(video)

    auto_out = tmp_path / "link" / "mv" / "Auto" / "Auto-poster.jpg"
    ok = grab_frame(video, auto_out, duration_sec=3.0)
    assert ok is True
    assert auto_out.is_file()
    with Image.open(auto_out) as img:
        mean_luma = sum(ImageStat.Stat(img.convert("L")).mean) / 1.0
        assert mean_luma > 30.0  # Must NOT select black intro frame

    # Explicit timestamp at 2.0s also works
    explicit_out = tmp_path / "link" / "mv" / "Manual" / "Manual-poster.jpg"
    assert grab_frame(video, explicit_out, timestamp_sec=2.0) is True
    assert explicit_out.is_file()
