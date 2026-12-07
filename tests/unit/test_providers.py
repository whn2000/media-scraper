"""Offline mocked HTTP tests for metadata providers, caching, proxy, and rate limiting."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
import respx

from backend.core import Database, MediaCategory
from backend.providers.base import SearchQuery
from backend.providers.http_client import DEFAULT_MIN_INTERVALS, ProviderHttpClient
from backend.providers.imvdb import IMVDbProvider
from backend.providers.itunes import ITunesProvider
from backend.providers.local_art import extract_local_artwork
from backend.providers.musicbrainz import MusicBrainzProvider
from backend.providers.tmdb import TMDBProvider
from backend.providers.vgmdb import VGMdbProvider
from backend.scanner.models import DiscoveredUnit


@pytest.mark.asyncio
async def test_http_client_caching_retry_proxy_and_rate_limit(test_db: Database) -> None:
    assert DEFAULT_MIN_INTERVALS["musicbrainz"] >= 1.0

    async with ProviderHttpClient(
        db=test_db,
        proxy_url="http://127.0.0.1:20171",
        min_intervals={"itunes": 0.0, "musicbrainz": 0.02},
    ) as client:
        assert client.proxy_url == "http://127.0.0.1:20171"
        with respx.mock(assert_all_called=True) as mock_http:
            route = mock_http.get("https://example.test/data").mock(
                side_effect=[
                    httpx.Response(429, headers={"Retry-After": "0"}),
                    httpx.Response(200, json={"ok": True}),
                ]
            )
            r1 = await client.get_json("itunes", "https://example.test/data", cache_key="k:1")
            r2 = await client.get_json("itunes", "https://example.test/data", cache_key="k:1")
            assert r1 == {"ok": True}
            assert r2 == {"ok": True}
            assert route.call_count == 2  # 429 + 200 on first call, 0 calls on cache hit

        with respx.mock(assert_all_called=True) as mock_bypass:
            route2 = mock_bypass.get("https://example.test/data").mock(
                return_value=httpx.Response(200, json={"ok": "fresh"})
            )
            r3 = await client.get_json(
                "itunes", "https://example.test/data", cache_key="k:1", bypass_cache=True
            )
            assert r3 == {"ok": "fresh"}
            assert route2.call_count == 1


@pytest.mark.asyncio
async def test_tmdb_provider_search_and_detail_with_fallback(test_db: Database) -> None:
    async with ProviderHttpClient(db=test_db, min_intervals={"tmdb": 0.0}) as client:
        tmdb = TMDBProvider(client, read_token="tmdb-bearer-test", languages=["zh-CN", "en-US"])
        with respx.mock(assert_all_called=True) as mock_http:
            search_route = mock_http.get("https://api.themoviedb.org/3/search/movie").mock(
                return_value=httpx.Response(
                    200,
                    json={
                        "results": [
                            {
                                "id": 30421,
                                "title": "倩女幽魂",
                                "original_title": "倩女幽魂",
                                "release_date": "1987-07-18",
                                "overview": "书生宁采臣...",
                                "poster_path": "/p30421.jpg",
                                "backdrop_path": "/b30421.jpg",
                            }
                        ]
                    },
                )
            )
            detail_zh = mock_http.get("https://api.themoviedb.org/3/movie/30421").mock(
                side_effect=[
                    httpx.Response(
                        200,
                        json={
                            "id": 30421,
                            "title": "倩女幽魂",
                            "original_title": "倩女幽魂",
                            "release_date": "1987-07-18",
                            "overview": "",  # missing zh overview triggers fallback
                            "genres": [{"name": "奇幻"}, {"name": "爱情"}],
                            "poster_path": "/p30421.jpg",
                            "backdrop_path": "/b30421.jpg",
                            "external_ids": {"imdb_id": "tt0093978"},
                            "credits": {"cast": [{"name": "张国荣"}]},
                        },
                    ),
                    httpx.Response(
                        200,
                        json={
                            "id": 30421,
                            "title": "A Chinese Ghost Story",
                            "overview": "Classic Hong Kong fantasy film.",
                        },
                    ),
                ]
            )

            cands = await tmdb.search(
                SearchQuery(
                    category=MediaCategory.BD,
                    query="A Chinese Ghost Story",
                    title="A Chinese Ghost Story",
                    year=1987,
                )
            )
            assert len(cands) == 1
            assert cands[0].external_id == "30421"
            assert cands[0].poster_url == "https://image.tmdb.org/t/p/original/p30421.jpg"
            assert search_route.calls[0].request.headers["authorization"] == "Bearer tmdb-bearer-test"

            detail = await tmdb.get_detail("30421", MediaCategory.BD)
            assert detail is not None
            assert detail.tmdb_id == "30421"
            assert detail.imdb_id == "tt0093978"
            assert detail.overview == "Classic Hong Kong fantasy film."
            assert detail.genres == ["奇幻", "爱情"]
            assert detail_zh.call_count == 2


@pytest.mark.asyncio
async def test_itunes_provider_routing_song_fallback_and_artwork_upgrade(test_db: Database) -> None:
    async with ProviderHttpClient(db=test_db, min_intervals={"itunes": 0.0}) as client:
        itunes = ITunesProvider(client)
        with respx.mock() as mock_http:
            mock_http.get("https://itunes.apple.com/search").mock(
                side_effect=[
                    httpx.Response(200, json={"results": []}),  # JP musicVideo empty
                    httpx.Response(
                        200,
                        json={
                            "results": [
                                {
                                    "trackId": 9901,
                                    "trackName": "糸",
                                    "artistName": "花譜",
                                    "collectionName": "観測α",
                                    "primaryGenreName": "J-Pop",
                                    "releaseDate": "2019-09-11T07:00:00Z",
                                    "artworkUrl100": "https://is1.mzstatic.com/image/thumb/x/100x100bb.jpg",
                                }
                            ]
                        },
                    ),
                ]
            )

            cands = await itunes.search(
                SearchQuery(category=MediaCategory.MV, query="花譜 糸", title="糸", artists=["花譜"])
            )
            assert len(cands) == 1
            assert cands[0].artists == ["花譜"]
            assert cands[0].album == "観測α"
            assert cands[0].year == 2019
            assert cands[0].premiered == "2019-09-11"
            assert cands[0].poster_url == "https://is1.mzstatic.com/image/thumb/x/600x600bb.jpg"
            assert "country=JP" in str(mock_http.calls[0].request.url)


@pytest.mark.asyncio
async def test_musicbrainz_vgmdb_imvdb_and_local_art(test_db: Database, tmp_path: Path) -> None:
    async with ProviderHttpClient(
        db=test_db,
        min_intervals={"musicbrainz": 0.0, "vgmdb": 0.0, "imvdb": 0.0},
    ) as client:
        mb = MusicBrainzProvider(client)
        vgmdb = VGMdbProvider(client)
        imvdb_off = IMVDbProvider(client, api_key="")
        imvdb_on = IMVDbProvider(client, api_key="imvdb-key")

        assert await imvdb_off.search(SearchQuery(category=MediaCategory.MV, query="Red")) == []

        with respx.mock() as mock_http:
            mb_route = mock_http.get("https://musicbrainz.org/ws/2/recording/").mock(
                return_value=httpx.Response(
                    200,
                    json={
                        "recordings": [
                            {
                                "id": "mb-rec-1",
                                "title": "What the Hell",
                                "first-release-date": "2011-01-10",
                                "artist-credit": [{"name": "Avril Lavigne"}],
                                "releases": [
                                    {"id": "mb-rel-1", "title": "Goodbye Lullaby", "date": "2011-03-02"}
                                ],
                            }
                        ]
                    },
                )
            )
            mock_http.get("https://vgmdb.info/search/albums/KSR-001").mock(
                return_value=httpx.Response(
                    200,
                    json={
                        "results": {
                            "albums": [
                                {
                                    "link": "album/102914",
                                    "catalog": "KSR-001",
                                    "release_date": "2023-05-17",
                                    "titles": {"en": "KAIKA", "ja": "怪歌"},
                                }
                            ]
                        }
                    },
                )
            )
            mock_http.get("https://vgmdb.info/album/102914").mock(side_effect=httpx.ReadTimeout("timeout"))
            mock_http.get("https://imvdb.com/api/v1/search/videos").mock(
                return_value=httpx.Response(
                    200,
                    json={
                        "results": [
                            {
                                "id": 555,
                                "song_title": "What the Hell",
                                "year": 2011,
                                "artists": [{"name": "Avril Lavigne"}],
                                "directors": [{"entity_name": "Marcus Raboy"}],
                                "image": {"o": "https://imvdb.com/img/555.jpg"},
                            }
                        ]
                    },
                )
            )

            mb_cands = await mb.search(
                SearchQuery(
                    category=MediaCategory.MV,
                    query="Avril Lavigne What the Hell",
                    title="What the Hell",
                    artists=["Avril Lavigne"],
                )
            )
            assert len(mb_cands) == 1
            assert mb_cands[0].album == "Goodbye Lullaby"
            assert mb_cands[0].poster_url == "https://coverartarchive.org/release/mb-rel-1/front-500"
            assert "media-scraper" in mb_route.calls[0].request.headers["user-agent"]

            vg_cands = await vgmdb.search(
                SearchQuery(category=MediaCategory.BD, query="KAIKA", title="KAIKA", catalog_number="KSR-001")
            )
            assert len(vg_cands) == 1
            assert vg_cands[0].external_id == "102914"
            assert vg_cands[0].catalog_number == "KSR-001"
            assert await vgmdb.get_detail("102914", MediaCategory.BD) is None  # graceful timeout

            imv_cands = await imvdb_on.search(
                SearchQuery(category=MediaCategory.MV, query="Avril Lavigne What the Hell")
            )
            assert len(imv_cands) == 1
            assert imv_cands[0].raw_payload["directors"] == ["Marcus Raboy"]

    poster = tmp_path / "poster.jpg"
    poster.write_bytes(b"img")
    unit = DiscoveredUnit(
        source_key="mv:1",
        drive_root=tmp_path,
        category=MediaCategory.MV,
        source_path=tmp_path / "mv.mkv",
        poster_src=poster,
    )
    art = extract_local_artwork(unit)
    assert art["poster_src"] == poster
    assert art["fanart_src"] is None
