"""Domain enums and Pydantic records for core-storage."""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


class MediaCategory(StrEnum):
    """Supported target media library categories."""

    BD = "bd"
    CONCERTS = "concerts"
    MV = "mv"
    MUSIC = "music"


class DiscRole(StrEnum):
    """Physical layout structure of a discovered media unit."""

    SINGLE = "single"
    BDMV = "bdmv"
    MULTI_DISC = "multi_disc"
    MULTI_VERSION = "multi_version"
    ALBUM = "album"
    SINGLE_TRACK = "single_track"


class ItemStatus(StrEnum):
    """Lifecycle states of a discovered media item."""

    DISCOVERED = "discovered"
    PARSED = "parsed"
    MATCHED = "matched"
    NEEDS_REVIEW = "needs_review"
    APPROVED = "approved"
    SYNCED = "synced"
    IGNORED = "ignored"
    ERROR = "error"


class OverrideAction(StrEnum):
    """Persistent human review action."""

    OVERRIDE = "override"
    IGNORE = "ignore"


class JobStatus(StrEnum):
    """Execution states of background scan/sync/import jobs."""

    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


class LinkKind(StrEnum):
    """Type of artifact managed inside target directories."""

    MEDIA = "media"
    BDMV_FILE = "bdmv_file"
    NFO = "nfo"
    POSTER = "poster"
    FANART = "fanart"
    LYRICS = "lyrics"
    ARTIST_ART = "artist_art"


class MediaItemRecord(BaseModel):
    """Database record for a discovered media unit."""

    id: int | None = None
    source_key: str
    drive_root: str
    source_path: str
    category: MediaCategory
    disc_role: DiscRole = DiscRole.SINGLE
    status: ItemStatus = ItemStatus.DISCOVERED
    source_inode: str | None = None
    file_size: int | None = None
    duration_sec: float | None = None
    parsed_json: dict[str, Any] | None = None
    matched_provider: str | None = None
    matched_external_id: str | None = None
    matched_json: dict[str, Any] | None = None
    confidence: float | None = None
    review_reason: str | None = None
    target_dir: str | None = None
    target_files_json: list[str] | None = None
    created_at: str = ""
    updated_at: str = ""


class ManualOverrideRecord(BaseModel):
    """Persistent user curation rule for a source_key."""

    id: int | None = None
    source_key: str
    category: MediaCategory
    action: OverrideAction = OverrideAction.OVERRIDE
    title: str | None = None
    original_title: str | None = None
    year: int | None = None
    premiered: str | None = None
    artists_json: list[str] | None = None
    genres_json: list[str] | None = None
    tags_json: list[str] | None = None
    album: str | None = None
    tmdb_id: str | None = None
    external_id: str | None = None
    external_provider: str | None = None
    lockdata: bool = True
    version_tag: str | None = None
    disc_number: int | None = None
    poster_source: str | None = None
    poster_path: str | None = None
    fanart_path: str | None = None
    frame_timestamp_sec: float | None = None
    updated_at: str = ""


class ArtistAliasRecord(BaseModel):
    """Canonical artist alias mapping entry."""

    id: int | None = None
    alias: str
    canonical_name: str
    note: str | None = None


class ProviderCacheRecord(BaseModel):
    """Cached external metadata query result."""

    cache_key: str
    provider: str
    query_text: str
    response_json: Any
    expires_at: str | None = None
    updated_at: str = ""


class JobRecord(BaseModel):
    """Background orchestration job metadata."""

    id: int | None = None
    job_type: str
    status: JobStatus = JobStatus.RUNNING
    dry_run: bool = False
    summary_json: dict[str, Any] | None = None
    started_at: str = ""
    finished_at: str | None = None


class JobLogRecord(BaseModel):
    """Structured log line attached to a job."""

    id: int | None = None
    job_id: int
    level: str
    message: str
    created_at: str = ""


class LinkManifestRecord(BaseModel):
    """Tracked hardlink or sidecar file managed by media-scraper."""

    id: int | None = None
    item_id: int
    drive_root: str
    source_path: str | None = None
    target_path: str
    kind: LinkKind
    st_dev: int | None = None
    st_ino: int | None = None
    updated_at: str = ""


class MusicArtistRecord(BaseModel):
    """Canonicalized music artist identity keyed cleanly across sources and aliases."""

    id: int | None = None
    canonical_key: str
    mb_artist_id: str | None = None
    canonical_name: str
    sort_name: str
    zh_name: str = ""
    is_chinese: bool = False
    aliases_json: list[str] = Field(default_factory=list)
    image_url: str | None = None
    image_source: str | None = None
    image_cache_path: str | None = None
    updated_at: str = ""
