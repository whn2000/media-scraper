"""Base provider interfaces and normalized metadata candidate/detail models."""

from __future__ import annotations

from typing import Any, Protocol

from pydantic import BaseModel, Field

from backend.core.models import MediaCategory


class SearchQuery(BaseModel):
    """Normalized query submitted to metadata providers."""

    category: MediaCategory
    query: str
    title: str = ""
    artists: list[str] = Field(default_factory=list)
    year: int | None = None
    catalog_number: str | None = None
    track_durations: list[float] = Field(default_factory=list)
    track_count: int = 0
    script_class: str = ""
    languages: list[str] = Field(default_factory=lambda: ["zh-CN", "zh-HK", "en-US", "ja-JP"])
    bypass_cache: bool = False


class MetadataCandidate(BaseModel):
    """Search candidate returned by an individual metadata provider."""

    provider: str
    external_id: str
    title: str
    original_title: str | None = None
    artists: list[str] = Field(default_factory=list)
    album: str | None = None
    year: int | None = None
    premiered: str | None = None
    genres: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    poster_url: str | None = None
    backdrop_url: str | None = None
    overview: str | None = None
    catalog_number: str | None = None
    track_durations: list[float] = Field(default_factory=list)
    track_count: int = 0
    label: str | None = None
    release_type: str | None = None
    artist_zh_hint: str | None = None
    mb_album_id: str | None = None
    mb_release_group_id: str | None = None
    mb_artist_id: str | None = None
    score: float = 0.0
    raw_payload: dict[str, Any] = Field(default_factory=dict)


class MetadataRecord(BaseModel):
    """Detailed metadata record fetched for a selected provider candidate."""

    provider: str
    external_id: str
    title: str
    original_title: str | None = None
    artists: list[str] = Field(default_factory=list)
    album: str | None = None
    year: int | None = None
    premiered: str | None = None
    genres: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    directors: list[str] = Field(default_factory=list)
    tmdb_id: str | None = None
    imdb_id: str | None = None
    catalog_number: str | None = None
    track_durations: list[float] = Field(default_factory=list)
    track_count: int = 0
    label: str | None = None
    release_type: str | None = None
    artist_zh_hint: str | None = None
    mb_album_id: str | None = None
    mb_release_group_id: str | None = None
    mb_artist_id: str | None = None
    poster_url: str | None = None
    backdrop_url: str | None = None
    overview: str | None = None
    raw_payload: dict[str, Any] = Field(default_factory=dict)


class BaseProvider(Protocol):
    """Unified async metadata provider contract."""

    name: str

    async def search(self, query: SearchQuery) -> list[MetadataCandidate]:
        """Search provider for ranked/unscored metadata candidates."""
        ...

    async def get_detail(self, external_id: str, category: MediaCategory) -> MetadataRecord | None:
        """Fetch detailed metadata for a single external identifier."""
        ...
