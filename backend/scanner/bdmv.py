"""Blu-ray (BDMV/BDISO) structure detection and bonus audio CD filtering."""

from __future__ import annotations

import os
import re
from pathlib import Path

from backend.core.models import DiscRole, MediaCategory
from backend.scanner.models import DiscoveredUnit

VIDEO_EXTS: set[str] = {".mkv", ".mp4", ".m2ts", ".ts", ".flv", ".webm", ".avi", ".mov", ".iso"}
AUDIO_ONLY_EXTS: set[str] = {".flac", ".wav", ".ape", ".wv", ".alac", ".mp3", ".aac", ".m4a", ".cue", ".log"}
IMAGE_EXTS: set[str] = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif"}
_BONUS_DIR_KEYWORDS = ("特典cd", "bonus cd", "cds", "soundtrack", "scans", "booklet", "ost")
_DISC_NUM_RE = re.compile(r"(?:disc|cd|disk)\s*0*(\d+)", re.IGNORECASE)


def is_bdmv_root(path: Path) -> bool:
    """Return True if path directly contains a BDMV/index.bdmv structure."""
    return path.is_dir() and (path / "BDMV" / "index.bdmv").is_file()


def find_main_m2ts(bdmv_root: Path) -> Path | None:
    """Return the largest .m2ts stream inside BDMV/STREAM for probing or frame grabs."""
    stream_dir = bdmv_root / "BDMV" / "STREAM"
    if not stream_dir.is_dir():
        return None
    candidates = [p for p in stream_dir.iterdir() if p.is_file() and p.suffix.lower() == ".m2ts"]
    if not candidates:
        return None
    return max(candidates, key=lambda p: p.stat().st_size)


def is_audio_only_bonus_dir(path: Path) -> bool:
    """Return True for bonus CD / scans folders inside BD releases with zero video/BDMV."""
    if not path.is_dir() or is_bdmv_root(path):
        return False

    has_audio_or_scan = False
    for dirpath, _, filenames in os.walk(path):
        cur = Path(dirpath)
        if is_bdmv_root(cur):
            return False
        for fn in filenames:
            ext = Path(fn).suffix.lower()
            if ext in VIDEO_EXTS or fn.lower() == "index.bdmv":
                return False
            if ext in AUDIO_ONLY_EXTS or ext in IMAGE_EXTS:
                has_audio_or_scan = True

    name_low = path.name.lower()
    if any(kw in name_low for kw in _BONUS_DIR_KEYWORDS):
        return True
    return has_audio_or_scan


def _extract_disc_number(rel_parts: tuple[str, ...], fallback_idx: int) -> int:
    for part in rel_parts:
        m = _DISC_NUM_RE.search(part)
        if m:
            return int(m.group(1))
    return fallback_idx


def _find_bdmv_roots(entry: Path) -> list[Path]:
    if is_bdmv_root(entry):
        return [entry]

    found: list[Path] = []
    for dirpath, dirnames, _ in os.walk(entry):
        cur = Path(dirpath)
        if is_bdmv_root(cur):
            found.append(cur)
            dirnames[:] = []  # Do not descend inside BDMV internals
            continue
        # Prune audio-only bonus folders early
        dirnames[:] = sorted(d for d in dirnames if not is_audio_only_bonus_dir(cur / d))
    return sorted(found)


def _stat_meta(path: Path) -> tuple[str | None, int | None]:
    try:
        st = os.stat(path)
        return f"{st.st_dev}:{st.st_ino}", int(st.st_size)
    except OSError:
        return None, None


def discover_bd_entry(drive_root: Path, bd_root: Path, entry: Path) -> list[DiscoveredUnit]:
    """Discover single Remux/ISO, single BDMV, or multi-disc BDMV units from an entry."""
    rel_entry = os.path.relpath(entry, drive_root)
    if entry.is_file():
        if entry.suffix.lower() not in VIDEO_EXTS:
            return []
        inode, size = _stat_meta(entry)
        return [
            DiscoveredUnit(
                source_key=f"bd:{drive_root}:{rel_entry}",
                drive_root=drive_root,
                category=MediaCategory.BD,
                disc_role=DiscRole.SINGLE,
                source_path=entry,
                parent_dir_name=entry.parent.name if entry.parent != bd_root else "",
                display_name=entry.stem,
                file_size=size,
                source_inode=inode,
            )
        ]

    if not entry.is_dir() or is_audio_only_bonus_dir(entry):
        return []

    bdmv_roots = _find_bdmv_roots(entry)
    if len(bdmv_roots) == 1:
        disc_root = bdmv_roots[0]
        rel_disc = os.path.relpath(disc_root, drive_root)
        role = DiscRole.BDMV if disc_root == entry else DiscRole.MULTI_DISC
        disc_num = None if disc_root == entry else _extract_disc_number(disc_root.relative_to(entry).parts, 1)
        return [
            DiscoveredUnit(
                source_key=f"bd:{drive_root}:{rel_disc}",
                drive_root=drive_root,
                category=MediaCategory.BD,
                disc_role=role,
                source_path=disc_root,
                parent_dir_name=entry.name,
                display_name=entry.name,
                disc_number=disc_num,
            )
        ]

    if len(bdmv_roots) > 1:
        units: list[DiscoveredUnit] = []
        for idx, disc_root in enumerate(bdmv_roots, start=1):
            rel_disc = os.path.relpath(disc_root, drive_root)
            disc_num = _extract_disc_number(disc_root.relative_to(entry).parts, idx)
            units.append(
                DiscoveredUnit(
                    source_key=f"bd:{drive_root}:{rel_disc}",
                    drive_root=drive_root,
                    category=MediaCategory.BD,
                    disc_role=DiscRole.MULTI_DISC,
                    source_path=disc_root,
                    parent_dir_name=entry.name,
                    display_name=entry.name,
                    disc_number=disc_num,
                )
            )
        return units

    # Directory containing standalone video file(s) (e.g., Remux/ISO wrapped in release dir)
    units = []
    for dirpath, _, filenames in os.walk(entry):
        for fn in sorted(filenames):
            fpath = Path(dirpath) / fn
            if fpath.suffix.lower() not in VIDEO_EXTS:
                continue
            rel_f = os.path.relpath(fpath, drive_root)
            inode, size = _stat_meta(fpath)
            units.append(
                DiscoveredUnit(
                    source_key=f"bd:{drive_root}:{rel_f}",
                    drive_root=drive_root,
                    category=MediaCategory.BD,
                    disc_role=DiscRole.SINGLE,
                    source_path=fpath,
                    parent_dir_name=entry.name,
                    display_name=entry.name,
                    file_size=size,
                    source_inode=inode,
                )
            )
    return units
