"""Unit tests for multi-artist splitting, MBID artist canonicalization, and portrait caching."""

from __future__ import annotations

import asyncio
from io import BytesIO
from pathlib import Path

import httpx
import pytest
import respx
from mutagen.flac import FLAC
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


def test_clean_artist_name_and_extended_multi_split() -> None:
    from backend.providers.music_taxonomy import (
        clean_artist_name,
        is_generic_placeholder_artist,
        is_va_artist,
        normalize_artist_key,
        split_multi_artists,
    )

    assert clean_artist_name("ＴＥＤＤＹＬＯＩＤ") == "TEDDYLOID"
    assert clean_artist_name("米津 玄師") == "米津玄師"
    assert clean_artist_name("藤原　基央") == "藤原基央"
    assert clean_artist_name("TWICE (트와이스)") == "TWICE"
    assert clean_artist_name("STAYC(스테이씨)") == "STAYC"
    assert clean_artist_name("王心凌 (Cyndi Wang)") == "王心凌"
    assert clean_artist_name("ペコリーヌ(CV.M・A・O)") == "ペコリーヌ"
    assert clean_artist_name("イサミ・アオ（CV.鈴木崚汰）") == "イサミ・アオ"
    assert clean_artist_name("Yoshiko Tsushima (CV. Aika Kobayashi)") == "Yoshiko Tsushima"
    assert clean_artist_name("ryo (supercell)") == "ryo (supercell)"

    assert normalize_artist_key("Ｒ・Ｏ・Ｎ") == normalize_artist_key("R·O·N")
    assert normalize_artist_key("発熱巫女〜ず") == normalize_artist_key("発熱巫女～ず")

    assert split_multi_artists("星尘/海伊") == ["星尘", "海伊"]
    assert split_multi_artists("星尘, 海伊") == ["星尘", "海伊"]
    assert split_multi_artists("米津玄師 & 宇多田ヒカル") == ["米津玄師", "宇多田ヒカル"]
    assert split_multi_artists("白鷺陽芽(CV.小倉唯)＆綾小路美月") == ["白鷺陽芽", "綾小路美月"]
    assert split_multi_artists("Leo/need") == ["Leo/need"]
    assert split_multi_artists("25時、ナイトコードで。") == ["25時、ナイトコードで。"]
    assert split_multi_artists("Yonezu, Kenshi") == ["Yonezu, Kenshi"]

    assert is_va_artist("Ｖ．Ａ．") is True
    assert is_va_artist("群星") is True
    assert is_generic_placeholder_artist("OST") is True
    assert is_generic_placeholder_artist("Karaoke") is True
    assert is_generic_placeholder_artist("Aimer") is False


@pytest.mark.asyncio
async def test_blackhole_mbids_bad_zh_and_deezer_placeholder_rejected(tmp_path: Path) -> None:
    from backend.providers.artist_resolver import (
        ResolvedMusicArtist,
        _artist_matches,
        _extract_mb_zh_and_aliases,
        fetch_artist_portrait,
        resolve_music_artist,
    )

    assert (
        _artist_matches(
            ResolvedMusicArtist(
                canonical_key="オーイシマサヨシ",
                canonical_name="オーイシマサヨシ",
                display_name="オーイシマサヨシ",
                sort_name="オーイシマサヨシ",
            ),
            "沢村栄純",
        )
        is False
    )

    zh_reol, al_reol = _extract_mb_zh_and_aliases(
        {
            "name": "Reol",
            "aliases": [
                {"name": "145", "locale": "zh_Hans", "type": "Artist name"},
                {"name": "群星", "locale": "zh", "type": "Artist name"},
                {"name": "VA", "locale": "en", "type": "Artist name"},
            ],
        }
    )
    assert zh_reol == ""
    assert "VA" not in al_reol and "群星" not in al_reol

    db = Database(tmp_path / "app.db")
    db.initialize()
    cache_dir = tmp_path / "artist_cache"
    real_jpg = _jpeg_bytes((600, 600), (10, 200, 120))

    async with ProviderHttpClient(
        db=db,
        min_intervals={"musicbrainz": 0.0, "deezer": 0.0, "netease": 0.0, "wikidata": 0.0, "artwork": 0.0},
    ) as client:
        # Black-hole MBID must be ignored during search and never saved
        with respx.mock(assert_all_called=True) as mock_http:
            mock_http.get("https://musicbrainz.org/ws/2/artist/").mock(
                return_value=httpx.Response(
                    200,
                    json={
                        "artists": [
                            {
                                "id": "ed49c7b4-e1dc-472e-8299-97f99de5cd8a",
                                "name": "Various Artists",
                                "score": 100,
                                "aliases": [{"name": "七森中☆ごらく部", "locale": "ja"}],
                            }
                        ]
                    },
                )
            )
            nanamori = await resolve_music_artist(
                "七森中☆ごらく部", db=db, http_client=client, bilingual=False, allow_online=True
            )
            assert nanamori.mb_artist_id is None
            assert nanamori.display_name == "七森中☆ごらく部"

        # VA / OST never hit MusicBrainz
        va = await resolve_music_artist("群星", db=db, http_client=client, bilingual=False, allow_online=True)
        assert va.canonical_name == "Various Artists"
        ost = await resolve_music_artist("OST", db=db, http_client=client, bilingual=False, allow_online=True)
        assert ost.mb_artist_id is None

        # Deezer d41d8cd9... empty avatar URL must be rejected -> falls back to NetEase
        cyndi = ResolvedMusicArtist(
            canonical_key="王心凌",
            canonical_name="王心凌",
            display_name="王心凌",
            sort_name="王心凌",
            is_chinese=True,
            mb_artist_id="ebf7170c-82b9-49bb-b392-4777c99b231c",
            aliases=["王心凌", "Cyndi Wang"],
        )
        with respx.mock(assert_all_called=True) as mock_http:
            mock_http.get("https://api.deezer.com/search/artist").mock(
                return_value=httpx.Response(
                    200,
                    json={
                        "data": [
                            {
                                "name": "Cyndi Wang",
                                "picture_xl": "https://cdn-images.dzcdn.net/images/artist/d41d8cd98f00b204e9800998ecf8427e/1000x1000-000000-80-0-0.jpg",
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
                                {"name": "王心凌", "picUrl": "https://p1.music.126.net/cyndi_real.jpg"}
                            ]
                        }
                    },
                )
            )
            mock_http.get("https://p1.music.126.net/cyndi_real.jpg").mock(
                return_value=httpx.Response(200, content=real_jpg)
            )
            act, p = await fetch_artist_portrait(
                cyndi,
                tmp_path / "cyndi" / "artist.jpg",
                db=db,
                http_client=client,
                cache_dir=cache_dir,
            )
            assert act == "netease"
            assert p is not None and p.is_file()


@pytest.mark.asyncio
async def test_sync_music_enrichment_mbid_alignment_and_multi_album(tmp_path: Path) -> None:
    from backend.core.config import AppConfig
    from backend.core.models import DiscRole, MediaCategory, MusicArtistRecord
    from backend.output.layout import PlannedMediaLink, PlannedOutput
    from backend.output.music_tags import flac_padding_info
    from backend.output.nfo import NfoData
    from backend.pipeline.music_sync import sync_music_enrichment
    from backend.scanner.models import DiscoveredUnit
    from tests.unit.test_music_tags import _make_flac

    drive = tmp_path / "hc620"
    target_root = drive / "link" / "music"
    alb_dir = target_root / "Ado"
    t1 = alb_dir / "01. 唱.flac"
    t2 = alb_dir / "02. 新時代.flac"
    _make_flac(t1, with_padding=True)
    _make_flac(t2, with_padding=True)

    # Pre-seed polluted stale shifted MBID tags and legacy `album artist` / `albumartists` on both FLACs
    for fp in (t1, t2):
        fl = FLAC(fp)
        fl["album artist"] = ["Legacy Duplicate Artist"]
        fl["albumartists"] = ["Ado", "Legacy Ado"]
        fl["musicbrainz_artistid"] = ["6df54992-1301-47cb-aef2-45662b087b9c"]
        fl["musicbrainz_albumid"] = ["stale-album-id"]
        fl.save(padding=lambda info: max(4096, info.padding))
    _, _, pre_off = flac_padding_info(t1)

    cfg = AppConfig(drives=[str(drive)], data_dir=tmp_path / "data")
    cfg.music.min_free_gb = 0.0
    cfg.music.require_reflink = False
    cfg.music.fetch_lyrics = False
    cfg.music.fetch_artist_art = False
    cfg.music.resolve_artist_mbid = True

    db = Database(tmp_path / "app.db")
    db.initialize()
    db.upsert_music_artist(
        MusicArtistRecord(
            canonical_key="洛天依",
            mb_artist_id="6df54992-1301-47cb-aef2-45662b087b9c",
            canonical_name="洛天依",
            sort_name="Luo, Tianyi",
            is_chinese=True,
            aliases_json=["洛天依"],
        )
    )
    unit = DiscoveredUnit(
        source_key="music:multi_alb",
        drive_root=drive,
        category=MediaCategory.MUSIC,
        disc_role=DiscRole.ALBUM,
        source_path=drive / "media" / "music" / "Ado",
        music_meta={
            "artist_name": "Ado",
            "album_name": "Ado",
            "tracks": [
                {"filename": "01. 唱.flac", "artist": "Ryuu / 洛天依", "album": "残夢", "date": "2024"},
                {"filename": "02. 新時代.flac", "artist": "Ado", "album": "ウタの歌", "date": "2022"},
            ],
        },
    )
    planned = PlannedOutput(
        target_dir=alb_dir,
        folder_name="Ado",
        poster_stem=alb_dir / "cover",
        links=[
            PlannedMediaLink(source_path=t1, target_path=t1),
            PlannedMediaLink(source_path=t2, target_path=t2),
        ],
    )

    async with ProviderHttpClient(db=db, min_intervals={"musicbrainz": 0.0}) as client:
        with respx.mock(assert_all_called=False) as mock_http:
            mock_http.get("https://musicbrainz.org/ws/2/artist/").mock(
                return_value=httpx.Response(200, json={"artists": []})
            )
            res = await sync_music_enrichment(
                unit,
                planned,
                target_root,
                nfo_data=NfoData(kind="movie", title="Ado", album="Ado", artists=["Ado"]),
                selected=None,
                detail=None,
                custom_poster_path=None,
                online_poster_url=None,
                config=cfg,
                http_client=client,
                cache_dir=tmp_path / "cache",
                db=db,
            )
            assert res.tags_updated == 2

    assert flac_padding_info(t1)[2] == pre_off
    fl1 = FLAC(t1)
    fl2 = FLAC(t2)
    assert fl1["album"] == ["残夢"]
    assert fl1["date"] == ["2024"]
    assert fl1["artist"] == ["Ryuu", "洛天依"]
    assert "musicbrainz_artistid" not in fl1
    assert "musicbrainz_albumid" not in fl1
    assert fl2["album"] == ["ウタの歌"]
    assert fl2["date"] == ["2022"]
    assert "album artist" not in fl1
    assert "albumartists" not in fl1
    assert "album artist" not in fl2
    assert "albumartists" not in fl2


def test_bracket_aware_split_reversed_match_and_curated_aliases() -> None:
    from backend.providers.artist_resolver import ResolvedMusicArtist, _artist_matches
    from backend.providers.music_taxonomy import (
        clean_artist_name,
        normalize_music_artist,
        split_multi_artists,
    )

    assert clean_artist_name("Poppin'Party (愛美, 大塚紗英, 西本りみ)") == "Poppin'Party"
    assert split_multi_artists("Poppin'Party (愛美, 大塚紗英, 西本りみ)") == ["Poppin'Party"]
    assert split_multi_artists("シカ部 [鹿乃子のこ, 虎視虎子, 虎視餡子, 馬車芽めめ]") == ["シカ部"]
    assert split_multi_artists("アビドス高等学校対策委員会<ホシノ(CV:花守ゆみり)、シロコ(CV:小倉唯)>") == [
        "アビドス高等学校対策委員会"
    ]
    assert split_multi_artists("ウタヒメドリームオールスターズ 【夢咲いぶき, 萩原ひまわり】") == [
        "ウタヒメドリームオールスターズ"
    ]
    assert split_multi_artists("キャロル&チューズデイ(Vo.Nai Br.XX&Celeina Ann)/アンジェラ(Vo.Alisa)") == [
        "キャロル",
        "チューズデイ",
        "アンジェラ",
    ]
    assert split_multi_artists(
        "コーロまちカド(シャミ子・桃・リリス・ミカンCV:小原好美・鬼頭明里)/shami momo"
    ) == ["コーロまちカド", "shami momo"]
    assert split_multi_artists("シャノワール(灰桜(和氣あず未)、鴉羽(楠木ともり))") == ["シャノワール"]
    assert clean_artist_name("SawanoHiroyuki[nZk]") == "SawanoHiroyuki[nZk]"
    assert clean_artist_name("ryo (supercell)") == "ryo (supercell)"
    corp_name = "(有)はしやすめwithオンパシラオールスターズ"
    assert clean_artist_name(corp_name) == corp_name
    assert split_multi_artists("Artist A (feat. 花譜, 幾田りら)") == ["Artist A", "花譜", "幾田りら"]

    miyuki = ResolvedMusicArtist(
        canonical_key="中島みゆき",
        canonical_name="中島みゆき",
        display_name="中島みゆき",
        sort_name="Nakajima, Miyuki",
        mb_artist_id="75312493-4d98-498e-8d75-62f88ceaf55c",
    )
    assert _artist_matches(miyuki, "Miyuki Nakajima") is True
    assert (
        _artist_matches(
            ResolvedMusicArtist(
                canonical_key="米津玄師",
                canonical_name="米津玄師",
                display_name="米津玄師",
                sort_name="Yonezu, Kenshi",
            ),
            "Kenshi Yonezu",
        )
        is True
    )
    assert (
        _artist_matches(
            ResolvedMusicArtist(
                canonical_key="earth, wind & fire",
                canonical_name="Earth, Wind & Fire",
                display_name="Earth, Wind & Fire",
                sort_name="Earth, Wind & Fire",
            ),
            "Wind & Fire Earth",
        )
        is False
    )
    assert (
        _artist_matches(
            ResolvedMusicArtist(
                canonical_key="オーイシマサヨシ",
                canonical_name="オーイシマサヨシ",
                display_name="オーイシマサヨシ",
                sort_name="Oishi, Masayoshi",
            ),
            "沢村栄純(CV:逢坂良太) with オーイシマサヨシ",
        )
        is False
    )

    assert normalize_music_artist("Mayday", bilingual=False)[0] == "五月天"
    assert normalize_music_artist("Lizzy Grant", bilingual=False)[0] == "Lana Del Rey"
    assert normalize_music_artist("DECO27", bilingual=False)[0] == "DECO*27"
    assert normalize_music_artist("Soutaiseiriron", bilingual=False)[0] == "相対性理論"


@pytest.mark.asyncio
async def test_resolve_music_artist_curated_overrides_stale_db_canonical(tmp_path: Path) -> None:
    from backend.core.models import MusicArtistRecord
    from backend.providers.artist_resolver import resolve_music_artist

    db = Database(tmp_path / "app.db")
    db.initialize()
    db.upsert_music_artist(
        MusicArtistRecord(
            canonical_key="lizzy grant",
            mb_artist_id="b7539c32-53e7-4908-bda3-81449c367da6",
            canonical_name="Lizzy Grant",
            sort_name="Lizzy Grant",
            aliases_json=["Lizzy Grant"],
        )
    )
    res = await resolve_music_artist("Lana Del Rey", db=db, bilingual=False, allow_online=False)
    assert res.canonical_name == "Lana Del Rey"
    assert res.display_name == "Lana Del Rey"
    assert res.sort_name == "Del Rey, Lana"
    persisted = db.get_music_artist_by_mbid("b7539c32-53e7-4908-bda3-81449c367da6")
    assert persisted is not None
    assert persisted.canonical_key == "lana del rey"
    assert persisted.canonical_name == "Lana Del Rey"
