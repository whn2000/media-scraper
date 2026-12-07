"""Unit tests for media discovery, BDMV boxset handling, and ffprobe caching."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.core import AppConfig, Database, DiscRole, MediaCategory
from backend.scanner.bdmv import is_audio_only_bonus_dir
from backend.scanner.discovery import discover_all, find_local_mv_poster
from backend.scanner.probe import probe_media


def _touch_bdmv(disc_root: Path, stream_bytes: bytes = b"M2TS") -> None:
    (disc_root / "BDMV" / "STREAM").mkdir(parents=True, exist_ok=True)
    (disc_root / "BDMV" / "index.bdmv").write_bytes(b"INDX")
    (disc_root / "BDMV" / "STREAM" / "00000.m2ts").write_bytes(stream_bytes)
    (disc_root / "CERTIFICATE").mkdir(parents=True, exist_ok=True)
    (disc_root / "CERTIFICATE" / "id.bdmv").write_bytes(b"CERT")


def test_discover_bd_multidisc_skips_bonus_cd_and_finds_remux_and_single_bdmv(
    tmp_config: AppConfig,
) -> None:
    drive_a = Path(tmp_config.drives[0])
    bd_root = drive_a / "bd"

    # 1. Single Remux
    remux = bd_root / "A.Chinese.Ghost.Story.1987.2160p.Blu-ray.Remux.mkv"
    remux.write_bytes(b"remux")

    # 2. Single BDMV
    single_bd = bd_root / "ONCE_UPON_A_TIME_IN_CHINA_IV_CC-KRUPPE"
    _touch_bdmv(single_bd)

    # 3. Multi-disc BDMV + Disc 3 audio bonus CD
    boxset = bd_root / "[BDMV][260909][Cosmic Princess Kaguya][特装限定版]"
    _touch_bdmv(boxset / "Disc 1" / "COSMIC_PRINCESS_KAGUYA")
    _touch_bdmv(boxset / "Disc 2" / "COSMIC_PRINCESS_KAGUYA")
    bonus_cd = boxset / "Disc 3" / "特典CD"
    bonus_cd.mkdir(parents=True)
    (bonus_cd / "01.flac").write_bytes(b"flac")
    (bonus_cd / "album.cue").write_text("FILE", encoding="utf-8")

    assert is_audio_only_bonus_dir(bonus_cd) is True

    units = discover_all(tmp_config, categories=[MediaCategory.BD], run_probe=False)
    assert len(units) == 4

    by_role = {u.disc_number or u.source_path.name: u for u in units}
    assert by_role[remux.name].disc_role == DiscRole.SINGLE
    assert by_role[single_bd.name].disc_role == DiscRole.BDMV
    assert by_role[1].disc_role == DiscRole.MULTI_DISC
    assert by_role[2].disc_role == DiscRole.MULTI_DISC
    assert all("特典CD" not in str(u.source_path) for u in units)


def test_discover_concerts_multiday_multiversion_and_multidisc(tmp_config: AppConfig) -> None:
    drive_a = Path(tmp_config.drives[0])
    live_root = drive_a / "media" / "live"

    # Noise dir "1" should be ignored if it contains no videos
    (live_root / "1").mkdir(parents=True)

    # Multi-day bundle with sibling art
    bundle = live_root / "Isekaijoucho ヰ世界情緒 2DAYS LIVE DAY-1「Flower Closet」DAY-2「Anima Rebirth」"
    (bundle / "イラスト").mkdir(parents=True)
    (bundle / "Isekaijoucho ヰ世界情緒 2DAYS LIVE DAY-1「Flower Closet」.mkv").write_bytes(b"d1")
    (bundle / "Isekaijoucho ヰ世界情緒 2DAYS LIVE DAY-1「Flower Closet」Fixed-angle 定点.mkv").write_bytes(
        b"d1f"
    )
    (bundle / "Isekaijoucho ヰ世界情緒 2DAYS LIVE DAY-2「Anima Rebirth」.mkv").write_bytes(b"d2")
    (bundle / "Isekaijoucho ヰ世界情緒 2DAYS LIVE DAY-2「Anima Rebirth」Fixed-angle 定点.mkv").write_bytes(
        b"d2f"
    )
    (bundle / "イラスト" / "Isekaijoucho ヰ世界情緒 2DAYS LIVE DAY-1「Flower Closet」.png").write_bytes(b"p1")
    (bundle / "イラスト" / "Isekaijoucho ヰ世界情緒 2DAYS LIVE DAY-2「Anima Rebirth」.png").write_bytes(b"p2")
    (
        bundle / "イラスト" / "Isekaijoucho ヰ世界情緒 2DAYS LIVE「Flower Closet」「Anima Rebirth」.png"
    ).write_bytes(b"bg")

    # Multi-disc concert
    md_dir = live_root / "中島みゆき コンサート「歌会 VOL.1」"
    md_dir.mkdir()
    (md_dir / "Disc 1.mkv").write_bytes(b"c1")
    (md_dir / "Disc 2.mkv").write_bytes(b"c2")

    # Root files sharing same concert (MKV + MP4 multi-version)
    (live_root / "花譜 3rd ONE-MAN LIVE「不可解参(想)」.mkv").write_bytes(b"v1")
    (live_root / "花譜 3rd ONE-MAN LIVE「不可解参(想)」.mp4").write_bytes(b"v2")

    units = discover_all(tmp_config, categories=[MediaCategory.CONCERTS], run_probe=False)
    # Expect: DAY-1, DAY-2, Miyuki multi-disc, plus 2 root versions (grouped or tagged)
    day1 = [u for u in units if "DAY-1" in u.display_name]
    day2 = [u for u in units if "DAY-2" in u.display_name]
    miyuki = [u for u in units if "歌会 VOL.1" in str(u.source_path)]
    assert len(day1) == 1
    assert len(day1[0].extra_files) == 1
    assert day1[0].poster_src is not None and "DAY-1" in day1[0].poster_src.name
    assert day1[0].fanart_src is not None
    assert len(day2) == 1
    assert day2[0].poster_src is not None and "DAY-2" in day2[0].poster_src.name
    assert len(miyuki) == 1
    assert miyuki[0].disc_role == DiscRole.MULTI_DISC
    assert len(miyuki[0].extra_files) == 1


def test_discover_mv_companion_poster_matching(tmp_config: AppConfig) -> None:
    drive_b = Path(tmp_config.drives[1])
    mv_root = drive_b / "mv"

    # Shared root image MUST NOT attach to root MV
    (mv_root / "random_root.jpg").write_bytes(b"img")
    root_mv = mv_root / "Eminem-Mockingbird.DVDRip.x264.AAC-CMCT.mkv"
    root_mv.write_bytes(b"mv0")
    assert find_local_mv_poster(mv_root, mv_root, root_mv.name) is None

    # Dedicated multi-image folder matches studio vs live vs outtakes
    ts_dir = mv_root / "泰勒·斯威夫特 甩掉烦恼 2014"
    ts_dir.mkdir()
    studio_mv = ts_dir / "[甩掉烦恼].Taylor Swift - Shake It Off.2014.1080p.x264.AAC-CMCT.mkv"
    awards_mv = ts_dir / "Taylor.Swift.Shake.It.Off.2014.MTV.Video.Music.Awards.1080p.mkv"
    outtake_mv = ts_dir / "[甩掉烦恼花絮1]Shake.It.Off.Outtakes.Video.#1.mkv"
    studio_mv.write_bytes(b"s")
    awards_mv.write_bytes(b"a")
    outtake_mv.write_bytes(b"o")
    (ts_dir / "Shake It Off.jpg").write_bytes(b"ps")
    (ts_dir / "Shake It Off Awards Live.jpg").write_bytes(b"pa")
    (ts_dir / "Shake It Off Outtakes.jpg").write_bytes(b"po")

    assert find_local_mv_poster(ts_dir, mv_root, studio_mv.name).name == "Shake It Off.jpg"
    assert find_local_mv_poster(ts_dir, mv_root, awards_mv.name).name == "Shake It Off Awards Live.jpg"
    assert find_local_mv_poster(ts_dir, mv_root, outtake_mv.name).name == "Shake It Off Outtakes.jpg"


def test_probe_media_caches_and_handles_missing_ffprobe(
    tmp_path: Path, test_db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    sample = tmp_path / "clip.mkv"
    sample.write_bytes(b"fake-video-bytes")

    calls = 0

    def fake_run(*args: object, **kwargs: object) -> SimpleNamespace:
        nonlocal calls
        calls += 1
        payload = {
            "format": {"duration": "234.5"},
            "streams": [
                {
                    "codec_type": "video",
                    "codec_name": "hevc",
                    "width": 3840,
                    "height": 2160,
                    "color_transfer": "smpte2084",
                },
                {"codec_type": "audio", "codec_name": "flac"},
            ],
        }
        return SimpleNamespace(returncode=0, stdout=json.dumps(payload), stderr="")

    monkeypatch.setattr("subprocess.run", fake_run)
    info1 = probe_media(sample, db=test_db)
    info2 = probe_media(sample, db=test_db)
    assert info1 is not None and info2 is not None
    assert info1.duration_sec == 234.5
    assert info1.video_codec == "hevc"
    assert info1.width == 3840
    assert info1.hdr_type == "HDR10"
    assert calls == 1  # Second read served from SQLite cache

    # Missing ffprobe returns None gracefully
    def raise_missing(*args: object, **kwargs: object) -> None:
        raise FileNotFoundError("ffprobe not found")

    other = tmp_path / "other.mkv"
    other.write_bytes(b"other")
    monkeypatch.setattr("subprocess.run", raise_missing)
    assert probe_media(other, db=test_db) is None
