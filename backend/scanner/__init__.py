"""Media discovery, probing, PT parsing, and cross-category classification."""

from backend.scanner.bdmv import (
    VIDEO_EXTS,
    discover_bd_entry,
    find_main_m2ts,
    is_audio_only_bonus_dir,
    is_bdmv_root,
)
from backend.scanner.classifier import classify_units
from backend.scanner.discovery import (
    discover_all,
    discover_concerts_entry,
    discover_mv_drive,
    find_local_mv_poster,
)
from backend.scanner.llm_parser import LLMParseResult, parse_with_llm_fallback
from backend.scanner.models import (
    ClassificationResult,
    CompanionFile,
    DiscoveredUnit,
    ParsedMedia,
    ProbeInfo,
)
from backend.scanner.parser import parse_unit, split_and_normalize_artists
from backend.scanner.probe import probe_media

__all__ = [
    "ClassificationResult",
    "CompanionFile",
    "DiscoveredUnit",
    "LLMParseResult",
    "ParsedMedia",
    "ProbeInfo",
    "VIDEO_EXTS",
    "classify_units",
    "discover_all",
    "discover_bd_entry",
    "discover_concerts_entry",
    "discover_mv_drive",
    "find_local_mv_poster",
    "find_main_m2ts",
    "is_audio_only_bonus_dir",
    "is_bdmv_root",
    "parse_unit",
    "parse_with_llm_fallback",
    "probe_media",
    "split_and_normalize_artists",
]
