"""Unit tests for music taxonomy, NetEase provider, bilingual LRC lyrics, and music scoring."""

from __future__ import annotations

import httpx
import pytest
import respx

from backend.core.config import AppConfig
from backend.core.db import Database
from backend.core.models import MediaCategory
from backend.providers.aggregator import MetadataAggregator
from backend.providers.base import MetadataCandidate, SearchQuery
from backend.providers.http_client import ProviderHttpClient


def test_music_taxonomy_and_bilingual_formatting() -> None:
    from backend.providers.music_taxonomy import (
        format_bilingual_artist,
        map_music_genre,
        normalize_music_artist,
        strip_bilingual_parens,
    )

    display, sort_name, is_cn = normalize_music_artist("陳奕迅")
    assert display == "陈奕迅"
    assert sort_name == "Eason Chan"
    assert is_cn is True

    assert format_bilingual_artist("YOASOBI", "夜游", is_chinese=False) == "YOASOBI (夜游)"
    assert format_bilingual_artist("米津玄師", "米津玄师", is_chinese=False) == "米津玄師 (米津玄师)"
    assert format_bilingual_artist("陈奕迅", "Eason Chan", is_chinese=True) == "陈奕迅"
    assert strip_bilingual_parens("YOASOBI (夜游)") == "YOASOBI"

    assert map_music_genre("Anime") == ["Anime / OST"]
    assert map_music_genre("Cantopop") == ["Cantopop"]
    assert map_music_genre("J-Pop") == ["J-Pop"]


def test_bilingual_lrc_merging_and_instrumental_skip() -> None:
    from backend.providers.lyrics import is_instrumental_track, merge_bilingual_lrc

    assert is_instrumental_track("アイドル -Instrumental-") is True
    assert is_instrumental_track("夜に駆ける (off vocal ver.)") is True
    assert is_instrumental_track("Lemon") is False

    orig = (
        "[00:00.10] 作词 : 米津玄师\n"
        "[00:01.00] 夢ならばどれほどよかったでしょう\n"
        "[00:05.20] 未だにあなたのことを夢にみる\n"
    )
    trans = "[00:01.05] 如果这是一场梦该多好\n[00:05.45] 至今仍会梦到你\n"
    merged, is_bi = merge_bilingual_lrc(orig, trans)
    assert is_bi is True
    assert "[00:01.00] 夢ならばどれほどよかったでしょう\n[00:01.00] 如果这是一场梦该多好" in merged
    assert "[00:05.20] 未だにあなたのことを夢にみる\n[00:05.20] 至今仍会梦到你" in merged
    assert merged.count("作词 : 米津玄师") == 1


@pytest.mark.asyncio
async def test_netease_lyrics_and_lrclib_fallback(tmp_path) -> None:
    from backend.providers.lyrics import fetch_track_lyrics
    from backend.providers.netease import NetEaseProvider

    cfg = AppConfig(data_dir=tmp_path / "data")
    db = Database(cfg.db_path)
    db.initialize()

    with respx.mock(assert_all_called=True) as mock_http:
        mock_http.get("https://music.163.com/api/search/get/web").mock(
            side_effect=[
                httpx.Response(
                    200,
                    json={
                        "result": {
                            "albums": [
                                {
                                    "id": 12345,
                                    "name": "アイドル",
                                    "size": 2,
                                    "publishTime": 1681257600000,
                                    "company": "Sony Music",
                                    "picUrl": "https://p1.music.126.net/idol.jpg",
                                    "subType": "Single",
                                    "artist": {"name": "YOASOBI", "alias": ["夜游"]},
                                }
                            ]
                        }
                    },
                ),
                httpx.Response(
                    200,
                    json={
                        "result": {
                            "songs": [
                                {
                                    "id": 9991,
                                    "name": "アイドル",
                                    "duration": 213000,
                                    "artists": [{"name": "YOASOBI"}],
                                }
                            ]
                        }
                    },
                ),
                httpx.Response(200, json={"result": {"songs": []}}),
            ]
        )
        mock_http.get("https://music.163.com/api/album/12345").mock(
            return_value=httpx.Response(
                200,
                json={
                    "album": {
                        "company": "Sony Music Entertainment",
                        "songs": [{"duration": 213000}, {"duration": 213200}],
                    }
                },
            )
        )
        mock_http.get("https://music.163.com/api/song/lyric").mock(
            return_value=httpx.Response(
                200,
                json={
                    "lrc": {"lyric": "[00:01.00] line1\n[00:05.00] line2"},
                    "tlyric": {"lyric": "[00:01.02] 翻译1\n[00:05.03] 翻译2"},
                },
            )
        )
        mock_http.get("https://lrclib.net/api/get").mock(
            return_value=httpx.Response(
                200,
                json={"syncedLyrics": "[00:02.00] Compass line one\n[00:06.00] Compass line two"},
            )
        )

        async with ProviderHttpClient(db=db, min_intervals={"netease": 0.0, "lrclib": 0.0}) as client:
            ne = NetEaseProvider(client)
            q = SearchQuery(
                category=MediaCategory.MUSIC,
                query="YOASOBI アイドル",
                title="アイドル",
                artists=["YOASOBI"],
                track_durations=[213.0, 213.1],
                track_count=2,
            )
            cands = await ne.search(q)
            assert len(cands) == 1
            assert cands[0].provider == "netease"
            assert cands[0].label == "Sony Music Entertainment"
            assert cands[0].artist_zh_hint == "夜游"
            assert cands[0].track_durations == [213.0, 213.2]

            lrc1, bi1, src1 = await fetch_track_lyrics(client, "YOASOBI", "アイドル", "アイドル", 213.0)
            assert src1 == "netease" and bi1 is True and "翻译1" in lrc1

            lrc2, bi2, src2 = await fetch_track_lyrics(client, "Mili", "Compass", "Compass", 200.0)
            assert src2 == "lrclib_get" and bi2 is False and "Compass line one" in lrc2


@pytest.mark.asyncio
async def test_music_scoring_and_aggregator_routing(tmp_path) -> None:
    from backend.providers.aggregator import score_music_candidate

    cfg = AppConfig(data_dir=tmp_path / "data")
    db = Database(cfg.db_path)
    db.initialize()

    q = SearchQuery(
        category=MediaCategory.MUSIC,
        query="YOASOBI アイドル",
        title="アイドル",
        artists=["YOASOBI"],
        year=2023,
        catalog_number="XSCL-73",
        track_durations=[213.0, 213.2],
        track_count=2,
        script_class="japanese",
    )
    good = MetadataCandidate(
        provider="musicbrainz",
        external_id="mb-1",
        title="アイドル",
        artists=["YOASOBI"],
        year=2023,
        catalog_number="XSCL-73",
        track_count=2,
        track_durations=[213.1, 213.5],
    )
    bad = MetadataCandidate(
        provider="itunes",
        external_id="it-2",
        title="Unrelated Live Bootleg",
        artists=["Other"],
        year=2015,
        track_count=12,
        track_durations=[100.0] * 12,
    )
    assert score_music_candidate(q, good) >= 0.90
    assert score_music_candidate(q, bad) < 0.30

    with respx.mock(assert_all_called=False) as mock_http:
        mock_http.get("https://itunes.apple.com/search").mock(
            return_value=httpx.Response(200, json={"results": []})
        )
        mock_http.get("https://music.163.com/api/search/get/web").mock(
            return_value=httpx.Response(
                200,
                json={
                    "result": {
                        "albums": [
                            {
                                "id": 555,
                                "name": "アイドル",
                                "size": 2,
                                "publishTime": 1681257600000,
                                "company": "Sony Music",
                                "picUrl": "https://p1.music.126.net/idol.jpg",
                                "artist": {"name": "YOASOBI"},
                            }
                        ]
                    }
                },
            )
        )
        mock_http.get("https://music.163.com/api/album/555").mock(
            return_value=httpx.Response(
                200,
                json={"album": {"songs": [{"duration": 213000}, {"duration": 213200}]}},
            )
        )
        mock_http.get("https://musicbrainz.org/ws/2/release/").mock(
            return_value=httpx.Response(200, json={"releases": []})
        )
        mock_http.get("https://vgmdb.info/search/albums/YOASOBI+%E3%82%A2%E3%82%A4%E3%83%89%E3%83%AB").mock(
            return_value=httpx.Response(200, text="<html></html>")
        )

        async with ProviderHttpClient(
            db=db, min_intervals={"itunes": 0.0, "netease": 0.0, "musicbrainz": 0.0, "vgmdb": 0.0}
        ) as client:
            agg = MetadataAggregator(cfg, db, client=client)
            ranked = await agg.search_candidates(q, limit=5)
            assert ranked
            assert ranked[0].provider == "netease"
            assert ranked[0].score >= 0.70


@pytest.mark.asyncio
async def test_netease_abroad_encrypted_result_does_not_crash_or_cache(tmp_path) -> None:
    from backend.providers.lyrics import fetch_track_lyrics
    from backend.providers.netease import NetEaseProvider

    cfg = AppConfig(data_dir=tmp_path / "data")
    db = Database(cfg.db_path)
    db.initialize()

    with respx.mock(assert_all_called=True) as mock_http:
        mock_http.get("https://music.163.com/api/search/get/web").mock(
            return_value=httpx.Response(200, json={"result": "35b17489deadbeef", "code": 200, "abroad": True})
        )
        mock_http.get("https://lrclib.net/api/get").mock(return_value=httpx.Response(404))
        mock_http.get("https://lrclib.net/api/search").mock(return_value=httpx.Response(200, json=[]))

        async with ProviderHttpClient(db=db, min_intervals={"netease": 0.0, "lrclib": 0.0}) as client:
            ne = NetEaseProvider(client)
            q = SearchQuery(
                category=MediaCategory.MUSIC,
                query="星尘 九光年宇宙",
                title="九光年宇宙",
                artists=["星尘"],
                track_durations=[210.0],
                track_count=1,
            )
            assert await ne.search(q) == []
            assert db.get_cache("netease:album_search:星尘 九光年宇宙") is None

            lrc, is_bi, src = await fetch_track_lyrics(client, "星尘", "九光年宇宙", "九光年宇宙", 210.0)
            assert (lrc, is_bi, src) == ("", False, "")
            assert db.get_cache("netease:song_search:星尘 九光年宇宙") is None


@pytest.mark.asyncio
async def test_lrclib_get_404_is_negative_cached(tmp_path) -> None:
    from backend.providers.lyrics import fetch_track_lyrics

    cfg = AppConfig(data_dir=tmp_path / "data")
    db = Database(cfg.db_path)
    db.initialize()

    with respx.mock(assert_all_called=True) as mock_http:
        mock_http.get("https://music.163.com/api/search/get/web").mock(
            return_value=httpx.Response(200, json={"result": {"songs": []}})
        )
        lrc_get = mock_http.get("https://lrclib.net/api/get").mock(return_value=httpx.Response(404))
        lrc_search = mock_http.get("https://lrclib.net/api/search").mock(
            return_value=httpx.Response(200, json=[])
        )

        async with ProviderHttpClient(db=db, min_intervals={"netease": 0.0, "lrclib": 0.0}) as client:
            assert await fetch_track_lyrics(client, "ArtistX", "SongY", "AlbumZ", 180.0) == ("", False, "")
            assert await fetch_track_lyrics(client, "ArtistX", "SongY", "AlbumZ", 180.0) == ("", False, "")
            assert lrc_get.call_count == 1
            assert lrc_search.call_count == 1
