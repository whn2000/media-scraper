"""Cross-category concert-in-MV detection and duplicate grouping."""

from __future__ import annotations

import re

from backend.core.config import AppConfig
from backend.core.models import MediaCategory
from backend.scanner.models import ClassificationResult, DiscoveredUnit, ParsedMedia

_CONCERT_KEYWORD_RE = re.compile(
    r"(?:ONE-MAN\s*LIVE|In\s*Concert|Live\s+on\s+the|Tour\s+\d{4}|演唱会|/live/|\\live\\)",
    re.IGNORECASE,
)


def _duplicate_key(unit: DiscoveredUnit, parsed: ParsedMedia) -> str:
    artists_key = ",".join(a.lower() for a in parsed.artists)
    title_key = re.sub(r"\s+", " ", parsed.title.lower()).strip()
    version_key = (parsed.version_tag or unit.version_label or "").lower()
    disc_key = str(parsed.disc_number or unit.disc_number or "")
    if unit.category == MediaCategory.MUSIC:
        leaf = str(((unit.music_meta or {}).get("leaf_dirs") or [unit.source_path.name])[0])
        return f"music|{leaf.lower()}"
    return f"{unit.category.value}|{artists_key}|{title_key}|{version_key}|{disc_key}"


def classify_units(
    items: list[tuple[DiscoveredUnit, ParsedMedia]],
    config: AppConfig,
) -> list[ClassificationResult]:
    """Flag suspected concerts inside mv/ and exact/conflicting duplicates for human review."""
    counts: dict[str, int] = {}
    keys: list[str] = []
    for unit, parsed in items:
        k = _duplicate_key(unit, parsed)
        keys.append(k)
        counts[k] = counts.get(k, 0) + 1

    results: list[ClassificationResult] = []
    for (unit, parsed), dkey in zip(items, keys, strict=True):
        reason: str | None = None
        if unit.category == MediaCategory.MV:
            dur = unit.probe.duration_sec if unit.probe else None
            if dur is not None and dur >= config.thresholds.concert_duration_min_sec:
                reason = "suspected_concert_in_mv"
            elif _CONCERT_KEYWORD_RE.search(str(unit.source_path)):
                reason = "suspected_concert_in_mv"

        if reason is None and counts[dkey] > 1:
            reason = "possible_duplicate"

        results.append(
            ClassificationResult(
                unit=unit,
                parsed=parsed,
                review_reason=reason,
                duplicate_group_key=dkey if counts[dkey] > 1 else None,
            )
        )
    return results
