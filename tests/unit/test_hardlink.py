"""Unit tests for the PT-seeding-safe hardlink engine."""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.core.hardlink import (
    CrossDeviceLinkError,
    UnsafePathError,
    cleanup_orphans,
    link_tree,
    safe_hardlink,
    verify_hardlinks,
)


def test_safe_hardlink_creates_idempotent_same_device_link(tmp_path: Path) -> None:
    src = tmp_path / "src" / "mv" / "song.mkv"
    src.parent.mkdir(parents=True)
    src.write_bytes(b"video-data")

    target_root = tmp_path / "link" / "mv"
    dst = target_root / "Artist - Song (2024)" / "Artist - Song (2024).mkv"

    assert safe_hardlink(src, dst, target_root) == "linked"
    assert dst.exists()
    assert os.stat(src).st_ino == os.stat(dst).st_ino
    assert os.stat(src).st_nlink == 2
    assert safe_hardlink(src, dst, target_root) == "exists"

    # Replace stale target pointing to a different inode without altering src
    other = tmp_path / "src" / "mv" / "other.mkv"
    other.write_bytes(b"other-data")
    assert safe_hardlink(other, dst, target_root) == "linked"
    assert dst.read_bytes() == b"other-data"
    assert src.read_bytes() == b"video-data"


def test_safe_hardlink_dry_run_makes_no_disk_changes(tmp_path: Path) -> None:
    src = tmp_path / "src" / "song.mkv"
    src.parent.mkdir(parents=True)
    src.write_bytes(b"video")

    target_root = tmp_path / "link" / "mv"
    target_root.mkdir(parents=True)
    dst = target_root / "Sub" / "song.mkv"

    assert safe_hardlink(src, dst, target_root, dry_run=True) == "would_link"
    assert not dst.parent.exists()
    assert not dst.exists()


def test_safe_hardlink_rejects_path_traversal(tmp_path: Path) -> None:
    src = tmp_path / "src" / "song.mkv"
    src.parent.mkdir(parents=True)
    src.write_bytes(b"video")
    target_root = tmp_path / "link" / "mv"
    target_root.mkdir(parents=True)

    escaped = target_root / ".." / "outside.mkv"
    with pytest.raises(UnsafePathError):
        safe_hardlink(src, escaped, target_root)


def test_safe_hardlink_refuses_cross_device_without_copying(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src = tmp_path / "src" / "movie.mkv"
    src.parent.mkdir(parents=True)
    src.write_bytes(b"big-remux")
    target_root = tmp_path / "link" / "bd"
    target_root.mkdir(parents=True)
    dst = target_root / "Movie" / "movie.mkv"

    real_stat = os.stat

    def fake_stat(path: Path | str, *args: object, **kwargs: object) -> object:
        res = real_stat(path, *args, **kwargs)
        p_str = str(path)
        fake_dev = 100 if "src" in p_str else 200
        return SimpleNamespace(st_dev=fake_dev, st_ino=res.st_ino, st_nlink=res.st_nlink, st_mode=res.st_mode)

    monkeypatch.setattr(os, "stat", fake_stat)

    with pytest.raises(CrossDeviceLinkError):
        safe_hardlink(src, dst, target_root)
    assert not dst.exists()


def test_link_tree_and_verify_hardlinks_for_bdmv(tmp_path: Path) -> None:
    bdmv_src = tmp_path / "src" / "bd" / "MovieDisc"
    (bdmv_src / "BDMV" / "STREAM").mkdir(parents=True)
    (bdmv_src / "CERTIFICATE").mkdir(parents=True)
    (bdmv_src / "BDMV" / "index.bdmv").write_bytes(b"INDX")
    (bdmv_src / "BDMV" / "STREAM" / "00001.m2ts").write_bytes(b"STREAM")
    (bdmv_src / "CERTIFICATE" / "id.bdmv").write_bytes(b"CERT")

    target_root = tmp_path / "link" / "bd"
    dst_dir = target_root / "Movie (2024) [tmdbid-1]"

    report = link_tree(bdmv_src, dst_dir, target_root)
    assert report.linked == 3
    assert report.exists == 0
    assert len(report.target_files) == 3

    # Sidecar NFO/poster ignored by verify_hardlinks
    (dst_dir / "movie.nfo").write_text("<movie/>", encoding="utf-8")
    (dst_dir / "poster.jpg").write_bytes(b"jpg")

    audit_ok = verify_hardlinks(target_root)
    assert audit_ok.total_files == 3
    assert audit_ok.bad_nlink == 0

    # Injecting a non-hardlinked media file must fail audit
    rogue = target_root / "Rogue" / "copy.mkv"
    rogue.parent.mkdir(parents=True)
    rogue.write_bytes(b"copied-not-linked")
    audit_bad = verify_hardlinks(target_root)
    assert audit_bad.bad_nlink == 1
    assert rogue in audit_bad.bad_paths


def test_cleanup_orphans_removes_only_tracked_stale_links(tmp_path: Path) -> None:
    src_file = tmp_path / "src" / "keep.mkv"
    src_file.parent.mkdir(parents=True)
    src_file.write_bytes(b"keep")

    target_root = tmp_path / "link" / "mv"
    stale_dir = target_root / "Old Artist - Old Track"
    stale_file = stale_dir / "Old Artist - Old Track.mkv"
    stale_nfo = stale_dir / "Old Artist - Old Track.nfo"
    active_file = target_root / "Keep Artist - Keep" / "Keep Artist - Keep.mkv"
    untracked_file = target_root / "Manual" / "manual.mkv"

    safe_hardlink(src_file, stale_file, target_root)
    stale_nfo.write_text("<musicvideo/>", encoding="utf-8")
    safe_hardlink(src_file, active_file, target_root)
    untracked_file.parent.mkdir(parents=True)
    untracked_file.write_bytes(b"manual")

    removed = cleanup_orphans(
        tracked_paths=[stale_file, stale_nfo, active_file, src_file],
        active_paths={active_file},
        allowed_target_root=target_root,
    )
    assert set(removed) == {stale_file, stale_nfo}
    assert not stale_dir.exists()
    assert target_root.exists()
    assert active_file.exists()
    assert untracked_file.exists()
    assert src_file.exists()
