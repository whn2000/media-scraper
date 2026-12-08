"""Source tree discovery across physical drives for bd, concerts, and mv."""

from __future__ import annotations

import os
import re
from pathlib import Path

from backend.core.config import AppConfig
from backend.core.db import Database
from backend.core.models import DiscRole, MediaCategory
from backend.scanner.bdmv import IMAGE_EXTS, VIDEO_EXTS, discover_bd_entry
from backend.scanner.models import CompanionFile, DiscoveredUnit
from backend.scanner.music import discover_music_drive
from backend.scanner.probe import probe_media

_DAY_RE = re.compile(r"\bDAY[-_\s]*0*(\d+)\b", re.IGNORECASE)
_DISC_RE = re.compile(r"(?:disc|cd|disk)\s*0*(\d+)", re.IGNORECASE)
_ART_DIR_NAMES = {"イラスト", "artwork", "artworks", "posters", "covers", "scans"}


def _stat_meta(path: Path) -> tuple[str | None, int | None]:
    try:
        st = os.stat(path)
        return f"{st.st_dev}:{st.st_ino}", int(st.st_size)
    except OSError:
        return None, None


def find_local_mv_poster(src_dir: Path, mv_root: Path, video_filename: str) -> Path | None:
    """Match a companion poster inside a dedicated MV subfolder (never the shared mv/ root)."""
    if src_dir.resolve(strict=False) == mv_root.resolve(strict=False):
        return None
    if not src_dir.is_dir():
        return None

    imgs = sorted(
        p for p in src_dir.iterdir() if p.is_file() and p.suffix.lower() in {".jpg", ".jpeg", ".png"}
    )
    if not imgs:
        return None
    if len(imgs) == 1:
        return imgs[0]

    vlow = video_filename.lower()
    if any(k in vlow for k in ("awards", "live", "vma", "cma", "festival")):
        for img in imgs:
            ilow = img.name.lower()
            if any(k in ilow for k in ("awards", "live", "vma", "cma")):
                return img
    elif any(k in vlow for k in ("outtakes", "outtake", "花絮", "making")):
        for img in imgs:
            ilow = img.name.lower()
            if any(k in ilow for k in ("outtakes", "outtake", "花絮", "making")):
                return img
    else:
        for img in imgs:
            ilow = img.name.lower()
            if not any(k in ilow for k in ("awards", "live", "vma", "outtake", "花絮", "making")):
                return img
    return imgs[0]


def _find_concert_artwork(folder: Path) -> tuple[list[Path], Path | None]:
    images: list[Path] = []
    for child in sorted(folder.iterdir()):
        if child.is_dir() and child.name.lower() in _ART_DIR_NAMES:
            images.extend(
                sorted(p for p in child.iterdir() if p.is_file() and p.suffix.lower() in IMAGE_EXTS)
            )
        elif child.is_file() and child.suffix.lower() in IMAGE_EXTS:
            images.append(child)

    if not images:
        return [], None

    fanart: Path | None = None
    # Shared fanart typically lacks DAY-1/DAY-2 or explicitly names fanart/backdrop/bg
    for img in images:
        low = img.stem.lower()
        if any(k in low for k in ("fanart", "backdrop", "background")) or (
            "day-1" not in low and "day-2" not in low and len(images) > 1
        ):
            fanart = img
            break
    return images, fanart


def _match_day_poster(images: list[Path], day_num: int, fanart: Path | None) -> Path | None:
    tag = f"day-{day_num}"
    for img in images:
        if tag in img.stem.lower() or f"day{day_num}" in img.stem.lower():
            return img
    for img in images:
        if img != fanart:
            return img
    return None


def _version_from_concert_filename(name: str) -> str | None:
    low = name.lower()
    if "fixed-angle" in low or "定点" in name:
        return "定点视角"
    if "1080p" in low and name.lower().endswith(".mkv"):
        return "1080p MKV"
    return None


def discover_concerts_entry(drive_root: Path, live_root: Path, entry: Path) -> list[DiscoveredUnit]:
    """Discover single, multi-disc, or multi-day concert units from an entry."""
    rel_entry = os.path.relpath(entry, drive_root)
    if entry.is_file():
        if entry.suffix.lower() not in VIDEO_EXTS:
            return []
        inode, size = _stat_meta(entry)
        return [
            DiscoveredUnit(
                source_key=f"concerts:{drive_root}:{rel_entry}",
                drive_root=drive_root,
                category=MediaCategory.CONCERTS,
                disc_role=DiscRole.SINGLE,
                source_path=entry,
                parent_dir_name="",
                display_name=entry.stem,
                file_size=size,
                source_inode=inode,
            )
        ]

    if not entry.is_dir():
        return []

    videos: list[Path] = []
    for dirpath, _, filenames in os.walk(entry):
        for fn in sorted(filenames):
            p = Path(dirpath) / fn
            if p.suffix.lower() in VIDEO_EXTS:
                videos.append(p)
    if not videos:
        return []

    images, fanart = _find_concert_artwork(entry)

    # Check multi-day bundle (e.g., DAY-1 + DAY-2 inside one folder)
    day_groups: dict[int, list[Path]] = {}
    for v in videos:
        m = _DAY_RE.search(v.stem)
        if m:
            day_groups.setdefault(int(m.group(1)), []).append(v)

    if len(day_groups) >= 2:
        units: list[DiscoveredUnit] = []
        for day_num in sorted(day_groups):
            day_vids = sorted(
                day_groups[day_num],
                key=lambda p: (1 if "fixed-angle" in p.name.lower() or "定点" in p.name else 0, p.name),
            )
            primary = day_vids[0]
            rel_primary = os.path.relpath(primary, drive_root)
            inode, size = _stat_meta(primary)
            extras = [
                CompanionFile(
                    source_path=v,
                    version_label=_version_from_concert_filename(v.name) or f"视角 {idx}",
                )
                for idx, v in enumerate(day_vids[1:], start=2)
            ]
            poster = _match_day_poster(images, day_num, fanart)
            units.append(
                DiscoveredUnit(
                    source_key=f"concerts:{drive_root}:{rel_primary}",
                    drive_root=drive_root,
                    category=MediaCategory.CONCERTS,
                    disc_role=DiscRole.MULTI_VERSION if extras else DiscRole.SINGLE,
                    source_path=primary,
                    parent_dir_name=entry.name,
                    display_name=primary.stem,
                    version_label="本篇" if extras else None,
                    extra_files=extras,
                    poster_src=poster,
                    fanart_src=fanart,
                    file_size=size,
                    source_inode=inode,
                )
            )
        return units

    # Check multi-disc inside folder (Disc 1 / Disc 2)
    disc_items: list[tuple[int, Path]] = []
    for v in videos:
        m = _DISC_RE.search(v.stem)
        if m:
            disc_items.append((int(m.group(1)), v))
    if len(disc_items) >= 2:
        disc_items.sort(key=lambda pair: pair[0])
        primary_num, primary_path = disc_items[0]
        inode, size = _stat_meta(primary_path)
        extras = [CompanionFile(source_path=vp, disc_number=dnum) for dnum, vp in disc_items[1:]]
        return [
            DiscoveredUnit(
                source_key=f"concerts:{drive_root}:{rel_entry}",
                drive_root=drive_root,
                category=MediaCategory.CONCERTS,
                disc_role=DiscRole.MULTI_DISC,
                source_path=primary_path,
                parent_dir_name=entry.name,
                display_name=entry.name,
                disc_number=primary_num,
                extra_files=extras,
                poster_src=images[0] if images else None,
                fanart_src=fanart,
                file_size=size,
                source_inode=inode,
            )
        ]

    # Single or multi-version folder
    primary = videos[0]
    inode, size = _stat_meta(primary)
    extras = [
        CompanionFile(
            source_path=v,
            version_label=_version_from_concert_filename(v.name) or v.suffix.lstrip(".").upper(),
        )
        for v in videos[1:]
    ]
    return [
        DiscoveredUnit(
            source_key=f"concerts:{drive_root}:{rel_entry}",
            drive_root=drive_root,
            category=MediaCategory.CONCERTS,
            disc_role=DiscRole.MULTI_VERSION if extras else DiscRole.SINGLE,
            source_path=primary,
            parent_dir_name=entry.name,
            display_name=entry.name,
            extra_files=extras,
            poster_src=images[0] if images else None,
            fanart_src=fanart,
            file_size=size,
            source_inode=inode,
        )
    ]


def discover_mv_drive(drive_root: Path, mv_root: Path) -> list[DiscoveredUnit]:
    """Discover all MV video files recursively and attach dedicated subfolder posters."""
    units: list[DiscoveredUnit] = []
    if not mv_root.is_dir():
        return units

    for dirpath, dirnames, filenames in os.walk(mv_root):
        dirnames.sort()
        cur = Path(dirpath)
        rel_dp = os.path.relpath(cur, mv_root)
        parent_name = "" if rel_dp == "." else cur.name
        for fn in sorted(filenames):
            fpath = cur / fn
            if fpath.suffix.lower() not in VIDEO_EXTS:
                continue
            rel_f = os.path.relpath(fpath, drive_root)
            inode, size = _stat_meta(fpath)
            poster = find_local_mv_poster(cur, mv_root, fn)
            units.append(
                DiscoveredUnit(
                    source_key=f"mv:{drive_root}:{rel_f}",
                    drive_root=drive_root,
                    category=MediaCategory.MV,
                    disc_role=DiscRole.SINGLE,
                    source_path=fpath,
                    parent_dir_name=parent_name,
                    display_name=fpath.stem,
                    poster_src=poster,
                    file_size=size,
                    source_inode=inode,
                )
            )
    return units


def discover_all(
    config: AppConfig,
    *,
    categories: list[MediaCategory] | None = None,
    db: Database | None = None,
    run_probe: bool = True,
) -> list[DiscoveredUnit]:
    """Scan all configured physical drives and return discovered units."""
    default_cats = [MediaCategory.BD, MediaCategory.CONCERTS, MediaCategory.MV]
    if config.music.enabled and MediaCategory.MUSIC.value in config.libraries:
        default_cats.append(MediaCategory.MUSIC)
    selected = set(categories or default_cats)
    discovered: list[DiscoveredUnit] = []

    for drv_str in config.drives:
        drive_root = Path(drv_str)
        if not drive_root.is_dir():
            continue

        if MediaCategory.BD in selected and MediaCategory.BD.value in config.libraries:
            bd_root = drive_root / config.get_library(MediaCategory.BD).source_rel
            if bd_root.is_dir():
                for entry in sorted(bd_root.iterdir()):
                    discovered.extend(discover_bd_entry(drive_root, bd_root, entry))

        if MediaCategory.CONCERTS in selected and MediaCategory.CONCERTS.value in config.libraries:
            live_root = drive_root / config.get_library(MediaCategory.CONCERTS).source_rel
            if live_root.is_dir():
                for entry in sorted(live_root.iterdir()):
                    discovered.extend(discover_concerts_entry(drive_root, live_root, entry))

        if MediaCategory.MV in selected and MediaCategory.MV.value in config.libraries:
            mv_root = drive_root / config.get_library(MediaCategory.MV).source_rel
            discovered.extend(discover_mv_drive(drive_root, mv_root))

        if (
            MediaCategory.MUSIC in selected
            and config.music.enabled
            and MediaCategory.MUSIC.value in config.libraries
        ):
            music_root = drive_root / config.get_library(MediaCategory.MUSIC).source_rel
            discovered.extend(discover_music_drive(drive_root, music_root, db=db))

    if run_probe:
        for unit in discovered:
            if unit.category != MediaCategory.MUSIC:
                unit.probe = probe_media(unit.source_path, db=db)

    return discovered
