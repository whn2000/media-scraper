"""Unit tests for multi-artist splitting, MBID artist canonicalization, and portrait caching."""

from __future__ import annotations

import asyncio
from io import BytesIO
from pathlib import Path

import httpx
import pytest
import respx
from PIL import Image

from backend.core.db import Database
from backend.providers.http_client import ProviderHttpClient


def _jpeg_bytes(size: tuple[int, int] = (1200, 1200), color: tuple[int, int, int] = (60, 140, 220)) -> bytes:
    buf = BytesIO()
    Image.new("RGB", size, color).save(buf, format="JPEG", quality=90)
    return buf.getvalue()


def test_split_multi_artists_and_protected_names() -> None:
    from backend.providers.music_taxonomy import split_multi_artists

    assert split_multi_artists("YOASOBI feat. 几田りら") == ["YOASOBI", "几田りら"]
    assert split_multi_artists("Aimer (feat. Vaundy)") == ["Aimer", "Vaundy"]
    assert split_multi_artists("周杰伦 / 费玉清") == ["周杰伦", "费玉清"]
    assert split_multi_artists("米津玄師、宇多田ヒカル") == ["米津玄師", "宇多田ヒカル"]
    assert split_multi_artists("Artist A; Artist B") == ["Artist A", "Artist B"]
    assert split_multi_artists("A × B") == ["A", "B"]

    for protected in (
        "Simon & Garfunkel",
        "B'z",
        "V.W.P",
        "SawanoHiroyuki[nZk]",
        "AC/DC",
        "CHiCO with HoneyWorks",
    ):
        assert split_multi_artists(protected) == [protected]


@pytest.mark.asyncio
async def test_music_artist_canonicalization_prevents_splits_across_sources(tmp_path: Path) -> None:
    from backend.providers.artist_resolver import resolve_music_artist

    db = Database(tmp_path / "app.db")
    db.initialize()

    async with ProviderHttpClient(
        db=db,
        min_intervals={"musicbrainz": 0.0, "deezer": 0.0, "netease": 0.0, "wikidata": 0.0},
    ) as client:
        # Scenario A: Curated Simplified / Traditional / Native / Romaji converge identically
        r1 = await resolve_music_artist("米津玄師", db=db, http_client=client, allow_online=False)
        r2 = await resolve_music_artist("米津玄师", db=db, http_client=client, allow_online=False)
        r3 = await resolve_music_artist("Kenshi Yonezu", db=db, http_client=client, allow_online=False)
        assert r1.display_name == r2.display_name == r3.display_name == "米津玄師 (米津玄师)"
        assert r1.sort_name == r2.sort_name == r3.sort_name == "Yonezu, Kenshi"

        # Scenario B: Uncurated cross-provider drift unified by MusicBrainz MBID + cached in DB
        with respx.mock(assert_all_called=True) as mock_http:
            mb_route = mock_http.get("https://musicbrainz.org/ws/2/artist/").mock(
                return_value=httpx.Response(
                    200,
                    json={
                        "artists": [
                            {
                                "id": "mbid-aimer-001",
                                "name": "Aimer",
                                "sort-name": "Aimer",
                                "score": 100,
                                "country": "JP",
                                "aliases": [
                                    {"name": "艾梅尔", "locale": "zh_Hans"},
                                    {"name": "エメ", "locale": "ja"},
                                ],
                            }
                        ]
                    },
                )
            )
            a1 = await resolve_music_artist("Aimer", db=db, http_client=client, allow_online=True)
            assert mb_route.call_count == 1
            assert a1.mb_artist_id == "mbid-aimer-001"

            # Subsequent lookups (with zh_hint or translated alias) hit DB without calling MusicBrainz again
            a2 = await resolve_music_artist(
                "Aimer",
                db=db,
                http_client=client,
                zh_hint="艾梅尔",
                allow_online=True,
            )
            a3 = await resolve_music_artist("艾梅尔", db=db, http_client=client, allow_online=True)
            assert mb_route.call_count == 1
            assert a2.mb_artist_id == a3.mb_artist_id == "mbid-aimer-001"
            assert a1.sort_name == a2.sort_name == a3.sort_name == "Aimer"
            assert a2.display_name == a3.display_name

        # Scenario C: DB user artist_aliases override maps custom alias to curated artist
        user_aliases = {"MyCustomAlias": "YOASOBI"}
        c1 = await resolve_music_artist(
            "MyCustomAlias",
            db=db,
            http_client=client,
            user_aliases=user_aliases,
            allow_online=False,
        )
        assert c1.display_name == "YOASOBI (夜游)"
        assert c1.sort_name == "YOASOBI"


@pytest.mark.asyncio
async def test_fetch_artist_portrait_deezer_netease_wikidata_and_cache(tmp_path: Path) -> None:
    from backend.providers.artist_resolver import ResolvedMusicArtist, fetch_artist_portrait

    db = Database(tmp_path / "app.db")
    db.initialize()
    cache_dir = tmp_path / "artist_cache"
    jpg_data = _jpeg_bytes((1200, 1200))

    async with ProviderHttpClient(
        db=db,
        min_intervals={"musicbrainz": 0.0, "deezer": 0.0, "netease": 0.0, "wikidata": 0.0, "artwork": 0.0},
    ) as client:
        # 0. Compilation "Various Artists" must never fetch portraits
        va = ResolvedMusicArtist(
            canonical_key="various artists",
            canonical_name="Various Artists",
            display_name="Various Artists",
            sort_name="Various Artists",
        )
        va_action, va_path = await fetch_artist_portrait(
            va,
            tmp_path / "va" / "artist.jpg",
            db=db,
            http_client=client,
            cache_dir=cache_dir,
        )
        assert va_action == "none"
        assert va_path is None

        # 1. Deezer returns blank placeholder `/images/artist//` -> NetEase type=100 fallback succeeds
        kaf = ResolvedMusicArtist(
            canonical_key="花譜",
            canonical_name="花譜",
            display_name="花譜 (花谱)",
            sort_name="KAF",
            zh_name="花谱",
            mb_artist_id="mb-kaf-1",
            aliases=["花譜", "花谱", "KAF"],
        )
        with respx.mock(assert_all_called=True) as mock_http:
            mock_http.get("https://api.deezer.com/search/artist").mock(
                return_value=httpx.Response(
                    200,
                    json={
                        "data": [
                            {
                                "name": "花譜",
                                "picture_xl": "https://e-cdns-images.dzcdn.net/images/artist//1000x1000-000000-80-0-0.jpg",
                            }
                        ]
                    },
                )
            )
            mock_http.get("https://music.163.com/api/search/get/web").mock(
                return_value=httpx.Response(
                    200,
                    json={
                        "result": {
                            "artists": [
                                {
                                    "name": "DefaultBad",
                                    "img1v1Url": "https://p1.music.126.net/5639395138885805.jpg",
                                },
                                {
                                    "name": "花譜",
                                    "alias": ["KAF", "花谱"],
                                    "picUrl": "https://p2.music.126.net/kaf_real.jpg",
                                },
                            ]
                        }
                    },
                )
            )
            mock_http.get("https://p2.music.126.net/kaf_real.jpg").mock(
                return_value=httpx.Response(200, content=jpg_data)
            )

            out_alb1 = tmp_path / "alb1" / "artist.jpg"
            act1, path1 = await fetch_artist_portrait(
                kaf,
                out_alb1,
                db=db,
                http_client=client,
                cache_dir=cache_dir,
                max_px=1000,
            )
            assert act1 == "netease"
            assert path1 == out_alb1 and out_alb1.is_file()
            with Image.open(out_alb1) as im:
                assert max(im.size) <= 1000

        # Second album by same artist hits cache with ZERO HTTP calls
        out_alb2 = tmp_path / "alb2" / "artist.jpg"
        with respx.mock(assert_all_called=True):
            act2, path2 = await fetch_artist_portrait(
                kaf,
                out_alb2,
                db=db,
                http_client=client,
                cache_dir=cache_dir,
                max_px=1000,
            )
            assert act2 == "cache"
            assert path2 == out_alb2 and out_alb2.is_file()

        # 2. Deezer & NetEase both miss -> MusicBrainz url-rels -> Wikidata P18 -> Wikimedia Commons fallback
        wiki_artist = ResolvedMusicArtist(
            canonical_key="mili",
            canonical_name="Mili",
            display_name="Mili",
            sort_name="Mili",
            mb_artist_id="mb-mili-1",
            aliases=["Mili"],
        )
        with respx.mock(assert_all_called=True) as mock_http:
            mock_http.get("https://api.deezer.com/search/artist").mock(
                return_value=httpx.Response(200, json={"data": []})
            )
            mock_http.get("https://music.163.com/api/search/get/web").mock(
                return_value=httpx.Response(200, json={"result": {"artists": []}})
            )
            mock_http.get("https://musicbrainz.org/ws/2/artist/mb-mili-1").mock(
                return_value=httpx.Response(
                    200,
                    json={
                        "relations": [
                            {
                                "type": "wikidata",
                                "url": {"resource": "https://www.wikidata.org/wiki/Q28690512"},
                            }
                        ]
                    },
                )
            )
            mock_http.get("https://www.wikidata.org/wiki/Special:EntityData/Q28690512.json").mock(
                return_value=httpx.Response(
                    200,
                    json={
                        "entities": {
                            "Q28690512": {
                                "claims": {"P18": [{"mainsnak": {"datavalue": {"value": "Mili_Band.jpg"}}}]}
                            }
                        }
                    },
                )
            )
            mock_http.get("https://commons.wikimedia.org/wiki/Special:FilePath/Mili_Band.jpg").mock(
                return_value=httpx.Response(200, content=jpg_data)
            )

            out_wiki = tmp_path / "mili" / "artist.jpg"
            act_w, path_w = await fetch_artist_portrait(
                wiki_artist,
                out_wiki,
                db=db,
                http_client=client,
                cache_dir=cache_dir,
                max_px=1000,
            )
            assert act_w == "wikimedia"
            assert path_w == out_wiki and out_wiki.is_file()


@pytest.mark.asyncio
async def test_mb_ja_kanji_alias_not_treated_as_zh_and_country_overrides_kanji(tmp_path: Path) -> None:
    from backend.providers.artist_resolver import _extract_mb_zh_and_aliases, resolve_music_artist

    db = Database(tmp_path / "app.db")
    db.initialize()

    async with ProviderHttpClient(
        db=db,
        min_intervals={"musicbrainz": 0.0, "deezer": 0.0, "netease": 0.0, "wikidata": 0.0},
    ) as client:
        with respx.mock(assert_all_called=True) as mock_http:
            aimer_route = mock_http.get("https://musicbrainz.org/ws/2/artist/").mock(
                side_effect=[
                    httpx.Response(
                        200,
                        json={
                            "artists": [
                                {
                                    "id": "mb-aimer-real",
                                    "name": "Aimer",
                                    "sort-name": "Aimer",
                                    "score": 100,
                                    "country": "JP",
                                    "aliases": [
                                        {"name": "藤本恵実", "locale": "ja", "type": "Legal name"},
                                        {"name": "エメ", "locale": "ja", "type": "Artist name"},
                                    ],
                                }
                            ]
                        },
                    ),
                    httpx.Response(
                        200,
                        json={
                            "artists": [
                                {
                                    "id": "mb-ringo-real",
                                    "name": "椎名林檎",
                                    "sort-name": "Shiina, Ringo",
                                    "score": 100,
                                    "country": "JP",
                                    "aliases": [
                                        {"name": "Sheena Ringo", "locale": "en", "type": "Artist name"},
                                    ],
                                }
                            ]
                        },
                    ),
                ]
            )

            # 1. Japanese Kanji legal name (`locale=ja`) must not become `Aimer (藤本恵実)`
            aimer = await resolve_music_artist("Aimer", db=db, http_client=client, allow_online=True)
            assert aimer.mb_artist_id == "mb-aimer-real"
            assert aimer.display_name == "Aimer"
            assert aimer.zh_name == ""
            assert aimer.is_chinese is False

            eme = await resolve_music_artist("エメ", db=db, http_client=client, allow_online=True)
            assert eme.mb_artist_id == "mb-aimer-real"
            assert eme.display_name == "Aimer"
            assert aimer_route.call_count == 1

            # 2. Uncurated Japanese Kanji stage name with `country=JP` must set is_chinese=False
            ringo = await resolve_music_artist("椎名林檎", db=db, http_client=client, allow_online=True)
            assert ringo.mb_artist_id == "mb-ringo-real"
            assert ringo.is_chinese is False
            assert ringo.display_name == "椎名林檎"

            ringo_en = await resolve_music_artist(
                "Sheena Ringo", db=db, http_client=client, allow_online=True
            )
            assert ringo_en.mb_artist_id == "mb-ringo-real"
            assert ringo_en.display_name == "椎名林檎"
            assert aimer_route.call_count == 2

    # 3. `zh_Hans` is preferred over `zh_Hant_TW` and `Legal name`
    zh_picked, _ = _extract_mb_zh_and_aliases(
        {
            "name": "Dummy",
            "aliases": [
                {"name": "合法原名", "locale": "zh", "type": "Legal name"},
                {"name": "繁中譯名", "locale": "zh_Hant_TW", "type": "Artist name"},
                {"name": "简中译名", "locale": "zh_Hans", "type": "Artist name"},
            ],
        }
    )
    assert zh_picked == "简中译名"


@pytest.mark.asyncio
async def test_fetch_artist_portrait_netease_abroad_and_negative_cache(tmp_path: Path) -> None:
    from backend.providers.artist_resolver import ResolvedMusicArtist, fetch_artist_portrait

    db = Database(tmp_path / "app.db")
    db.initialize()
    cache_dir = tmp_path / "artist_cache"
    artist = ResolvedMusicArtist(
        canonical_key="zclear_p",
        canonical_name="zclear_p",
        display_name="zclear_p",
        sort_name="zclear_p",
        mb_artist_id="mb-zclear-1",
        aliases=["zclear_p"],
    )

    async with ProviderHttpClient(
        db=db,
        min_intervals={"musicbrainz": 0.0, "deezer": 0.0, "netease": 0.0, "wikidata": 0.0, "artwork": 0.0},
    ) as client:
        with respx.mock(assert_all_called=True) as mock_http:
            mock_http.get("https://api.deezer.com/search/artist").mock(
                return_value=httpx.Response(200, json={"data": []})
            )
            mock_http.get("https://music.163.com/api/search/get/web").mock(
                return_value=httpx.Response(200, json={"result": "hexpoison", "code": 200, "abroad": True})
            )
            mock_http.get("https://musicbrainz.org/ws/2/artist/mb-zclear-1").mock(
                return_value=httpx.Response(200, json={"relations": []})
            )

            act1, path1 = await fetch_artist_portrait(
                artist,
                tmp_path / "a1" / "artist.jpg",
                db=db,
                http_client=client,
                cache_dir=cache_dir,
            )
            assert (act1, path1) == ("none", None)
            assert db.get_cache("netease:artist:zclear_p") is None

        # Second call for same un-pictured artist hits negative cache with ZERO HTTP calls
        with respx.mock(assert_all_called=True):
            act2, path2 = await fetch_artist_portrait(
                artist,
                tmp_path / "a2" / "artist.jpg",
                db=db,
                http_client=client,
                cache_dir=cache_dir,
            )
            assert (act2, path2) == ("none", None)


@pytest.mark.asyncio
async def test_fetch_artist_portrait_concurrent_dedup_no_tmp_collision(tmp_path: Path) -> None:
    from backend.providers.artist_resolver import ResolvedMusicArtist, fetch_artist_portrait

    db = Database(tmp_path / "app.db")
    db.initialize()
    cache_dir = tmp_path / "artist_cache"
    jpg_data = _jpeg_bytes((800, 800))
    artist = ResolvedMusicArtist(
        canonical_key="sennarin",
        canonical_name="Sennarin",
        display_name="Sennarin",
        sort_name="Sennarin",
        mb_artist_id="mb-sennarin-1",
        aliases=["Sennarin"],
    )

    async with ProviderHttpClient(
        db=db,
        min_intervals={"musicbrainz": 0.0, "deezer": 0.0, "netease": 0.0, "wikidata": 0.0, "artwork": 0.0},
    ) as client:
        with respx.mock(assert_all_called=True) as mock_http:
            dz_route = mock_http.get("https://api.deezer.com/search/artist").mock(
                return_value=httpx.Response(
                    200,
                    json={"data": [{"name": "Sennarin", "picture_xl": "https://img.test/sennarin.jpg"}]},
                )
            )

            async def _slow_img(_req: httpx.Request) -> httpx.Response:
                await asyncio.sleep(0.01)
                return httpx.Response(200, content=jpg_data)

            img_route = mock_http.get("https://img.test/sennarin.jpg").mock(side_effect=_slow_img)

            targets = [tmp_path / f"alb{i}" / "artist.jpg" for i in range(3)]
            results = await asyncio.gather(
                *(
                    fetch_artist_portrait(
                        artist,
                        tgt,
                        db=db,
                        http_client=client,
                        cache_dir=cache_dir,
                    )
                    for tgt in targets
                )
            )

            assert dz_route.call_count == 1
            assert img_route.call_count == 1
            assert results[0][0] in ("deezer", "cache")
            for idx, (act, path) in enumerate(results):
                assert act in ("deezer", "cache")
                assert path == targets[idx] and targets[idx].is_file()
                with Image.open(targets[idx]) as im:
                    assert im.size == (800, 800)
            assert list(cache_dir.glob("*.tmp*")) == []
            assert list(cache_dir.glob(".dl_*")) == []
