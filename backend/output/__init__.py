"""Jellyfin 12.4 layout planning, NFO XML I/O, artwork/ffmpeg pipeline, and API client."""

from backend.output.artwork import ArtworkResult, resolve_artwork
from backend.output.frame_grabber import grab_frame, score_frame_image
from backend.output.jellyfin import JellyfinClient, JellyfinLibrary, JellyfinStatus
from backend.output.layout import (
    PlannedMediaLink,
    PlannedOutput,
    plan_bd_layout,
    plan_concert_layout,
    plan_layout,
    plan_mv_layout,
    sanitize_filename,
)
from backend.output.nfo import NfoData, parse_nfo, render_nfo_xml, write_nfo_if_changed

__all__ = [
    "ArtworkResult",
    "JellyfinClient",
    "JellyfinLibrary",
    "JellyfinStatus",
    "NfoData",
    "PlannedMediaLink",
    "PlannedOutput",
    "grab_frame",
    "parse_nfo",
    "plan_bd_layout",
    "plan_concert_layout",
    "plan_layout",
    "plan_mv_layout",
    "render_nfo_xml",
    "resolve_artwork",
    "sanitize_filename",
    "score_frame_image",
    "write_nfo_if_changed",
]
