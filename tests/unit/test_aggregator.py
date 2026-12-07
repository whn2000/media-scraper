"""Unit tests for CJK/Latin token normalization, confidence scoring, and aggregation."""

from __future__ import annotations

import httpx
import pytest
import respx

from backend.core import AppConfig, Database, MediaCategory
from backend.core.db import SEEDED_ARTIST_ALIASES
from backend.providers.aggregator import MetadataAggregator, normalize_tokens, score_candidate
from backend.providers.base import MetadataCandidate, SearchQuery
from backend.providers.http_client import ProviderHttpClient


def test_normalize_tokens_handles_latin_and_cjk() -> None:
    latin = normalize_tokens("I Knew You Were Trouble (Taylor's Version)")
    assert {"knew", "you", "were", "trouble"} <= latin
    assert "version" not in latin

    cjk = normalize_tokens("花譜 不可解参(狂)")
    assert "花譜" in cjk
    assert "不可" in cjk


def test_score_candidate_rewards_exact_matches_and_penalizes_mismatches() -> None:
    aliases = {a: c for a, c, _ in SEEDED_ARTIST_ALIASES}
    query = SearchQuery(
        category=MediaCategory.MV,
        query="Taylor Swift I Knew You Were Trouble",
        title="I Knew You Were Trouble",
        artists=["Taylor Swift"],
        year=2012,
    )
    good = MetadataCandidate(
        provider="itunes",
        external_id="1",
        title="I Knew You Were Trouble",
        artists=["Taylor Swift"],
        year=2012,
    )
    wrong_year = MetadataCandidate(
        provider="itunes",
        external_id="2",
        title="I Knew You Were Trouble",
        artists=["Taylor Swift"],
        year=2021,
    )
    wrong_artist = MetadataCandidate(
        provider="itunes",
        external_id="3",
        title="Trouble",
        artists=["Coldplay"],
        year=2000,
    )

    assert score_candidate(query, good, aliases) >= 0.85
    assert score_candidate(query, wrong_year, aliases) < score_candidate(query, good, aliases)
    assert score_candidate(query, wrong_artist, aliases) < 0.60

    cjk_query = SearchQuery(
        category=MediaCategory.CONCERTS,
        query="花譜 不可解参(狂)",
        title="不可解参(狂)",
        artists=["花譜"],
        year=2022,
    )
    cjk_cand = MetadataCandidate(
        provider="tmdb",
        external_id="1008672",
        title="花谱 3rd ONE-MAN LIVE「不可解参(狂)」",
        artists=["花譜"],
        year=2022,
    )
    assert score_candidate(cjk_query, cjk_cand, aliases) >= 0.80


@pytest.mark.asyncio
async def test_aggregator_routes_deduplicates_and_ranks_candidates(
    tmp_config: AppConfig, test_db: Database
) -> None:
    tmp_config.providers.tmdb_read_token = "tok"
    async with ProviderHttpClient(
        db=test_db, min_intervals={"itunes": 0.0, "musicbrainz": 0.0, "tmdb": 0.0}
    ) as client:
        agg = MetadataAggregator(tmp_config, test_db, client=client)
        with respx.mock() as mock_http:
            mock_http.get("https://itunes.apple.com/search").mock(
                return_value=httpx.Response(
                    200,
                    json={
                        "results": [
                            {
                                "trackId": 77,
                                "trackName": "Mockingbird",
                                "artistName": "Eminem",
                                "releaseDate": "2004-04-25T07:00:00Z",
                                "primaryGenreName": "Hip-Hop/Rap",
                                "artworkUrl100": "https://img/100x100bb.jpg",
                            },
                            {
                                "trackId": 78,
                                "trackName": "Mockingbird (Tribute)",
                                "artistName": "Cover Band",
                                "releaseDate": "2010-01-01T00:00:00Z",
                                "artworkUrl100": "https://img/cover/100x100bb.jpg",
                            },
                        ]
                    },
                )
            )
            mock_http.get("https://musicbrainz.org/ws/2/recording/").mock(
                return_value=httpx.Response(200, json={"recordings": []})
            )

            cands = await agg.search_candidates(
                SearchQuery(
                    category=MediaCategory.MV,
                    query="Eminem Mockingbird",
                    title="Mockingbird",
                    artists=["Eminem"],
                    year=2004,
                )
            )
            assert len(cands) == 2
            assert cands[0].external_id == "77"
            assert cands[0].score > cands[1].score
            assert cands[0].score >= 0.85
