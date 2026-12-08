"""Data models for media discovery, probing, parsing, and classification."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from backend.core.models import DiscRole, MediaCategory


class ProbeInfo(BaseModel):
    """Technical stream metadata extracted via ffprobe."""

    duration_sec: float | None = None
    width: int | None = None
    height: int | None = None
    video_codec: str | None = None
    audio_codec: str | None = None
    hdr_type: str | None = None


class CompanionFile(BaseModel):
    """Additional version, angle, or disc belonging to the same DiscoveredUnit."""

    source_path: Path
    version_label: str | None = None
    disc_number: int | None = None


class DiscoveredUnit(BaseModel):
    """A logical media unit found under a physical drive source directory."""

    source_key: str
    drive_root: Path
    category: MediaCategory
    disc_role: DiscRole = DiscRole.SINGLE
    source_path: Path
    parent_dir_name: str = ""
    display_name: str = ""
    disc_number: int | None = None
    version_label: str | None = None
    extra_files: list[CompanionFile] = Field(default_factory=list)
    poster_src: Path | None = None
    fanart_src: Path | None = None
    file_size: int | None = None
    source_inode: str | None = None
    probe: ProbeInfo | None = None
    music_meta: dict[str, Any] | None = None


class ParsedMedia(BaseModel):
    """Cleaned entity fields extracted from filenames/paths and optional LLM."""

    artists: list[str] = Field(default_factory=list)
    title: str
    year: int | None = None
    premiered: str | None = None
    version_tag: str | None = None
    catalog_number: str | None = None
    disc_number: int | None = None
    clean_query: str
    confidence: float = 0.0
    parse_reasons: list[str] = Field(default_factory=list)
    used_llm: bool = False


class ClassificationResult(BaseModel):
    """Output of cross-category and duplicate review flagging."""

    unit: DiscoveredUnit
    parsed: ParsedMedia
    review_reason: str | None = None
    duplicate_group_key: str | None = None
