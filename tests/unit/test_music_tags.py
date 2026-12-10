"""Unit tests for safe music tagging, CoW break, layout planning, and Navidrome REST client."""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
import respx
from mutagen.flac import FLAC, Padding, Picture
from mutagen.id3 import ID3, TXXX
from PIL import Image

from backend.core.models import DiscRole, LinkKind, MediaCategory
from backend.output.nfo import NfoData
from backend.scanner.models import DiscoveredUnit


def _ffmpeg_bin() -> str:
    exe = shutil.which("ffmpeg")
    if not exe:
        pytest.skip("ffmpeg not installed in PATH")
    return exe


def _make_flac(path: Path, *, with_padding: bool) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            _ffmpeg_bin(),
            "-y",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=0.4",
            "-c:a",
            "flac",
            str(path),
        ],
        check=True,
    )
    audio = FLAC(path)
    audio.clear()
    audio["TITLE"] = ["Test Track"]
    audio["ARTIST"] = ["Test Artist"]
    if with_padding:
        # Ensure generous 4096-byte PADDING block
        audio.metadata_blocks = [b for b in audio.metadata_blocks if b.code != 1]
        pad = Padding()
        pad.length = 4096
        audio.metadata_blocks.append(pad)
        audio.save(padding=lambda _info: 4096)
    else:
        # Strip all PADDING blocks to test 0-padding protection
        audio.metadata_blocks = [b for b in audio.metadata_blocks if b.code != 1]
        audio.save(padding=lambda _info: 0)


def _make_mp3(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            _ffmpeg_bin(),
            "-y",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=0.4",
            "-c:a",
            "libmp3lame",
            str(path),
        ],
        check=True,
    )


def test_flac_padding_guard_preserves_audio_offset_and_skips_low_padding(tmp_path: Path) -> None:
    from backend.output.music_tags import flac_padding_info, save_flac_inplace_checked

    allowed_root = tmp_path / "link" / "music"
    padded = allowed_root / "YOASOBI" / "Idol" / "01.flac"
    zero_pad = allowed_root / "YOASOBI" / "Idol" / "02.flac"
    _make_flac(padded, with_padding=True)
    _make_flac(zero_pad, with_padding=False)

    _, pre_pad, pre_offset = flac_padding_info(padded)
    assert pre_pad >= 4096
    assert pre_offset > 0

    tags = {"ALBUM": ["アイドル"], "ARTIST": ["YOASOBI"], "DATE": ["2023"]}
    st = save_flac_inplace_checked(
        padded,
        tags,
        allowed_roots=[allowed_root],
        allow_rewrite=False,
        require_reflink=False,
    )
    assert st == "updated_inplace"
    _, _, post_offset = flac_padding_info(padded)
    assert post_offset == pre_offset  # audio frames untouched

    reloaded = FLAC(padded)
    assert reloaded["album"] == ["アイドル"]
    assert reloaded["artist"] == ["YOASOBI"]

    # Second identical write is a clean no-op
    assert (
        save_flac_inplace_checked(
            padded,
            tags,
            allowed_roots=[allowed_root],
            allow_rewrite=False,
            require_reflink=False,
        )
        == "unchanged"
    )

    # Zero-padding FLAC must NOT rewrite audio frames when allow_rewrite=False
    _, z_pad, z_offset = flac_padding_info(zero_pad)
    assert z_pad == 0
    long_title = ("Very Long Album Title " * 6).strip()
    big_tags = {"ALBUM": [long_title], "COMMENT": ["X" * 120]}
    st_zero = save_flac_inplace_checked(
        zero_pad,
        big_tags,
        allowed_roots=[allowed_root],
        allow_rewrite=False,
        require_reflink=False,
    )
    assert st_zero == "skipped_low_padding"
    assert flac_padding_info(zero_pad)[2] == z_offset

    # With allow_rewrite=True (dirty budget mode), rewrites and adds >= 1024 padding
    st_rewritten = save_flac_inplace_checked(
        zero_pad,
        big_tags,
        allowed_roots=[allowed_root],
        allow_rewrite=True,
        require_reflink=False,
    )
    assert st_rewritten == "rewritten_padded"
    assert flac_padding_info(zero_pad)[1] >= 1024
    assert FLAC(zero_pad)["album"] == [long_title]

    # delete_keys strips stale shifted tags in place without changing audio offset
    fl_del = FLAC(padded)
    fl_del["musicbrainz_artistid"] = ["stale-mbid"]
    fl_del.save(padding=lambda info: max(0, info.padding))
    _, _, off_before_del = flac_padding_info(padded)
    assert (
        save_flac_inplace_checked(
            padded,
            tags,
            allowed_roots=[allowed_root],
            delete_keys={"MUSICBRAINZ_ARTISTID"},
            require_reflink=False,
        )
        == "updated_inplace"
    )
    assert flac_padding_info(padded)[2] == off_before_del
    assert "musicbrainz_artistid" not in FLAC(padded)


def test_break_cow_and_path_allowlist_and_headroom(tmp_path: Path) -> None:
    from backend.output.music_tags import break_cow_if_needed, check_drive_headroom

    src_media = tmp_path / "media" / "music" / "Artist" / "01.flac"
    allowed_root = tmp_path / "link" / "music"
    dst_link = allowed_root / "Artist" / "01.flac"
    _make_flac(src_media, with_padding=True)
    dst_link.parent.mkdir(parents=True, exist_ok=True)
    os.link(src_media, dst_link)
    assert dst_link.stat().st_nlink == 2

    # Must NEVER touch source /media/music paths or outside allowlist
    with pytest.raises(PermissionError):
        break_cow_if_needed(src_media, [allowed_root], require_reflink=False)
    outside = tmp_path / "other" / "01.flac"
    outside.parent.mkdir(parents=True)
    outside.write_bytes(b"x")
    with pytest.raises(PermissionError):
        break_cow_if_needed(outside, [allowed_root], require_reflink=False)

    # Non-reflink fallback breaks link cleanly on NTFS while preserving source
    src_bytes = src_media.read_bytes()
    src_stat_before = (src_media.stat().st_dev, src_media.stat().st_ino)
    assert break_cow_if_needed(dst_link, [allowed_root], require_reflink=False) is True
    assert dst_link.stat().st_nlink == 1
    assert src_media.stat().st_nlink == 1
    assert (dst_link.stat().st_dev, dst_link.stat().st_ino) != src_stat_before
    assert src_media.read_bytes() == src_bytes

    # Btrfs reflink mode invokes `cp --reflink=always` when st_nlink > 1
    dst2 = allowed_root / "Artist" / "02.flac"
    os.link(src_media, dst2)
    with patch("backend.output.music_tags.subprocess.run") as mock_run:
        mock_run.return_value = subprocess.CompletedProcess([], 1, "", "not btrfs")
        with pytest.raises(RuntimeError):
            break_cow_if_needed(dst2, [allowed_root], require_reflink=True)
        cmd = mock_run.call_args.args[0]
        assert cmd[:3] == ["cp", "--reflink=always", "--preserve=mode,timestamps"]

    # Free space guard aborts below 850 GiB
    with patch("backend.output.music_tags.shutil.disk_usage") as mock_du:
        mock_du.return_value = (1000 * 1024**3, 200 * 1024**3, 800 * 1024**3)
        with pytest.raises(RuntimeError, match="850"):
            check_drive_headroom([str(tmp_path)], min_free_gb=850.0)
        mock_du.return_value = (2000 * 1024**3, 100 * 1024**3, 900 * 1024**3)
        res = check_drive_headroom([str(tmp_path)], min_free_gb=850.0)
        assert res[str(tmp_path)] == 900 * 1024**3


def test_mp3_tags_and_cover_resize_and_embedded_extract(tmp_path: Path) -> None:
    from backend.output.music_tags import (
        extract_embedded_flac_cover,
        save_mp3_or_m4a_tags,
        validate_and_resize_cover,
    )

    allowed_root = tmp_path / "link" / "music"
    mp3 = allowed_root / "YOASOBI" / "Idol" / "01.mp3"
    _make_mp3(mp3)

    ok = save_mp3_or_m4a_tags(
        mp3,
        allowed_roots=[allowed_root],
        album="アイドル",
        album_artist="YOASOBI (夜游)",
        album_artist_sort="YOASOBI",
        artist="YOASOBI",
        date="2023-04-12",
        genre="Anime / OST; J-Pop",
        catalog_number="XSCL-73",
        label="Sony Music",
        compilation=False,
        require_reflink=False,
    )
    assert ok is True
    id3 = ID3(mp3)
    assert str(id3["TALB"]) == "アイドル"
    assert str(id3["TPE2"]) == "YOASOBI (夜游)"
    assert str(id3["TSO2"]) == "YOASOBI"
    assert str(id3["TCON"]) == "Anime / OST; J-Pop"
    assert str(id3["TPUB"]) == "Sony Music"
    assert str(id3["TXXX:CATALOGNUMBER"]) == "XSCL-73"

    # delete_txxx removes stale MusicBrainz Artist Id on MP3
    id3_pre = ID3(mp3)
    id3_pre["TXXX:MusicBrainz Artist Id"] = TXXX(encoding=3, desc="MusicBrainz Artist Id", text="stale-id")
    id3_pre.save(mp3, v2_version=3)
    assert (
        save_mp3_or_m4a_tags(
            mp3,
            allowed_roots=[allowed_root],
            album="アイドル",
            delete_txxx={"MusicBrainz Artist Id"},
            require_reflink=False,
        )
        is True
    )
    assert "TXXX:MusicBrainz Artist Id" not in ID3(mp3)

    raw_img = tmp_path / "raw_cover.png"
    Image.new("RGB", (2000, 2000), (120, 40, 200)).save(raw_img)
    dst_jpg = allowed_root / "YOASOBI" / "Idol" / "cover.jpg"
    assert validate_and_resize_cover(raw_img, dst_jpg, max_px=1600) is True
    with Image.open(dst_jpg) as im:
        assert im.size == (1600, 1600)

    flac_dir = tmp_path / "embedded_src"
    flac_file = flac_dir / "01.flac"
    _make_flac(flac_file, with_padding=True)
    fl = FLAC(flac_file)
    pic = Picture()
    pic.type = 3
    pic.mime = "image/jpeg"
    pic.data = dst_jpg.read_bytes()
    fl.add_picture(pic)
    fl.save()
    extracted = tmp_path / "extracted_cover.jpg"
    assert extract_embedded_flac_cover(flac_dir, extracted, max_px=1600) is True
    assert extracted.exists() and extracted.stat().st_size > 100


def test_plan_music_layout_album_and_singles(tmp_path: Path) -> None:
    from backend.output.layout import plan_layout, plan_music_layout

    drive = tmp_path / "hc620"
    src_music = drive / "media" / "music"
    dst_music = drive / "link" / "music"

    alb_dir = src_music / "YOASOBI" / "[230621] アイドル"
    t1 = alb_dir / "01.flac"
    t2 = alb_dir / "02.flac"
    t1.parent.mkdir(parents=True)
    t1.write_bytes(b"a")
    t2.write_bytes(b"b")

    u_alb = DiscoveredUnit(
        source_key="music:alb",
        drive_root=drive,
        category=MediaCategory.MUSIC,
        disc_role=DiscRole.ALBUM,
        source_path=alb_dir,
        music_meta={
            "leaf_dirs": ["YOASOBI/[230621] アイドル"],
            "tracks": [{"path": str(t1)}, {"path": str(t2)}],
        },
    )
    meta = NfoData(kind="movie", title="アイドル", artists=["YOASOBI (夜游)"], album="アイドル")
    plan_alb = plan_layout(u_alb, meta, dst_music)
    assert plan_alb.target_dir == dst_music / "YOASOBI" / "[230621] アイドル"
    assert plan_alb.nfo_path is None
    assert plan_alb.poster_stem == plan_alb.target_dir / "cover"
    assert [lnk.target_path.name for lnk in plan_alb.links] == ["01.flac", "02.flac"]
    assert all(lnk.kind == LinkKind.MEDIA for lnk in plan_alb.links)

    single = src_music / "01_01_KICK BACK  (Hudson Mohawke Remix).flac"
    single.write_bytes(b"s")
    u_single = DiscoveredUnit(
        source_key="music:single",
        drive_root=drive,
        category=MediaCategory.MUSIC,
        disc_role=DiscRole.SINGLE_TRACK,
        source_path=single,
    )
    plan_s = plan_music_layout(u_single, meta, dst_music)
    assert plan_s.target_dir == dst_music / "_Singles" / "01_01_KICK BACK  (Hudson Mohawke Remix)"
    assert plan_s.links[0].target_path == plan_s.target_dir / "01_01_KICK BACK  (Hudson Mohawke Remix).flac"


@pytest.mark.asyncio
async def test_navidrome_subsonic_client_auth_and_proxy_bypass() -> None:
    from backend.output.navidrome import NavidromeClient

    client = NavidromeClient("http://127.0.0.1:4533", "admin", "secret123")
    assert client.configured is True
    try:
        with respx.mock(assert_all_called=True) as mock_http:
            ping_route = mock_http.get("http://127.0.0.1:4533/rest/ping").mock(
                return_value=httpx.Response(
                    200,
                    json={
                        "subsonic-response": {
                            "status": "ok",
                            "version": "1.16.1",
                            "type": "navidrome",
                            "serverVersion": "0.53.3",
                        }
                    },
                )
            )
            scan_route = mock_http.get("http://127.0.0.1:4533/rest/startScan").mock(
                return_value=httpx.Response(
                    200,
                    json={"subsonic-response": {"status": "ok", "scanStatus": {"scanning": True}}},
                )
            )

            st = await client.health_check()
            assert st.ok is True
            assert st.server_version == "0.53.3"
            assert st.type == "navidrome"

            params = dict(ping_route.calls[0].request.url.params)
            assert params["u"] == "admin"
            assert params["f"] == "json"
            expected_t = hashlib.md5(("secret123" + params["s"]).encode("utf-8")).hexdigest()
            assert params["t"] == expected_t

            assert await client.start_scan() is True
            assert await client.start_scan(full_scan=True) is True
            assert dict(scan_route.calls[1].request.url.params)["fullScan"] == "true"
            assert scan_route.call_count == 2
    finally:
        await client.aclose()
