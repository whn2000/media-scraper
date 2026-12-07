"""Unit tests for Jellyfin 12.4 layout planning across bd, concerts, and mv."""

from __future__ import annotations

from pathlib import Path

from backend.core import DiscRole, MediaCategory
from backend.output.layout import plan_bd_layout, plan_concert_layout, plan_mv_layout, sanitize_filename
from backend.output.nfo import NfoData
from backend.scanner.models import CompanionFile, DiscoveredUnit


def test_sanitize_filename_removes_illegal_chars() -> None:
    assert sanitize_filename('A/B\\C:D*E?"F<G>H|I.. ') == "A_B_C_D_E_F_G_H_I"


def test_plan_bd_layout_remux_single_bdmv_and_multidisc(tmp_path: Path) -> None:
    target_root = tmp_path / "link" / "bd"

    # Single Remux
    u_remux = DiscoveredUnit(
        source_key="bd:1",
        drive_root=tmp_path,
        category=MediaCategory.BD,
        disc_role=DiscRole.SINGLE,
        source_path=tmp_path / "bd" / "A.Chinese.Ghost.Story.1987.mkv",
    )
    p_remux = plan_bd_layout(
        u_remux,
        NfoData(kind="movie", title="倩女幽魂", year=1987, tmdb_id="30421"),
        target_root,
    )
    assert p_remux.target_dir == target_root / "倩女幽魂 (1987) [tmdbid-30421]"
    assert p_remux.links[0].target_path == p_remux.target_dir / "A.Chinese.Ghost.Story.1987.mkv"
    assert p_remux.links[0].is_tree is False

    # Multi-disc BDMV Disc 2 adds Disc 2 folder + movie.nfo
    d2_root = tmp_path / "bd" / "Kaguya" / "Disc 2" / "COSMIC"
    (d2_root / "BDMV").mkdir(parents=True)
    (d2_root / "BDMV" / "index.bdmv").write_bytes(b"INDX")
    u_d2 = DiscoveredUnit(
        source_key="bd:2",
        drive_root=tmp_path,
        category=MediaCategory.BD,
        disc_role=DiscRole.MULTI_DISC,
        source_path=d2_root,
        disc_number=2,
    )
    p_d2 = plan_bd_layout(
        u_d2,
        NfoData(kind="movie", title="超辉夜姬！", year=2026, tmdb_id="1575337"),
        target_root,
        disc_number=2,
    )
    assert p_d2.target_dir == target_root / "超辉夜姬！ - Disc 2 (2026) [tmdbid-1575337]"
    assert p_d2.links[0].is_tree is True
    assert p_d2.nfo_path == p_d2.target_dir / "movie.nfo"
    assert p_d2.nfo_data is not None and "Disc 2" in p_d2.nfo_data.title


def test_plan_concert_layout_tmdb_multiversion_multidisc_and_locked(tmp_path: Path) -> None:
    target_root = tmp_path / "link" / "concerts"

    # Multi-version TMDB concert
    u_mv = DiscoveredUnit(
        source_key="concerts:1",
        drive_root=tmp_path,
        category=MediaCategory.CONCERTS,
        disc_role=DiscRole.MULTI_VERSION,
        source_path=tmp_path / "live" / "kaf_3rd.mkv",
        version_label="1080p MKV",
        extra_files=[CompanionFile(source_path=tmp_path / "live" / "kaf_3rd.mp4", version_label="MP4")],
    )
    p_mv = plan_concert_layout(
        u_mv,
        NfoData(kind="movie", title="花谱 3rd ONE-MAN LIVE「不可解参(狂)」", year=2022, tmdb_id="1008672"),
        target_root,
    )
    assert p_mv.target_dir == target_root / "花谱 3rd ONE-MAN LIVE「不可解参(狂)」 (2022) [tmdbid-1008672]"
    assert (
        p_mv.links[0].target_path.name
        == "花谱 3rd ONE-MAN LIVE「不可解参(狂)」 (2022) [tmdbid-1008672] - 1080p MKV.mkv"
    )
    assert (
        p_mv.links[1].target_path.name
        == "花谱 3rd ONE-MAN LIVE「不可解参(狂)」 (2022) [tmdbid-1008672] - MP4.mp4"
    )

    # Multi-disc concert
    u_md = DiscoveredUnit(
        source_key="concerts:2",
        drive_root=tmp_path,
        category=MediaCategory.CONCERTS,
        disc_role=DiscRole.MULTI_DISC,
        source_path=tmp_path / "live" / "d1.mkv",
        disc_number=1,
        extra_files=[CompanionFile(source_path=tmp_path / "live" / "d2.mkv", disc_number=2)],
    )
    p_md = plan_concert_layout(
        u_md,
        NfoData(kind="movie", title="中岛美雪「歌会 VOL.1」", year=2025, tmdb_id="1492122"),
        target_root,
    )
    assert p_md.links[0].target_path.name.endswith(" - disc1.mkv")
    assert p_md.links[1].target_path.name.endswith(" - disc2.mkv")

    # Non-TMDB locked concert
    u_locked = DiscoveredUnit(
        source_key="concerts:3",
        drive_root=tmp_path,
        category=MediaCategory.CONCERTS,
        disc_role=DiscRole.MULTI_VERSION,
        source_path=tmp_path / "live" / "day1.mkv",
        version_label="本篇",
        extra_files=[
            CompanionFile(source_path=tmp_path / "live" / "day1_fixed.mkv", version_label="定点视角")
        ],
    )
    p_locked = plan_concert_layout(
        u_locked,
        NfoData(
            kind="movie",
            title="ヰ世界情緒 2DAYS LIVE DAY-1「Flower Closet」",
            artists=["ヰ世界情緒"],
            genres=["演唱会"],
            tags=["KAMITSUBAKI"],
            lockdata=True,
        ),
        target_root,
    )
    assert "[tmdbid-" not in p_locked.target_dir.name
    assert p_locked.nfo_path == p_locked.target_dir / "movie.nfo"
    assert p_locked.nfo_data is not None and p_locked.nfo_data.lockdata is True


def test_plan_mv_layout_enforces_per_mv_folder_and_collision_suffix(tmp_path: Path) -> None:
    target_root = tmp_path / "link" / "mv"
    used: set[str] = set()

    u1 = DiscoveredUnit(
        source_key="mv:1",
        drive_root=tmp_path,
        category=MediaCategory.MV,
        source_path=tmp_path / "mv" / "what_the_hell_1080p.mkv",
    )
    meta1 = NfoData(
        kind="musicvideo",
        title="What the Hell",
        artists=["Avril Lavigne"],
        year=2011,
        lockdata=True,
    )
    p1 = plan_mv_layout(u1, meta1, target_root, version_tag="1080p", used_dirs=used)
    expected_name = "Avril Lavigne - What the Hell [1080p] (2011)"
    assert p1.target_dir == target_root / expected_name
    assert p1.links[0].target_path == p1.target_dir / f"{expected_name}.mkv"
    assert p1.nfo_path == p1.target_dir / f"{expected_name}.nfo"
    assert p1.poster_stem == p1.target_dir / f"{expected_name}-poster"

    # Second item colliding with exact same folder name gets (2)
    p2 = plan_mv_layout(u1, meta1, target_root, version_tag="1080p", used_dirs=used)
    assert p2.folder_name == f"{expected_name} (2)"
