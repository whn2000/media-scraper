"""Unit tests for music album/single discovery, anchor extraction, cover scoring, and dirty-tag flags."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from mutagen.flac import FLAC
from PIL import Image

from backend.core.config import AppConfig
from backend.core.models import DiscRole, MediaCategory
from backend.scanner.discovery import discover_all
from backend.scanner.models import DiscoveredUnit
from backend.scanner.parser import parse_unit


def _make_flac(
    path: Path,
    *,
    artist: str = "",
    albumartist: str = "",
    album: str = "",
    title: str = "",
    date: str = "",
    tracknumber: str = "1",
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg = shutil.which("ffmpeg")
    assert ffmpeg is not None
    subprocess.run(
        [
            ffmpeg,
            "-y",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=0.3",
            "-c:a",
            "flac",
            str(path),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )
    audio = FLAC(path)
    if artist:
        audio["artist"] = [artist]
    if albumartist:
        audio["albumartist"] = [albumartist]
    if album:
        audio["album"] = [album]
    if title:
        audio["title"] = [title]
    if date:
        audio["date"] = [date]
    if tracknumber:
        audio["tracknumber"] = [tracknumber]
    audio.save()


def _make_image(
    path: Path, size: tuple[int, int] = (600, 600), color: tuple[int, int, int] = (30, 80, 150)
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color=color).save(path, format="JPEG", quality=90)


def test_extract_music_anchors_and_script_classification() -> None:
    from backend.scanner.music import classify_music_script, extract_music_anchors

    anc = extract_music_anchors(["[030820][SRCL-5505] garden"])
    assert anc["catalog_number"] == "SRCL-5505"
    assert anc["release_date"] == "2003-08-20"
    assert anc["year"] == 2003

    anc_false = extract_music_anchors(["[2024.03.13] YOASOBI - 初回限定盤 [FLAC-24][CD-01]"])
    assert anc_false["catalog_number"] is None
    assert anc_false["release_date"] == "2024-03-13"
    assert anc_false["year"] == 2024
    assert anc_false["version_hint"] == "Limited Edition"

    anc_hr = extract_music_anchors(["Artist - Title (2022) [Hi-Res]"])
    assert anc_hr["year"] == 2022
    assert anc_hr["version_hint"] == "Hi-Res"

    anc_mdg = extract_music_anchors(["[021002][OST][Joe Hisaishi][めいとこねこバス][MDG-R-00003][FLAC+JPG]"])
    assert anc_mdg["catalog_number"] == "MDG-R-00003"
    assert anc_mdg["release_date"] == "2002-10-02"

    assert classify_music_script("YOASOBI - 夜に駆ける", "") == "japanese"
    assert classify_music_script("garden", "SRCL-5505") == "japanese"
    assert classify_music_script("初回限定盤 歌", "") == "japanese"
    assert classify_music_script("周杰伦 - 叶惠美", "") == "chinese"
    assert classify_music_script("아이유 - LILAC", "") == "korean"
    assert classify_music_script("Pink Floyd - Animals", "") == "western"


def test_music_cover_scoring_corruption_detection_and_promotion(tmp_path: Path) -> None:
    from backend.scanner.music import find_music_local_cover, score_music_cover

    assert score_music_cover("cover.jpg", 800, 800, "") > score_music_cover("obi.jpg", 800, 800, "")
    assert score_music_cover("front.png", 700, 700, "") > score_music_cover("back.jpg", 700, 700, "")

    drive = tmp_path / "drive"
    music_root = drive / "media/music"
    album_dir = music_root / "YOASOBI - THE BOOK"
    cd1 = album_dir / "Disc 1"
    scans = album_dir / "Scans"
    _make_image(album_dir / "front.jpg", (700, 700))
    _make_image(scans / "001_booklet.jpg", (700, 700))
    cd1.mkdir(parents=True, exist_ok=True)
    # Place a corrupt cover.jpg in the leaf dir
    (cd1 / "cover.jpg").write_bytes(b"corrupt-jpeg-bytes")

    best_path, origin, corrupt_err = find_music_local_cover(music_root, ["YOASOBI - THE BOOK/Disc 1"])
    assert corrupt_err is not None
    assert best_path is not None
    assert best_path.name == "front.jpg"
    assert origin == "local_parent"

    # Shared buckets like _Singles must not promote sibling/parent artwork
    singles_track = music_root / "_Singles" / "SongA"
    singles_track.mkdir(parents=True, exist_ok=True)
    _make_image(music_root / "_Singles" / "wrong_parent.jpg", (700, 700))
    none_path, _, _ = find_music_local_cover(music_root, ["_Singles/SongA"])
    assert none_path is None

    # Leaf fast-path returns cover.jpg directly without reading Scans/ images
    from unittest.mock import patch

    from backend.scanner import music as music_mod

    fast_alb = music_root / "FastAlbum"
    _make_image(fast_alb / "cover.jpg", (800, 800))
    _make_image(fast_alb / "Scans" / "001_booklet.png", (700, 700))
    seen_paths: list[Path] = []
    orig_val = music_mod.validate_image_quick

    def _spy_val(p: Path, **kwargs):
        seen_paths.append(p)
        return orig_val(p, **kwargs)

    with patch("backend.scanner.music.validate_image_quick", side_effect=_spy_val):
        chosen, chosen_origin, _ = find_music_local_cover(music_root, ["FastAlbum"])
    assert chosen == fast_alb / "cover.jpg"
    assert chosen_origin == "local_leaf"
    assert not any("Scans" in str(p) for p in seen_paths)


def test_discover_music_drive_and_parse_unit(tmp_path: Path) -> None:
    drive = tmp_path / "drive_a"
    music_root = drive / "media/music"

    # 1. Clean album
    alb1 = music_root / "[2023.04.12][XSCL-73] YOASOBI - アイドル [Hi-Res]"
    _make_flac(
        alb1 / "01. Idol.flac",
        artist="YOASOBI",
        albumartist="YOASOBI",
        album="アイドル",
        title="アイドル",
        date="2023-04-12",
        tracknumber="1",
    )
    _make_image(alb1 / "cover.jpg", (800, 800))

    # 2. Loose single under media/music/ root -> SINGLE_TRACK
    _make_flac(
        music_root / "Mili - Compass.flac",
        artist="Mili",
        albumartist="Mili",
        album="Compass",
        title="Compass",
        date="2024",
    )

    # 3. Split / dirty album (multiple distinct albumartists inside one folder)
    dirty_alb = music_root / "SawanoHiroyuki[nZk] - iv"
    _make_flac(dirty_alb / "01. A.flac", artist="A", albumartist="Artist One", album="iv", title="T1")
    _make_flac(dirty_alb / "02. B.flac", artist="B", albumartist="Artist Two", album="iv", title="T2")

    # 4. Excluded BDMV & non-audio junk folder
    bdmv_dir = music_root / "LiveDisc" / "BDMV"
    bdmv_dir.mkdir(parents=True, exist_ok=True)
    (bdmv_dir / "index.bdmv").write_bytes(b"INDX")
    junk_dir = music_root / "OnlyVideo"
    junk_dir.mkdir(parents=True, exist_ok=True)
    (junk_dir / "movie.mkv").write_bytes(b"mkv")

    cfg = AppConfig(drives=[str(drive)], data_dir=tmp_path / "data")
    units = discover_all(cfg, categories=[MediaCategory.MUSIC], run_probe=False)
    assert len(units) == 3

    by_role = {u.disc_role: [] for u in units}
    for u in units:
        by_role[u.disc_role].append(u)

    assert len(by_role[DiscRole.SINGLE_TRACK]) == 1
    assert by_role[DiscRole.SINGLE_TRACK][0].source_path.name == "Mili - Compass.flac"

    albums = {u.source_path.name: u for u in by_role[DiscRole.ALBUM]}
    assert "[2023.04.12][XSCL-73] YOASOBI - アイドル [Hi-Res]" in albums
    clean_u = albums["[2023.04.12][XSCL-73] YOASOBI - アイドル [Hi-Res]"]
    assert clean_u.poster_src == alb1 / "cover.jpg"
    assert clean_u.music_meta is not None
    assert clean_u.music_meta["was_dirty"] is False
    assert clean_u.music_meta["catalog_number"] == "XSCL-73"
    assert clean_u.music_meta["script_class"] == "japanese"

    parsed_clean = parse_unit(clean_u)
    assert parsed_clean.artists == ["YOASOBI"]
    assert parsed_clean.title == "アイドル"
    assert parsed_clean.catalog_number == "XSCL-73"
    assert parsed_clean.year == 2023
    assert parsed_clean.version_tag == "Hi-Res"

    dirty_u = albums["SawanoHiroyuki[nZk] - iv"]
    assert dirty_u.music_meta is not None
    assert dirty_u.music_meta["was_dirty"] is True
    assert dirty_u.music_meta["split_album_artist"] is True
    parsed_dirty = parse_unit(dirty_u)
    assert parsed_dirty.confidence < 0.70

    jp_slash_unit = DiscoveredUnit(
        source_key="music:jp_slash",
        drive_root=drive,
        category=MediaCategory.MUSIC,
        disc_role=DiscRole.ALBUM,
        source_path=music_root / "[041027] TVアニメ「げんしけん」OP マイペース大王／manzo",
        display_name="[041027] TVアニメ「げんしけん」OP マイペース大王／manzo",
        music_meta={"year": 2004, "release_date": "2004-10-27"},
    )
    parsed_slash = parse_unit(jp_slash_unit)
    assert parsed_slash.artists == ["manzo"]
    assert parsed_slash.title == "TVアニメ「げんしけん」OP マイペース大王"


def test_discover_music_incremental_db_reuse(tmp_path: Path) -> None:
    from unittest.mock import patch

    from backend.core.db import Database
    from backend.core.models import ItemStatus, MediaItemRecord
    from backend.pipeline.rules import serialize_unit_snapshot

    drive = tmp_path / "drive_cache"
    alb = drive / "media/music/YOASOBI/THE BOOK"
    _make_flac(alb / "01. Epilogue.flac", artist="YOASOBI", album="THE BOOK", title="Epilogue")
    _make_image(alb / "cover.jpg", (700, 700))

    cfg = AppConfig(drives=[str(drive)], data_dir=tmp_path / "data")
    db = Database(cfg.db_path)
    db.initialize()

    first_units = discover_all(cfg, db=db, run_probe=False)
    assert len(first_units) == 1
    u0 = first_units[0]
    parsed = parse_unit(u0).model_dump(mode="json")
    parsed["_unit"] = serialize_unit_snapshot(u0)
    db.upsert_media_item(
        MediaItemRecord(
            source_key=u0.source_key,
            drive_root=str(u0.drive_root),
            source_path=str(u0.source_path),
            category=MediaCategory.MUSIC,
            disc_role=u0.disc_role,
            status=ItemStatus.SYNCED,
            source_inode=u0.source_inode,
            file_size=u0.file_size,
            parsed_json=parsed,
        )
    )

    with patch("backend.scanner.music.inspect_track_file") as mock_inspect:
        second_units = discover_all(cfg, db=db, run_probe=False)
        assert mock_inspect.call_count == 0
    assert len(second_units) == 1
    assert second_units[0].music_meta == u0.music_meta
    assert second_units[0].poster_src == u0.poster_src
