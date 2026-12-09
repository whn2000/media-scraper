"""Offline mocked HTTP tests for metadata providers, caching, proxy, and rate limiting."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

import httpcore
import httpx
import pytest
import respx

from backend.core import Database, MediaCategory
from backend.providers.base import SearchQuery
from backend.providers.http_client import (
    DEFAULT_MIN_INTERVALS,
    ProviderCircuitOpenError,
    ProviderHttpClient,
)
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


@pytest.mark.asyncio
async def test_http_proxy_tunnel_start_tls_failure_does_not_leak_pool_slots() -> None:
    class _FailingTlsStream(httpcore.AsyncNetworkStream):
        def __init__(self, backend: _FakeProxyBackend) -> None:
            self._backend = backend
            self._sent_connect_ok = False

        async def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
            if not self._sent_connect_ok:
                self._sent_connect_ok = True
                return b"HTTP/1.1 200 Connection Established\r\n\r\n"
            return b""

        async def write(self, buffer: bytes, timeout: float | None = None) -> None:
            return None

        async def aclose(self) -> None:
            self._backend.closed_count += 1

        async def start_tls(
            self,
            ssl_context: object,
            server_hostname: str | None = None,
            timeout: float | None = None,
        ) -> httpcore.AsyncNetworkStream:
            raise httpcore.ConnectTimeout("simulated TLS handshake timeout")

        def get_extra_info(self, info: str) -> object:
            return False if info == "is_readable" else None

    class _FakeProxyBackend(httpcore.AsyncNetworkBackend):
        def __init__(self) -> None:
            self.closed_count = 0

        async def connect_tcp(
            self,
            host: str,
            port: int,
            timeout: float | None = None,
            local_address: str | None = None,
            socket_options: object = None,
        ) -> httpcore.AsyncNetworkStream:
            return _FailingTlsStream(self)

    backend = _FakeProxyBackend()
    async with ProviderHttpClient(
        proxy_url="http://127.0.0.1:20171",
        timeout=0.5,
        min_intervals={"vgmdb": 0.0},
    ) as client:
        proxy_pools = [
            t._pool
            for t in [client._client._transport, *client._client._mounts.values()]
            if isinstance(getattr(t, "_pool", None), httpcore.AsyncHTTPProxy)
        ]
        assert proxy_pools
        pool = proxy_pools[0]
        pool._max_connections = 2
        pool._network_backend = backend

        for _ in range(5):
            with pytest.raises(httpx.ConnectTimeout):
                await client._client.get("https://vgmdb.info/search/albums/test", timeout=httpx.Timeout(0.2))

        assert backend.closed_count == 5
        assert len(pool._connections) == 0


@pytest.mark.asyncio
async def test_http_client_recycles_client_on_pool_timeout(
    test_db: Database, caplog: pytest.LogCaptureFixture
) -> None:
    async with ProviderHttpClient(db=test_db, min_intervals={"itunes": 0.0}) as client:
        orig_client = client._client
        with caplog.at_level(logging.WARNING), respx.mock(assert_all_called=True) as mock_http:
            route = mock_http.get("https://example.test/recover").mock(
                side_effect=[
                    httpx.PoolTimeout("pool exhausted"),
                    httpx.Response(200, json={"recovered": True}),
                ]
            )
            data = await client.get_json("itunes", "https://example.test/recover")
            assert route.call_count == 2
            assert data == {"recovered": True}
            assert client._client is not orig_client
            assert orig_client.is_closed
            assert "PoolTimeout" in caplog.text


@pytest.mark.asyncio
async def test_http_client_provider_circuit_breaker_opens_and_recovers(test_db: Database) -> None:
    async with ProviderHttpClient(
        db=test_db,
        min_intervals={"vgmdb": 0.0, "itunes": 0.0},
        circuit_failure_threshold=2,
        circuit_cooldown_sec=0.05,
    ) as client:
        with respx.mock() as mock_http:
            vgmdb_404 = mock_http.get("https://vgmdb.info/notfound").mock(return_value=httpx.Response(404))
            vgmdb_timeout = mock_http.get("https://vgmdb.info/timeout").mock(
                side_effect=httpx.ReadTimeout("timeout")
            )
            itunes_ok = mock_http.get("https://itunes.apple.com/ok").mock(
                return_value=httpx.Response(200, json={"ok": 1})
            )

            for _ in range(3):
                with pytest.raises(httpx.HTTPStatusError):
                    await client.get_json("vgmdb", "https://vgmdb.info/notfound")
            assert vgmdb_404.call_count == 3  # 404 must not trip breaker

            for _ in range(2):
                with pytest.raises(httpx.ReadTimeout):
                    await client.get_json("vgmdb", "https://vgmdb.info/timeout")
            assert vgmdb_timeout.call_count == 6

            with pytest.raises(ProviderCircuitOpenError) as exc_info:
                await client.get_json("vgmdb", "https://vgmdb.info/timeout")
            assert isinstance(exc_info.value, httpx.TransportError)
            assert vgmdb_timeout.call_count == 6  # Skipped HTTP while open

            assert await client.get_json("itunes", "https://itunes.apple.com/ok") == {"ok": 1}
            assert itunes_ok.call_count == 1

            await asyncio.sleep(0.06)
            vgmdb_timeout.mock(return_value=httpx.Response(200, json={"recovered": True}))
            assert await client.get_json("vgmdb", "https://vgmdb.info/timeout") == {"recovered": True}


@pytest.mark.asyncio
async def test_http_client_bypasses_proxy_for_direct_providers_and_hosts(test_db: Database) -> None:
    async with ProviderHttpClient(
        db=test_db,
        proxy_url="http://127.0.0.1:20171",
        min_intervals={"netease": 0.0, "artwork": 0.0, "itunes": 0.0},
    ) as client:
        assert getattr(client, "_direct_client", None) is not None
        direct_netease = client._select_client("netease", "https://music.163.com/api/search/get/web")
        direct_art = client._select_client("artwork", "https://p2.music.126.net/a.jpg")
        proxied_itunes = client._select_client("itunes", "https://itunes.apple.com/search")

        assert direct_netease is client._direct_client
        assert direct_art is client._direct_client
        assert proxied_itunes is client._client
        assert direct_netease is not client._client
        assert getattr(direct_netease, "_trust_env", True) is False


@pytest.mark.asyncio
async def test_http_client_cache_validator_skips_and_refetches_invalid_payload(test_db: Database) -> None:
    test_db.set_cache(
        "ne:poison",
        "netease",
        "https://music.163.com/api/search/get/web",
        {"result": "deadbeef", "code": 200, "abroad": True},
        ttl_days=30,
    )

    def is_valid(d: object) -> bool:
        return isinstance(d, dict) and not d.get("abroad") and isinstance(d.get("result"), dict)

    async with ProviderHttpClient(db=test_db, min_intervals={"netease": 0.0}) as client:
        with respx.mock(assert_all_called=True) as mock_http:
            bad_route = mock_http.get("https://music.163.com/api/search/get/web").mock(
                side_effect=[
                    httpx.Response(200, json={"result": "hex", "code": 200, "abroad": True}),
                    httpx.Response(200, json={"result": {"songs": []}, "code": 200}),
                    httpx.Response(200, json={"result": {"songs": [{"id": 1}]}, "code": 200}),
                ]
            )
            r1 = await client.get_json(
                "netease",
                "https://music.163.com/api/search/get/web",
                cache_key="ne:bad",
                cache_validator=is_valid,
            )
            assert r1.get("abroad") is True
            assert test_db.get_cache("ne:bad") is None

            r2 = await client.get_json(
                "netease",
                "https://music.163.com/api/search/get/web",
                cache_key="ne:bad",
                cache_validator=is_valid,
            )
            assert r2 == {"result": {"songs": []}, "code": 200}
            cached = test_db.get_cache("ne:bad")
            assert cached is not None and cached.response_json == {"result": {"songs": []}, "code": 200}

            r3 = await client.get_json(
                "netease",
                "https://music.163.com/api/search/get/web",
                cache_key="ne:poison",
                cache_validator=is_valid,
            )
            assert r3 == {"result": {"songs": [{"id": 1}]}, "code": 200}
            cached_poison = test_db.get_cache("ne:poison")
            assert cached_poison is not None
            assert cached_poison.response_json == {"result": {"songs": [{"id": 1}]}, "code": 200}
            assert bad_route.call_count == 3
