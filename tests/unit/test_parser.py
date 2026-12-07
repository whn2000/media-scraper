"""Unit tests for rule-based PT parser and optional LLM fallback."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
import respx

from backend.core import AppConfig, Database, DiscRole, MediaCategory
from backend.core.db import SEEDED_ARTIST_ALIASES
from backend.scanner.llm_parser import parse_with_llm_fallback
from backend.scanner.models import DiscoveredUnit
from backend.scanner.parser import parse_unit, split_and_normalize_artists


def _alias_dict() -> dict[str, str]:
    return {alias: canon for alias, canon, _ in SEEDED_ARTIST_ALIASES}


def test_split_and_normalize_artists_preserves_swift_and_splits_collabs() -> None:
    aliases = _alias_dict()
    assert split_and_normalize_artists("Taylor.Swiftft", aliases) == ["Taylor Swift"]
    assert split_and_normalize_artists("Taylor.Swiftft.&.Ed.Sheeran", aliases) == [
        "Taylor Swift",
        "Ed Sheeran",
    ]
    assert split_and_normalize_artists("Tim McGraw feat.Taylor Swift & keith Urban", aliases) == [
        "Tim McGraw",
        "Taylor Swift",
        "Keith Urban",
    ]
    assert split_and_normalize_artists("Celine Dion+R.Kelly", aliases) == ["Céline Dion", "R. Kelly"]


def test_pt_filename_fixtures_rule_only_accuracy_at_least_90_percent() -> None:
    fixtures_path = Path(__file__).resolve().parents[1] / "fixtures" / "pt_filenames.json"
    cases = json.loads(fixtures_path.read_text(encoding="utf-8"))
    assert len(cases) >= 32

    aliases = _alias_dict()
    passed = 0
    failures: list[str] = []

    for idx, case in enumerate(cases):
        cat = MediaCategory(case["category"])
        unit = DiscoveredUnit(
            source_key=f"{cat.value}:drv:{idx}",
            drive_root=Path("/mnt/hc620"),
            category=cat,
            disc_role=DiscRole.SINGLE,
            source_path=Path("/mnt/hc620") / case["name"],
            parent_dir_name=case.get("parent_dir", ""),
        )
        parsed = parse_unit(unit, aliases=aliases)

        ok = True
        exp_artists = case.get("expected_artists", [])
        if exp_artists and parsed.artists != exp_artists:
            ok = False
        if case["expected_title_contains"].lower() not in parsed.title.lower():
            ok = False
        if case.get("expected_year") is not None and parsed.year != case["expected_year"]:
            ok = False
        if case.get("expected_premiered") and parsed.premiered != case["expected_premiered"]:
            ok = False
        if case.get("expected_catalog") and parsed.catalog_number != case["expected_catalog"]:
            ok = False
        if case.get("expected_version") and parsed.version_tag != case["expected_version"]:
            ok = False

        if ok:
            passed += 1
        else:
            failures.append(f"{case['name']} -> got {parsed.model_dump()}")

    accuracy = passed / len(cases)
    assert accuracy >= 0.90, f"Rule accuracy {passed}/{len(cases)} ({accuracy:.1%}) < 90%: {failures}"


@pytest.mark.asyncio
async def test_llm_fallback_gating_caching_and_error_resilience(
    tmp_config: AppConfig, test_db: Database
) -> None:
    unit = DiscoveredUnit(
        source_key="mv:d1:ambiguous.mkv",
        drive_root=Path(tmp_config.drives[0]),
        category=MediaCategory.MV,
        source_path=Path(tmp_config.drives[0]) / "mv" / "untitled_raw_clip_01.mkv",
    )
    low_parsed = parse_unit(unit, aliases=_alias_dict())
    assert low_parsed.confidence < 0.70

    # Disabled by default -> no LLM call
    res_disabled = await parse_with_llm_fallback(unit, low_parsed, tmp_config, test_db)
    assert res_disabled.used_llm is False

    # Enable OpenAI-compatible LLM and verify invocation + caching
    tmp_config.llm.enabled = True
    tmp_config.llm.provider = "openai_compatible"
    tmp_config.llm.base_url = "https://mock-llm.local/v1"
    tmp_config.llm.api_key = "test-key"

    with respx.mock(assert_all_called=True) as mock_http:
        route = mock_http.post("https://mock-llm.local/v1/chat/completions").mock(
            return_value=httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(
                                    {
                                        "artists": ["花譜"],
                                        "title": "糸",
                                        "year": 2020,
                                        "version_tag": None,
                                    }
                                )
                            }
                        }
                    ]
                },
            )
        )
        res1 = await parse_with_llm_fallback(unit, low_parsed, tmp_config, test_db)
        res2 = await parse_with_llm_fallback(unit, low_parsed, tmp_config, test_db)

    assert route.call_count == 1  # Second call served from provider_cache
    assert res1.used_llm is True
    assert res1.artists == ["花譜"]
    assert res1.title == "糸"
    assert res2.artists == ["花譜"]

    # High confidence skips LLM even when enabled
    high_parsed = low_parsed.model_copy(
        update={"confidence": 0.90, "artists": ["Eminem"], "title": "Mockingbird"}
    )
    res_skip = await parse_with_llm_fallback(unit, high_parsed, tmp_config, test_db)
    assert res_skip.used_llm is False

    # HTTP error degrades gracefully without crashing
    unit_err = unit.model_copy(update={"source_key": "mv:d1:err.mkv", "source_path": Path("/tmp/err999.mkv")})
    with respx.mock() as mock_err:
        mock_err.post("https://mock-llm.local/v1/chat/completions").mock(return_value=httpx.Response(500))
        res_err = await parse_with_llm_fallback(unit_err, low_parsed, tmp_config, test_db)
    assert res_err.used_llm is False
    assert res_err.title == low_parsed.title
