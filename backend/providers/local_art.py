"""Local companion artwork adapter wrapping scanner-discovered paths."""

from __future__ import annotations

from pathlib import Path

from backend.scanner.models import DiscoveredUnit


def extract_local_artwork(unit: DiscoveredUnit) -> dict[str, Path | None]:
    """Return validated companion poster/fanart paths from a DiscoveredUnit."""
    poster = unit.poster_src if unit.poster_src and unit.poster_src.is_file() else None
    fanart = unit.fanart_src if unit.fanart_src and unit.fanart_src.is_file() else None
    return {"poster_src": poster, "fanart_src": fanart}
