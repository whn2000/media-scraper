"""Unit tests for cross-category and duplicate classification."""

from __future__ import annotations

from pathlib import Path

from backend.core import AppConfig, MediaCategory
from backend.scanner.classifier import classify_units
from backend.scanner.models import DiscoveredUnit, ParsedMedia, ProbeInfo


def test_classifier_flags_suspected_concerts_in_mv_and_preserves_short_live_mvs(
    tmp_config: AppConfig,
) -> None:
    long_concert = DiscoveredUnit(
        source_key="mv:d1:long_live",
        drive_root=Path(tmp_config.drives[0]),
        category=MediaCategory.MV,
        source_path=Path(tmp_config.drives[0]) / "mv" / "Unknown - Long Show.mkv",
        probe=ProbeInfo(duration_sec=5400.0),
    )
    keyword_concert = DiscoveredUnit(
        source_key="mv:d1:kw_live",
        drive_root=Path(tmp_config.drives[0]),
        category=MediaCategory.MV,
        source_path=Path(tmp_config.drives[0])
        / "mv"
        / "recovered_from_nvme_76"
        / "live"
        / "YORUSHIKA.LIVE.Zense.2024.1080p.BluRay.mkv",
    )
    short_live_mv = DiscoveredUnit(
        source_key="mv:d1:short_mv",
        drive_root=Path(tmp_config.drives[0]),
        category=MediaCategory.MV,
        source_path=Path(tmp_config.drives[0]) / "mv" / "Taylor Swift - Red (CMA Awards 2013).mkv",
        probe=ProbeInfo(duration_sec=240.0),
    )

    results = classify_units(
        [
            (long_concert, ParsedMedia(artists=["Unknown"], title="Long Show", clean_query="Long Show")),
            (keyword_concert, ParsedMedia(artists=["夜鹿"], title="Zense", clean_query="夜鹿 Zense")),
            (
                short_live_mv,
                ParsedMedia(
                    artists=["Taylor Swift"],
                    title="Red",
                    version_tag="CMA Awards 2013",
                    clean_query="Taylor Swift Red",
                ),
            ),
        ],
        tmp_config,
    )

    assert results[0].review_reason == "suspected_concert_in_mv"
    assert results[1].review_reason == "suspected_concert_in_mv"
    assert results[2].review_reason is None


def test_classifier_flags_exact_duplicates_but_keeps_distinct_resolutions(
    tmp_config: AppConfig,
) -> None:
    u_1080 = DiscoveredUnit(
        source_key="mv:d1:avril_1080",
        drive_root=Path(tmp_config.drives[0]),
        category=MediaCategory.MV,
        source_path=Path(tmp_config.drives[0]) / "mv" / "Avril.Lavigne.What.The.Hell.1080p.mkv",
    )
    u_720 = DiscoveredUnit(
        source_key="mv:d1:avril_720",
        drive_root=Path(tmp_config.drives[0]),
        category=MediaCategory.MV,
        source_path=Path(tmp_config.drives[0]) / "mv" / "Avril.Lavigne.What.The.Hell.720p.mkv",
    )
    u_dup_1 = DiscoveredUnit(
        source_key="mv:d1:last_time_1",
        drive_root=Path(tmp_config.drives[0]),
        category=MediaCategory.MV,
        source_path=Path(tmp_config.drives[0]) / "mv" / "Taylor Swift - The Last Time.mkv",
    )
    u_dup_2 = DiscoveredUnit(
        source_key="mv:d2:last_time_2",
        drive_root=Path(tmp_config.drives[1]),
        category=MediaCategory.MV,
        source_path=Path(tmp_config.drives[1]) / "mv" / "Taylor Swift - The Last Time (copy).mkv",
    )

    results = classify_units(
        [
            (
                u_1080,
                ParsedMedia(
                    artists=["Avril Lavigne"],
                    title="What the Hell",
                    version_tag="1080p",
                    clean_query="Avril Lavigne What the Hell",
                ),
            ),
            (
                u_720,
                ParsedMedia(
                    artists=["Avril Lavigne"],
                    title="What the Hell",
                    version_tag="720p",
                    clean_query="Avril Lavigne What the Hell",
                ),
            ),
            (
                u_dup_1,
                ParsedMedia(
                    artists=["Taylor Swift"], title="The Last Time", clean_query="Taylor Swift The Last Time"
                ),
            ),
            (
                u_dup_2,
                ParsedMedia(
                    artists=["Taylor Swift"], title="The Last Time", clean_query="Taylor Swift The Last Time"
                ),
            ),
        ],
        tmp_config,
    )

    assert results[0].review_reason is None
    assert results[1].review_reason is None
    assert results[2].review_reason == "possible_duplicate"
    assert results[3].review_reason == "possible_duplicate"
    assert results[2].duplicate_group_key == results[3].duplicate_group_key
