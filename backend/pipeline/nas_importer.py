"""NAS legacy migration importer recovering inodes, NFOs, and mv_metadata_cache.json."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

from pydantic import BaseModel

from backend.core.config import AppConfig
from backend.core.db import Database
from backend.core.models import (
    DiscRole,
    ItemStatus,
    LinkKind,
    LinkManifestRecord,
    ManualOverrideRecord,
    MediaCategory,
    MediaItemRecord,
    OverrideAction,
)
from backend.output.nfo import NfoData, parse_nfo
from backend.pipeline.rules import serialize_unit_snapshot
from backend.scanner.bdmv import VIDEO_EXTS, is_bdmv_root
from backend.scanner.discovery import discover_all
from backend.scanner.models import DiscoveredUnit

_TMDB_TAG_RE = re.compile(r"\[tmdbid-(\d+)\]", re.IGNORECASE)
_YEAR_PAREN_RE = re.compile(r"\(((?:19|20)\d{2})\)")
_DISC_SUFFIX_RE = re.compile(r"\s*-\s*Disc\s*(\d+)", re.IGNORECASE)


class NasImportReport(BaseModel):
    """Summary of NAS legacy cache and inode-based target migration."""

    dry_run: bool = False
    cache_entries: int = 0
    matched_items: int = 0
    unmatched_targets: int = 0
    manifest_links: int = 0


def _build_source_inode_index(
    config: AppConfig,
) -> dict[tuple[int, int], DiscoveredUnit]:
    """Map source (st_dev, st_ino) pairs across all physical drives back to DiscoveredUnits."""
    index: dict[tuple[int, int], DiscoveredUnit] = {}
    units = discover_all(config, run_probe=False)
    for unit in units:
        if is_bdmv_root(unit.source_path):
            marker = unit.source_path / "BDMV" / "index.bdmv"
            if marker.is_file():
                st = os.stat(marker)
                index[(st.st_dev, st.st_ino)] = unit
        elif unit.source_path.is_file():
            st = os.stat(unit.source_path)
            index[(st.st_dev, st.st_ino)] = unit
        for extra in unit.extra_files:
            if extra.source_path.is_file():
                st = os.stat(extra.source_path)
                index[(st.st_dev, st.st_ino)] = unit
    return index


def _extract_folder_hints(folder_name: str) -> tuple[str, int | None, str | None, int | None]:
    tmdb_id: str | None = None
    m_tmdb = _TMDB_TAG_RE.search(folder_name)
    if m_tmdb:
        tmdb_id = m_tmdb.group(1)

    year: int | None = None
    m_yr = _YEAR_PAREN_RE.search(folder_name)
    if m_yr:
        year = int(m_yr.group(1))

    disc_num: int | None = None
    m_disc = _DISC_SUFFIX_RE.search(folder_name)
    if m_disc:
        disc_num = int(m_disc.group(1))

    clean = _TMDB_TAG_RE.sub("", folder_name)
    clean = _YEAR_PAREN_RE.sub("", clean)
    clean = _DISC_SUFFIX_RE.sub("", clean)
    return re.sub(r"\s+", " ", clean).strip(" -"), year, tmdb_id, disc_num


def _find_folder_nfo(folder: Path, category: MediaCategory) -> tuple[Path | None, NfoData | None]:
    if category == MediaCategory.MV:
        nfos = sorted(folder.glob("*.nfo"))
        if nfos:
            return nfos[0], parse_nfo(nfos[0])
        return None, None
    movie_nfo = folder / "movie.nfo"
    if movie_nfo.is_file():
        return movie_nfo, parse_nfo(movie_nfo)
    return None, None


def _match_folder_to_unit(
    folder: Path,
    inode_index: dict[tuple[int, int], DiscoveredUnit],
) -> DiscoveredUnit | None:
    bd_marker = folder / "BDMV" / "index.bdmv"
    if bd_marker.is_file():
        st = os.stat(bd_marker)
        if (st.st_dev, st.st_ino) in inode_index:
            return inode_index[(st.st_dev, st.st_ino)]

    for dirpath, _, filenames in os.walk(folder):
        for fn in sorted(filenames):
            p = Path(dirpath) / fn
            if p.suffix.lower() not in VIDEO_EXTS:
                continue
            st = os.stat(p)
            if (st.st_dev, st.st_ino) in inode_index:
                return inode_index[(st.st_dev, st.st_ino)]
    return None


def _collect_manifest_for_folder(folder: Path, item_id: int, drive_root: str) -> list[LinkManifestRecord]:
    records: list[LinkManifestRecord] = []
    for dirpath, _, filenames in os.walk(folder):
        for fn in sorted(filenames):
            fpath = Path(dirpath) / fn
            ext = fpath.suffix.lower()
            if ext == ".nfo":
                kind = LinkKind.NFO
            elif "-poster" in fpath.stem.lower() or fpath.stem.lower() == "poster":
                kind = LinkKind.POSTER
            elif "fanart" in fpath.stem.lower():
                kind = LinkKind.FANART
            elif "BDMV" in fpath.parts or "CERTIFICATE" in fpath.parts:
                kind = LinkKind.BDMV_FILE
            else:
                kind = LinkKind.MEDIA
            st = os.stat(fpath)
            records.append(
                LinkManifestRecord(
                    item_id=item_id,
                    drive_root=drive_root,
                    target_path=str(fpath),
                    kind=kind,
                    st_dev=st.st_dev,
                    st_ino=st.st_ino,
                )
            )
    return records


def import_nas_legacy(
    config: AppConfig,
    db: Database,
    *,
    cache_json_path: Path | None = None,
    dry_run: bool = False,
) -> NasImportReport:
    """Import existing NAS mv_metadata_cache.json and hardlinked libraries via inode matching."""
    report = NasImportReport(dry_run=dry_run)

    if cache_json_path is not None and cache_json_path.is_file():
        raw_cache = json.loads(cache_json_path.read_text(encoding="utf-8"))
        if isinstance(raw_cache, dict):
            for query_key, payload in raw_cache.items():
                if not isinstance(payload, dict):
                    continue
                report.cache_entries += 1
                if not dry_run:
                    db.set_cache(
                        f"itunes:legacy:{query_key.lower()}",
                        "itunes",
                        query_key,
                        payload,
                        ttl_days=config.providers.cache_ttl_days,
                    )

    inode_index = _build_source_inode_index(config)

    for drv_str in config.drives:
        drive_root = Path(drv_str)
        if not drive_root.is_dir():
            continue

        for cat in (MediaCategory.BD, MediaCategory.CONCERTS, MediaCategory.MV):
            target_root = drive_root / config.get_library(cat).target_rel
            if not target_root.is_dir():
                continue

            for folder in sorted(target_root.iterdir()):
                if not folder.is_dir():
                    continue
                unit = _match_folder_to_unit(folder, inode_index)
                if unit is None:
                    report.unmatched_targets += 1
                    continue

                report.matched_items += 1
                clean_title, yr_hint, tmdb_hint, disc_hint = _extract_folder_hints(folder.name)
                _, nfo_data = _find_folder_nfo(folder, cat)

                title = nfo_data.title if nfo_data else clean_title
                # Strip trailing (Disc N) suffix from Disc 2+ NFO title when storing canonical base title
                if disc_hint and disc_hint >= 2:
                    title = re.sub(rf"（Disc\s*{disc_hint}）$", "", title).strip()

                year = (nfo_data.year if nfo_data and nfo_data.year else None) or yr_hint
                tmdb_id = (nfo_data.tmdb_id if nfo_data and nfo_data.tmdb_id else None) or tmdb_hint
                artists = list(nfo_data.artists) if nfo_data and nfo_data.artists else []
                if cat == MediaCategory.MV and not artists and " - " in clean_title:
                    artists = [clean_title.split(" - ", 1)[0].strip()]
                    if not nfo_data:
                        title = clean_title.split(" - ", 1)[1].strip()

                lockdata = nfo_data.lockdata if nfo_data else (cat == MediaCategory.MV or not tmdb_id)

                if dry_run:
                    report.manifest_links += sum(len(fns) for _, _, fns in os.walk(folder))
                    continue

                override = ManualOverrideRecord(
                    source_key=unit.source_key,
                    category=cat,
                    action=OverrideAction.OVERRIDE,
                    title=title,
                    original_title=nfo_data.original_title if nfo_data else None,
                    year=year,
                    premiered=nfo_data.premiered if nfo_data else None,
                    artists_json=artists,
                    genres_json=list(nfo_data.genres) if nfo_data else [],
                    tags_json=list(nfo_data.tags) if nfo_data else [],
                    album=nfo_data.album if nfo_data else None,
                    tmdb_id=tmdb_id,
                    external_id=tmdb_id,
                    external_provider="tmdb" if tmdb_id else "legacy_import",
                    lockdata=lockdata,
                    disc_number=disc_hint or unit.disc_number,
                )
                db.upsert_override(override)

                target_files = [str(Path(dp) / fn) for dp, _, fns in os.walk(folder) for fn in sorted(fns)]
                item_rec = db.upsert_media_item(
                    MediaItemRecord(
                        source_key=unit.source_key,
                        drive_root=str(unit.drive_root),
                        source_path=str(unit.source_path),
                        category=cat,
                        disc_role=DiscRole.MULTI_DISC if disc_hint else unit.disc_role,
                        status=ItemStatus.SYNCED,
                        source_inode=unit.source_inode,
                        file_size=unit.file_size,
                        parsed_json={
                            "artists": artists,
                            "title": title,
                            "year": year,
                            "clean_query": title,
                            "_unit": serialize_unit_snapshot(unit),
                        },
                        matched_provider="tmdb" if tmdb_id else "legacy_import",
                        matched_external_id=tmdb_id,
                        confidence=1.0,
                        target_dir=str(folder),
                        target_files_json=target_files,
                    )
                )
                assert item_rec.id is not None
                db.delete_manifest_for_item(item_rec.id)
                manifest_recs = _collect_manifest_for_folder(folder, item_rec.id, str(unit.drive_root))
                for mrec in manifest_recs:
                    db.record_link(mrec)
                report.manifest_links += len(manifest_recs)

    return report
