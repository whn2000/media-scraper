"""Manual review payloads, override persistence mapping, and unit snapshot helpers."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from backend.core.models import (
    DiscRole,
    ManualOverrideRecord,
    MediaCategory,
    MediaItemRecord,
)
from backend.output.nfo import NfoData
from backend.providers.base import MetadataCandidate, MetadataRecord
from backend.scanner.models import DiscoveredUnit, ParsedMedia


class ApprovePayload(BaseModel):
    """Payload submitted when approving or reclassifying a media item."""

    category: MediaCategory
    title: str
    original_title: str | None = None
    artists: list[str] = Field(default_factory=list)
    year: int | None = None
    premiered: str | None = None
    album: str | None = None
    genres: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    tmdb_id: str | None = None
    external_provider: str | None = None
    external_id: str | None = None
    version_tag: str | None = None
    disc_number: int | None = None
    lockdata: bool = True
    poster_source: str | None = None
    poster_path: str | None = None
    fanart_path: str | None = None
    frame_timestamp_sec: float | None = None
    add_artist_aliases: dict[str, str] = Field(default_factory=dict)


class BatchApproveResult(BaseModel):
    """Summary of a batch-approval action."""

    approved: int = 0
    skipped: int = 0
    synced: int = 0


def serialize_unit_snapshot(unit: DiscoveredUnit) -> dict[str, Any]:
    """Serialize DiscoveredUnit fields into parsed_json for fast reconstruction."""
    return unit.model_dump(mode="json")


def reconstruct_unit(item: MediaItemRecord) -> DiscoveredUnit:
    """Reconstruct a DiscoveredUnit from a persisted MediaItemRecord."""
    snap = (item.parsed_json or {}).get("_unit")
    if isinstance(snap, dict):
        return DiscoveredUnit.model_validate(snap)
    return DiscoveredUnit(
        source_key=item.source_key,
        drive_root=Path(item.drive_root),
        category=item.category,
        disc_role=item.disc_role,
        source_path=Path(item.source_path),
        file_size=item.file_size,
        source_inode=item.source_inode,
    )


def override_to_nfo(override: ManualOverrideRecord, category: MediaCategory) -> NfoData:
    """Convert a persisted ManualOverrideRecord into NfoData."""
    kind = "musicvideo" if category == MediaCategory.MV else "movie"
    return NfoData(
        kind=kind,
        title=override.title or "Untitled",
        original_title=override.original_title,
        year=override.year,
        premiered=override.premiered,
        tmdb_id=override.tmdb_id,
        artists=list(override.artists_json or []),
        album=override.album,
        genres=list(override.genres_json or []),
        tags=list(override.tags_json or []),
        lockdata=True if category == MediaCategory.MV else override.lockdata,
    )


def candidate_to_nfo(
    category: MediaCategory,
    parsed: ParsedMedia,
    best: MetadataCandidate | None,
    detail: MetadataRecord | None = None,
) -> NfoData:
    """Convert parsed metadata + best provider candidate/detail into NfoData."""
    kind = "musicvideo" if category == MediaCategory.MV else "movie"
    src = detail or best
    title = (src.title if src and src.title else None) or parsed.title
    original_title = src.original_title if src else None
    year = (src.year if src and src.year is not None else None) or parsed.year
    premiered = (src.premiered if src and src.premiered else None) or parsed.premiered
    artists = (src.artists if src and src.artists else None) or list(parsed.artists)
    album = src.album if src else None
    genres = (
        list(src.genres) if src and src.genres else ([] if category != MediaCategory.CONCERTS else ["演唱会"])
    )
    tags = list(src.tags) if src and src.tags else []
    directors = list(detail.directors) if detail else []
    tmdb_id = (
        detail.tmdb_id
        if detail and detail.tmdb_id
        else (best.external_id if best and best.provider == "tmdb" else None)
    )
    imdb_id = detail.imdb_id if detail else None
    plot = src.overview if src else None
    lockdata = True if (category == MediaCategory.MV or not tmdb_id) else False

    return NfoData(
        kind=kind,
        title=title,
        original_title=original_title,
        year=year,
        premiered=premiered,
        plot=plot,
        tmdb_id=tmdb_id,
        imdb_id=imdb_id,
        artists=artists,
        album=album,
        genres=genres,
        tags=tags,
        directors=directors,
        lockdata=lockdata,
    )


def effective_disc_role(unit: DiscoveredUnit, category: MediaCategory) -> DiscRole:
    """Keep multi-version/multi-disc roles valid when reclassifying across categories."""
    return unit.disc_role
