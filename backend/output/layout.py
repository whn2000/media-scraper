"""Jellyfin 12.4 target directory and filename layout planners."""

from __future__ import annotations

import re
from pathlib import Path

from pydantic import BaseModel, Field

from backend.core.models import DiscRole, LinkKind, MediaCategory
from backend.output.nfo import NfoData
from backend.scanner.bdmv import is_bdmv_root
from backend.scanner.models import DiscoveredUnit

_ILLEGAL_CHARS_RE = re.compile(r'[\\/:*?"<>|]+')


class PlannedMediaLink(BaseModel):
    """A single file or recursive BDMV tree link action."""

    source_path: Path
    target_path: Path
    is_tree: bool = False
    kind: LinkKind = LinkKind.MEDIA


class PlannedOutput(BaseModel):
    """Complete target directory, hardlinks, NFO, and artwork destination plan."""

    target_dir: Path
    folder_name: str
    links: list[PlannedMediaLink] = Field(default_factory=list)
    nfo_path: Path | None = None
    poster_stem: Path
    fanart_stem: Path | None = None
    nfo_data: NfoData | None = None


def sanitize_filename(name: str) -> str:
    """Replace filesystem-illegal characters cleanly and trim trailing dots/spaces."""
    cleaned = _ILLEGAL_CHARS_RE.sub("_", name)
    return re.sub(r"\s+", " ", cleaned).strip(" .")


def _unique_folder(base_name: str, used_dirs: set[str] | None) -> str:
    if used_dirs is None:
        return base_name
    candidate = base_name
    idx = 2
    while candidate in used_dirs:
        candidate = f"{base_name} ({idx})"
        idx += 1
    used_dirs.add(candidate)
    return candidate


def plan_bd_layout(
    unit: DiscoveredUnit,
    meta: NfoData,
    target_root: Path,
    *,
    disc_number: int | None = None,
    used_dirs: set[str] | None = None,
) -> PlannedOutput:
    """Plan Jellyfin 12.4 layout for BD Remux, BDMV, and multi-disc BD boxsets."""
    dnum = disc_number if disc_number is not None else unit.disc_number
    parts = [sanitize_filename(meta.title)]
    if dnum is not None and dnum >= 2:
        parts.append(f"- Disc {dnum}")
    if meta.year is not None:
        parts.append(f"({meta.year})")
    if meta.tmdb_id:
        parts.append(f"[tmdbid-{meta.tmdb_id}]")

    folder_name = _unique_folder(" ".join(parts), used_dirs)
    target_dir = target_root / folder_name

    if unit.disc_role in (DiscRole.BDMV, DiscRole.MULTI_DISC) and is_bdmv_root(unit.source_path):
        links = [
            PlannedMediaLink(
                source_path=unit.source_path,
                target_path=target_dir,
                is_tree=True,
                kind=LinkKind.BDMV_FILE,
            )
        ]
    else:
        links = [
            PlannedMediaLink(
                source_path=unit.source_path,
                target_path=target_dir / unit.source_path.name,
                is_tree=False,
                kind=LinkKind.MEDIA,
            )
        ]

    nfo_data = meta.model_copy(update={"kind": "movie"})
    if dnum is not None and dnum >= 2 and f"Disc {dnum}" not in nfo_data.title:
        nfo_data = nfo_data.model_copy(update={"title": f"{meta.title}（Disc {dnum}）"})

    needs_nfo = bool(
        (dnum is not None and dnum >= 2) or not meta.tmdb_id or meta.lockdata or meta.plot or meta.genres
    )
    return PlannedOutput(
        target_dir=target_dir,
        folder_name=folder_name,
        links=links,
        nfo_path=(target_dir / "movie.nfo") if needs_nfo else None,
        poster_stem=target_dir / "poster",
        fanart_stem=target_dir / "fanart",
        nfo_data=nfo_data if needs_nfo else None,
    )


def plan_concert_layout(
    unit: DiscoveredUnit,
    meta: NfoData,
    target_root: Path,
    *,
    used_dirs: set[str] | None = None,
) -> PlannedOutput:
    """Plan Jellyfin 12.4 layout for TMDB-matched and locked non-TMDB concerts."""
    parts = [sanitize_filename(meta.title)]
    if meta.year is not None and str(meta.year) not in meta.title:
        parts.append(f"({meta.year})")
    if meta.tmdb_id:
        parts.append(f"[tmdbid-{meta.tmdb_id}]")

    folder_name = _unique_folder(" ".join(parts), used_dirs)
    target_dir = target_root / folder_name

    links: list[PlannedMediaLink] = []
    if unit.extra_files:
        if unit.disc_role == DiscRole.MULTI_DISC:
            d1 = unit.disc_number or 1
            links.append(
                PlannedMediaLink(
                    source_path=unit.source_path,
                    target_path=target_dir / f"{folder_name} - disc{d1}{unit.source_path.suffix.lower()}",
                )
            )
            for idx, extra in enumerate(unit.extra_files, start=2):
                dn = extra.disc_number or idx
                links.append(
                    PlannedMediaLink(
                        source_path=extra.source_path,
                        target_path=target_dir
                        / f"{folder_name} - disc{dn}{extra.source_path.suffix.lower()}",
                    )
                )
        else:
            p_label = sanitize_filename(unit.version_label or unit.source_path.suffix.lstrip(".").upper())
            links.append(
                PlannedMediaLink(
                    source_path=unit.source_path,
                    target_path=target_dir / f"{folder_name} - {p_label}{unit.source_path.suffix.lower()}",
                )
            )
            for idx, extra in enumerate(unit.extra_files, start=2):
                e_label = sanitize_filename(
                    extra.version_label or extra.source_path.suffix.lstrip(".").upper() or f"v{idx}"
                )
                links.append(
                    PlannedMediaLink(
                        source_path=extra.source_path,
                        target_path=target_dir
                        / f"{folder_name} - {e_label}{extra.source_path.suffix.lower()}",
                    )
                )
    else:
        links.append(
            PlannedMediaLink(
                source_path=unit.source_path,
                target_path=target_dir / f"{folder_name}{unit.source_path.suffix.lower()}",
            )
        )

    lock = True if not meta.tmdb_id else meta.lockdata
    nfo_data = meta.model_copy(update={"kind": "movie", "lockdata": lock})
    return PlannedOutput(
        target_dir=target_dir,
        folder_name=folder_name,
        links=links,
        nfo_path=target_dir / "movie.nfo",
        poster_stem=target_dir / "poster",
        fanart_stem=target_dir / "fanart",
        nfo_data=nfo_data,
    )


def plan_mv_layout(
    unit: DiscoveredUnit,
    meta: NfoData,
    target_root: Path,
    *,
    version_tag: str | None = None,
    used_dirs: set[str] | None = None,
) -> PlannedOutput:
    """Plan strict per-MV dedicated folder layout required by Jellyfin 12.4."""
    primary_artist = sanitize_filename(meta.artists[0]) if meta.artists else "Unknown Artist"
    base = sanitize_filename(f"{primary_artist} - {meta.title}")
    if version_tag and version_tag.lower() not in meta.title.lower():
        base = sanitize_filename(f"{base} [{version_tag}]")
    if meta.year is not None and str(meta.year) not in base:
        base = sanitize_filename(f"{base} ({meta.year})")

    folder_name = _unique_folder(base, used_dirs)
    target_dir = target_root / folder_name
    ext = unit.source_path.suffix.lower()

    tags = list(meta.tags)
    if "MV" not in tags:
        tags.insert(0, "MV")
    if version_tag and version_tag not in tags:
        tags.append(version_tag)

    nfo_data = meta.model_copy(
        update={
            "kind": "musicvideo",
            "genres": meta.genres or ["Music Video"],
            "tags": tags,
            "lockdata": True,
        }
    )
    return PlannedOutput(
        target_dir=target_dir,
        folder_name=folder_name,
        links=[
            PlannedMediaLink(
                source_path=unit.source_path,
                target_path=target_dir / f"{folder_name}{ext}",
            )
        ],
        nfo_path=target_dir / f"{folder_name}.nfo",
        poster_stem=target_dir / f"{folder_name}-poster",
        fanart_stem=None,
        nfo_data=nfo_data,
    )


def plan_layout(
    unit: DiscoveredUnit,
    meta: NfoData,
    target_root: Path,
    *,
    version_tag: str | None = None,
    disc_number: int | None = None,
    used_dirs: set[str] | None = None,
) -> PlannedOutput:
    """Dispatch target layout planning by MediaCategory."""
    if unit.category == MediaCategory.BD:
        return plan_bd_layout(unit, meta, target_root, disc_number=disc_number, used_dirs=used_dirs)
    if unit.category == MediaCategory.CONCERTS:
        return plan_concert_layout(unit, meta, target_root, used_dirs=used_dirs)
    return plan_mv_layout(unit, meta, target_root, version_tag=version_tag, used_dirs=used_dirs)
