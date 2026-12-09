"""End-to-end integration tests for music scan, dry-run, safe CoW sync, lyrics, and Navidrome."""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
from pathlib import Path

import httpx
import pytest
import respx
from mutagen.flac import FLAC, Padding

from backend.core.config import AppConfig, NavidromeConfig
from backend.core.db import Database
from backend.core.models import DiscRole, ItemStatus, MediaCategory, MediaItemRecord
from backend.output.music_tags import flac_padding_info
from backend.pipeline.engine import PipelineOrchestrator
from backend.providers.http_client import ProviderHttpClient


def _make_padded_flac(path: Path, artist: str, album: str, title: str, *, padded: bool = True) -> None:
    exe = shutil.which("ffmpeg")
    if not exe:
        pytest.skip("ffmpeg not installed in PATH")
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            exe,
            "-y",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=1",
            "-c:a",
            "flac",
            str(path),
        ],
        check=True,
    )
    audio = FLAC(path)
    audio.clear()
    audio["ARTIST"] = [artist]
    audio["ALBUM"] = [album]
    audio["TITLE"] = [title]
    audio["DATE"] = ["2023"]
    if padded:
        pad = Padding()
        pad.length = 4096
        audio.metadata_blocks = [b for b in audio.metadata_blocks if b.code != 1] + [pad]
        audio.save(padding=lambda _info: 4096)
    else:
        audio.metadata_blocks = [b for b in audio.metadata_blocks if b.code != 1]
        audio.save(padding=lambda _info: 0)


@pytest.mark.asyncio
async def test_music_pipeline_scan_dryrun_sync_cow_idempotency(tmp_path: Path, test_db: Database) -> None:
    drive = tmp_path / "hc620"
    cfg = AppConfig(
        drives=[str(drive)],
        data_dir=tmp_path / "data",
        navidrome=NavidromeConfig(
            url="http://127.0.0.1:4533",
            username="admin",
            password="pw",
            refresh_after_sync=True,
        ),
    )
    cfg.music.min_free_gb = 0.0
    cfg.music.require_reflink = False

    src_music = drive / "media" / "music"
    alb_dir = src_music / "YOASOBI" / "[230621] アイドル [XSCL-73]"
    t1 = alb_dir / "01. アイドル.flac"
    t2 = alb_dir / "02. アイドル -Instrumental-.flac"
    _make_padded_flac(t1, "YOASOBI", "アイドル", "アイドル")
    _make_padded_flac(t2, "YOASOBI", "アイドル", "アイドル -Instrumental-")

    loose = src_music / "Loose Track.flac"
    _make_padded_flac(loose, "YOASOBI", "アイドル", "アイドル")

    from io import BytesIO

    from PIL import Image

    buf = BytesIO()
    Image.new("RGB", (600, 600), (25, 130, 210)).save(buf, format="JPEG")
    jpg_bytes = buf.getvalue()

    async with ProviderHttpClient(
        db=test_db,
        min_intervals={
            "itunes": 0.0,
            "netease": 0.0,
            "musicbrainz": 0.0,
            "vgmdb": 0.0,
            "lrclib": 0.0,
            "artwork": 0.0,
        },
    ) as client:
        orch = PipelineOrchestrator(cfg, test_db, http_client=client)
        with respx.mock(assert_all_called=False) as mock_http:
            mock_http.get("https://itunes.apple.com/search").mock(
                return_value=httpx.Response(200, json={"results": []})
            )
            mock_http.get("https://music.163.com/api/search/get/web").mock(
                side_effect=lambda req: httpx.Response(
                    200,
                    json=(
                        {
                            "result": {
                                "albums": [
                                    {
                                        "id": 888,
                                        "name": "アイドル",
                                        "size": 2,
                                        "publishTime": 1681257600000,
                                        "company": "Sony Music",
                                        "picUrl": "https://img.example.test/cover.jpg",
                                        "artist": {"name": "YOASOBI", "alias": ["夜游"]},
                                    }
                                ]
                            }
                        }
                        if req.url.params.get("type") == "10"
                        else {
                            "result": {
                                "songs": [
                                    {
                                        "id": 7771,
                                        "name": "アイドル",
                                        "duration": 1000,
                                        "artists": [{"name": "YOASOBI"}],
                                    }
                                ]
                            }
                        }
                    ),
                )
            )
            mock_http.get("https://music.163.com/api/album/888").mock(
                return_value=httpx.Response(
                    200,
                    json={
                        "album": {
                            "company": "Sony Music Entertainment",
                            "songs": [{"duration": 1000}, {"duration": 1000}],
                        }
                    },
                )
            )
            mock_http.get("https://music.163.com/api/song/lyric").mock(
                return_value=httpx.Response(
                    200,
                    json={
                        "lrc": {"lyric": "[00:00.20] 無敵の笑顔で荒らすメディア"},
                        "tlyric": {"lyric": "[00:00.22] 用无敌的笑容搅动媒体"},
                    },
                )
            )
            mock_http.get("https://musicbrainz.org/ws/2/release/").mock(
                return_value=httpx.Response(200, json={"releases": []})
            )
            mock_http.get("https://vgmdb.info/search/albums/XSCL-73").mock(
                return_value=httpx.Response(200, json={"results": {"albums": []}})
            )
            mock_http.get("https://img.example.test/cover.jpg").mock(
                return_value=httpx.Response(200, content=jpg_bytes)
            )
            mock_http.get("https://lrclib.net/api/get").mock(return_value=httpx.Response(404))
            mock_http.get("https://lrclib.net/api/search").mock(return_value=httpx.Response(200, json=[]))
            mock_http.get("https://musicbrainz.org/ws/2/artist/").mock(
                return_value=httpx.Response(
                    200,
                    json={
                        "artists": [
                            {
                                "id": "mb-yoasobi-1",
                                "name": "YOASOBI",
                                "sort-name": "YOASOBI",
                                "score": 100,
                                "country": "JP",
                                "aliases": [{"name": "夜游", "locale": "zh"}],
                            }
                        ]
                    },
                )
            )
            mock_http.get("https://api.deezer.com/search/artist").mock(
                return_value=httpx.Response(
                    200,
                    json={
                        "data": [
                            {"name": "YOASOBI", "picture_xl": "https://img.example.test/yoasobi_artist.jpg"}
                        ]
                    },
                )
            )
            mock_http.get("https://img.example.test/yoasobi_artist.jpg").mock(
                return_value=httpx.Response(200, content=jpg_bytes)
            )
            nv_scan = mock_http.get("http://127.0.0.1:4533/rest/startScan").mock(
                return_value=httpx.Response(
                    200, json={"subsonic-response": {"status": "ok", "scanStatus": {"scanning": True}}}
                )
            )

            # 1. Scan music category only
            scan_res = await orch.scan(categories=[MediaCategory.MUSIC], run_probe=False)
            assert scan_res.discovered == 2
            assert scan_res.auto_approved >= 1

            items, total = test_db.list_media_items(category=MediaCategory.MUSIC, page_size=20)
            assert total == 2
            for it in items:
                if it.status == ItemStatus.NEEDS_REVIEW and it.id is not None:
                    # Approve if single missed count match
                    test_db.upsert_media_item(it.model_copy(update={"status": ItemStatus.APPROVED}))

            # 2. Dry-run creates zero files in link/music
            dry = await orch.sync(categories=[MediaCategory.MUSIC], dry_run=True)
            assert dry.dry_run is True
            assert list((drive / "link" / "music").rglob("*")) == []

            # 3. Real sync hardlinks, breaks CoW safely, writes tags/cover/lrc, scans Navidrome
            src_pre_offset = flac_padding_info(t1)[2]
            src_pre_bytes = t1.read_bytes()

            sync1 = await orch.sync(categories=[MediaCategory.MUSIC], dry_run=False)
            assert sync1.synced_items == 2
            assert sync1.links_created == 3
            assert sync1.tags_updated >= 2
            assert sync1.lyrics_written >= 1
            assert sync1.artist_art_written >= 1
            assert sync1.navidrome_refreshed is True
            assert sync1.bad_nlink == 0
            assert nv_scan.call_count == 1

            # Verify source /media/music files untouched
            assert t1.read_bytes() == src_pre_bytes
            assert os.stat(t1).st_nlink == 1

            dst_t1 = (
                drive / "link" / "music" / "YOASOBI" / "[230621] アイドル [XSCL-73]" / "01. アイドル.flac"
            )
            dst_t2 = (
                drive
                / "link"
                / "music"
                / "YOASOBI"
                / "[230621] アイドル [XSCL-73]"
                / "02. アイドル -Instrumental-.flac"
            )
            assert dst_t1.is_file()
            assert flac_padding_info(dst_t1)[2] == src_pre_offset  # audio frames untouched
            tagged = FLAC(dst_t1)
            assert tagged["albumartist"] == ["YOASOBI (夜游)"]
            assert tagged["artists"] == ["YOASOBI (夜游)"]
            assert tagged["musicbrainz_albumartistid"] == ["mb-yoasobi-1"]
            assert tagged["catalognumber"] == ["XSCL-73"]

            # Cover, artist portrait & bilingual LRC created, instrumental LRC skipped
            assert (dst_t1.parent / "cover.jpg").is_file()
            assert (dst_t1.parent / "artist.jpg").is_file()
            assert (drive / "link" / "music" / "_Singles" / "Loose Track" / "artist.jpg").is_file()
            assert dst_t1.with_suffix(".lrc").is_file()
            assert "用无敌的笑容搅动媒体" in dst_t1.with_suffix(".lrc").read_text(encoding="utf-8")
            assert not dst_t2.with_suffix(".lrc").exists()

            # Loose single routed to _Singles/<stem>/
            dst_loose = drive / "link" / "music" / "_Singles" / "Loose Track" / "Loose Track.flac"
            assert dst_loose.is_file()

            # 4. Second sync is strictly idempotent: does not overwrite CoW-broken FLAC or re-write LRC
            sync2 = await orch.sync(categories=[MediaCategory.MUSIC], dry_run=False)
            assert sync2.links_created == 0
            assert sync2.tags_updated == 0
            assert sync2.lyrics_written == 0
            assert sync2.artist_art_written == 0
            assert sync2.navidrome_refreshed is False


@pytest.mark.asyncio
async def test_scan_with_auto_sync_links_items_immediately_one_by_one(
    tmp_path: Path, test_db: Database
) -> None:
    drive = tmp_path / "hc620"
    cfg = AppConfig(
        drives=[str(drive)],
        data_dir=tmp_path / "data",
        navidrome=NavidromeConfig(
            url="http://127.0.0.1:4533",
            username="admin",
            password="pw",
            refresh_after_sync=True,
        ),
    )
    cfg.music.min_free_gb = 0.0
    cfg.music.require_reflink = False

    src_music = drive / "media" / "music"
    alb_dir = src_music / "YOASOBI" / "[230621] アイドル [XSCL-73]"
    t1 = alb_dir / "01. アイドル.flac"
    _make_padded_flac(t1, "YOASOBI", "アイドル", "アイドル")
    src_bytes = t1.read_bytes()

    from io import BytesIO

    from PIL import Image

    buf = BytesIO()
    Image.new("RGB", (600, 600), (25, 130, 210)).save(buf, format="JPEG")
    jpg_bytes = buf.getvalue()

    async with ProviderHttpClient(
        db=test_db,
        min_intervals={
            "itunes": 0.0,
            "netease": 0.0,
            "musicbrainz": 0.0,
            "vgmdb": 0.0,
            "lrclib": 0.0,
            "artwork": 0.0,
        },
    ) as client:
        orch = PipelineOrchestrator(cfg, test_db, http_client=client)
        with respx.mock(assert_all_called=False) as mock_http:
            mock_http.get("https://itunes.apple.com/search").mock(
                return_value=httpx.Response(200, json={"results": []})
            )
            mock_http.get("https://music.163.com/api/search/get/web").mock(
                side_effect=lambda req: httpx.Response(
                    200,
                    json=(
                        {
                            "result": {
                                "albums": [
                                    {
                                        "id": 888,
                                        "name": "アイドル",
                                        "size": 1,
                                        "publishTime": 1681257600000,
                                        "company": "Sony Music",
                                        "picUrl": "https://img.example.test/cover.jpg",
                                        "artist": {"name": "YOASOBI", "alias": ["夜游"]},
                                    }
                                ]
                            }
                        }
                        if req.url.params.get("type") == "10"
                        else {"result": {"songs": []}}
                    ),
                )
            )
            mock_http.get("https://music.163.com/api/album/888").mock(
                return_value=httpx.Response(
                    200,
                    json={"album": {"company": "Sony Music", "songs": [{"duration": 1000}]}},
                )
            )
            mock_http.get("https://musicbrainz.org/ws/2/release/").mock(
                return_value=httpx.Response(200, json={"releases": []})
            )
            mock_http.get("https://vgmdb.info/search/albums/XSCL-73").mock(
                return_value=httpx.Response(200, json={"results": {"albums": []}})
            )
            mock_http.get("https://img.example.test/cover.jpg").mock(
                return_value=httpx.Response(200, content=jpg_bytes)
            )
            mock_http.get("https://lrclib.net/api/get").mock(return_value=httpx.Response(404))
            mock_http.get("https://lrclib.net/api/search").mock(return_value=httpx.Response(200, json=[]))
            mock_http.get("https://musicbrainz.org/ws/2/artist/").mock(
                return_value=httpx.Response(200, json={"artists": []})
            )
            mock_http.get("https://api.deezer.com/search/artist").mock(
                return_value=httpx.Response(200, json={"data": []})
            )
            nv_scan = mock_http.get("http://127.0.0.1:4533/rest/startScan").mock(
                return_value=httpx.Response(
                    200, json={"subsonic-response": {"status": "ok", "scanStatus": {"scanning": True}}}
                )
            )

            scan_res = await orch.scan(categories=[MediaCategory.MUSIC], run_probe=False, auto_sync=True)
            assert scan_res.discovered == 1
            assert scan_res.auto_approved == 1
            assert scan_res.synced_items == 1
            assert scan_res.sync_errors == 0
            assert nv_scan.call_count == 1

            dst_t1 = (
                drive / "link" / "music" / "YOASOBI" / "[230621] アイドル [XSCL-73]" / "01. アイドル.flac"
            )
            assert dst_t1.is_file()
            assert (dst_t1.parent / "cover.jpg").is_file()
            assert t1.read_bytes() == src_bytes
            assert os.stat(t1).st_nlink == 1

            items, _ = test_db.list_media_items(category=MediaCategory.MUSIC, page_size=10)
            assert len(items) == 1
            assert items[0].status == ItemStatus.SYNCED


@pytest.mark.asyncio
async def test_sync_only_unsynced_and_isolates_per_item_errors(tmp_path: Path, test_db: Database) -> None:
    drive = tmp_path / "hc620"
    cfg = AppConfig(drives=[str(drive)], data_dir=tmp_path / "data")
    cfg.music.min_free_gb = 0.0
    cfg.music.require_reflink = False
    cfg.music.fetch_lyrics = False
    cfg.music.fetch_artist_art = False
    cfg.music.resolve_artist_mbid = False

    valid_src = drive / "media" / "music" / "Valid Single.flac"
    _make_padded_flac(valid_src, "YOASOBI", "Valid Single", "Valid Single")

    synced_already = test_db.upsert_media_item(
        MediaItemRecord(
            source_key="music:done",
            drive_root=str(drive),
            source_path=str(drive / "media" / "music" / "Already Synced Nonexistent.flac"),
            category=MediaCategory.MUSIC,
            disc_role=DiscRole.SINGLE_TRACK,
            status=ItemStatus.SYNCED,
            target_dir=str(drive / "link" / "music" / "_Singles" / "Already Synced Nonexistent"),
            confidence=1.0,
        )
    )
    valid_item = test_db.upsert_media_item(
        MediaItemRecord(
            source_key="music:valid",
            drive_root=str(drive),
            source_path=str(valid_src),
            category=MediaCategory.MUSIC,
            disc_role=DiscRole.SINGLE_TRACK,
            status=ItemStatus.APPROVED,
            confidence=1.0,
        )
    )
    broken_item = test_db.upsert_media_item(
        MediaItemRecord(
            source_key="music:broken",
            drive_root=str(drive),
            source_path=str(drive / "media" / "music" / "Missing Single.flac"),
            category=MediaCategory.MUSIC,
            disc_role=DiscRole.SINGLE_TRACK,
            status=ItemStatus.APPROVED,
            confidence=1.0,
        )
    )

    async with ProviderHttpClient(db=test_db) as client:
        orch = PipelineOrchestrator(cfg, test_db, http_client=client)
        res = await orch.sync(
            categories=[MediaCategory.MUSIC],
            dry_run=False,
            only_unsynced=True,
            refresh_navidrome=False,
        )

    assert res.synced_items == 1
    assert res.errors == 1
    dst_valid = drive / "link" / "music" / "_Singles" / "Valid Single" / "Valid Single.flac"
    assert dst_valid.is_file()
    assert test_db.get_media_item(valid_item.id).status == ItemStatus.SYNCED  # type: ignore[arg-type, union-attr]
    assert test_db.get_media_item(broken_item.id).status == ItemStatus.APPROVED  # type: ignore[arg-type, union-attr]
    assert test_db.get_media_item(synced_already.id).status == ItemStatus.SYNCED  # type: ignore[arg-type, union-attr]


@pytest.mark.asyncio
async def test_sync_music_concurrent_albums_and_exact_dirty_budget(tmp_path: Path, test_db: Database) -> None:
    from backend.pipeline.rules import serialize_unit_snapshot
    from backend.scanner.models import DiscoveredUnit

    drive = tmp_path / "hc620"
    cfg = AppConfig(drives=[str(drive)], data_dir=tmp_path / "data")
    cfg.music.min_free_gb = 0.0
    cfg.music.require_reflink = False
    cfg.music.fetch_lyrics = False
    cfg.music.fetch_artist_art = False
    cfg.music.resolve_artist_mbid = False
    cfg.music.sync_concurrency = 4

    items_specs = [
        ("clean_1", "CleanAlbumOne", True, False),
        ("clean_2", "CleanAlbumTwo", True, False),
        ("dirty_1", "Unknown Album", False, True),
        ("dirty_2", "Unknown Album", False, True),
    ]
    created_ids: list[int] = []
    dirty_unit_sizes: list[int] = []
    src_tracks: list[tuple[Path, bytes]] = []

    for slug, orig_alb, padded, was_dirty in items_specs:
        alb_dir = drive / "media" / "music" / "ArtistA" / f"[{slug}]"
        tf = alb_dir / f"01. {slug}.flac"
        _make_padded_flac(tf, "ArtistA", orig_alb, f"Track {slug}", padded=padded)
        sz = tf.stat().st_size
        src_tracks.append((tf, tf.read_bytes()))
        if was_dirty:
            dirty_unit_sizes.append(sz)

        unit = DiscoveredUnit(
            source_key=f"music:{slug}",
            drive_root=drive,
            category=MediaCategory.MUSIC,
            disc_role=DiscRole.ALBUM,
            source_path=alb_dir,
            file_size=sz,
            music_meta={
                "leaf_dirs": [f"ArtistA/[{slug}]"],
                "tracks": [
                    {
                        "path": str(tf),
                        "filename": tf.name,
                        "title": f"Track {slug}",
                        "artist": "ArtistA",
                    }
                ],
                "was_dirty": was_dirty,
                "total_size_bytes": sz,
            },
        )
        long_title = f"Canonical Approved Album Title {slug} " + ("X" * 90)
        rec = test_db.upsert_media_item(
            MediaItemRecord(
                source_key=f"music:{slug}",
                drive_root=str(drive),
                source_path=str(alb_dir),
                category=MediaCategory.MUSIC,
                disc_role=DiscRole.ALBUM,
                status=ItemStatus.APPROVED,
                file_size=sz,
                parsed_json={
                    "title": long_title,
                    "clean_query": long_title,
                    "artists": ["ArtistA"],
                    "_unit": serialize_unit_snapshot(unit),
                },
                matched_json={
                    "selected": {
                        "provider": "musicbrainz",
                        "external_id": f"mb-{slug}",
                        "title": long_title,
                        "album": long_title,
                        "artists": ["ArtistA"],
                        "year": 2023,
                    }
                },
                confidence=0.98,
            )
        )
        assert rec.id is not None
        created_ids.append(rec.id)

    # Budget fits strictly ONE dirty album (1.5x one dirty size < 2 dirty sizes)
    one_dirty = max(dirty_unit_sizes)
    cfg.music.max_dirty_rewrite_gb = (one_dirty * 1.5) / (1024**3)

    async with ProviderHttpClient(db=test_db) as client:
        orch = PipelineOrchestrator(cfg, test_db, http_client=client)
        res = await orch.sync(
            categories=[MediaCategory.MUSIC],
            dry_run=False,
            only_unsynced=True,
            refresh_navidrome=False,
        )

    assert res.synced_items == 4
    assert res.errors == 0

    for sf, orig_bytes in src_tracks:
        assert sf.read_bytes() == orig_bytes

    rewritten_dirty = 0
    for idx, (slug, _, _, was_dirty) in enumerate(items_specs):
        saved = test_db.get_media_item(created_ids[idx])
        assert saved is not None and saved.status == ItemStatus.SYNCED
        src_track = src_tracks[idx][0]
        dst_track = drive / "link" / "music" / "ArtistA" / f"[{slug}]" / f"01. {slug}.flac"
        assert dst_track.is_file()
        fl = FLAC(dst_track)
        alb_vals = fl.get("album") or []
        is_updated = bool(alb_vals and slug in alb_vals[0])
        if not was_dirty:
            assert is_updated
            assert os.stat(dst_track).st_nlink == 1
            assert os.stat(src_track).st_nlink == 1
        elif is_updated:
            rewritten_dirty += 1
            assert os.stat(dst_track).st_nlink == 1
            assert os.stat(src_track).st_nlink == 1
            assert flac_padding_info(dst_track)[1] >= 1024
        else:
            assert os.stat(dst_track).st_nlink == 2
            assert os.stat(src_track).st_nlink == 2

    assert rewritten_dirty == 1


@pytest.mark.asyncio
async def test_scan_skips_already_synced_without_online_queries(tmp_path: Path, test_db: Database) -> None:
    drive = tmp_path / "hc620"
    cfg = AppConfig(drives=[str(drive)], data_dir=tmp_path / "data")
    cfg.music.min_free_gb = 0.0
    cfg.music.require_reflink = False
    cfg.music.fetch_lyrics = False
    cfg.music.fetch_artist_art = False
    cfg.music.resolve_artist_mbid = False

    alb_dir = drive / "media" / "music" / "YOASOBI" / "[230621] アイドル [XSCL-73]"
    t1 = alb_dir / "01. アイドル.flac"
    _make_padded_flac(t1, "YOASOBI", "アイドル", "アイドル")

    async with ProviderHttpClient(
        db=test_db,
        min_intervals={"itunes": 0.0, "netease": 0.0, "musicbrainz": 0.0, "vgmdb": 0.0, "artwork": 0.0},
    ) as client:
        orch = PipelineOrchestrator(cfg, test_db, http_client=client)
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
                                    "id": 888,
                                    "name": "アイドル",
                                    "size": 1,
                                    "publishTime": 1681257600000,
                                    "company": "Sony Music",
                                    "artist": {"name": "YOASOBI"},
                                }
                            ]
                        }
                    },
                )
            )
            mock_http.get("https://music.163.com/api/album/888").mock(
                return_value=httpx.Response(
                    200, json={"album": {"company": "Sony Music", "songs": [{"duration": 1000}]}}
                )
            )
            mock_http.get("https://musicbrainz.org/ws/2/release/").mock(
                return_value=httpx.Response(200, json={"releases": []})
            )
            mock_http.get("https://vgmdb.info/search/albums/XSCL-73").mock(
                return_value=httpx.Response(200, json={"results": {"albums": []}})
            )

            scan1 = await orch.scan(categories=[MediaCategory.MUSIC], run_probe=False, auto_sync=True)
            assert scan1.discovered == 1
            assert scan1.synced_items == 1

        # Clear provider_cache so a non-skipping scan MUST hit HTTP and fail respx.mock
        with test_db.connection() as conn:
            conn.execute("DELETE FROM provider_cache")

        with respx.mock(assert_all_called=True):
            scan2 = await orch.scan(categories=[MediaCategory.MUSIC], run_probe=False, auto_sync=True)

        assert scan2.discovered == 1
        assert scan2.auto_approved == 0
        assert scan2.synced_items == 0
        assert scan2.needs_review == 0
        assert scan2.sync_errors == 0

        items, _ = test_db.list_media_items(category=MediaCategory.MUSIC, page_size=10)
        assert len(items) == 1
        assert items[0].status == ItemStatus.SYNCED
        assert (
            drive / "link" / "music" / "YOASOBI" / "[230621] アイドル [XSCL-73]" / "01. アイドル.flac"
        ).is_file()


@pytest.mark.asyncio
async def test_scan_music_concurrent_auto_sync_streaming(tmp_path: Path, test_db: Database) -> None:
    drive = tmp_path / "hc620"
    cfg = AppConfig(drives=[str(drive)], data_dir=tmp_path / "data")
    cfg.music.min_free_gb = 0.0
    cfg.music.require_reflink = False
    cfg.music.fetch_lyrics = False
    cfg.music.fetch_artist_art = False
    cfg.music.resolve_artist_mbid = False
    cfg.music.sync_concurrency = 4

    # 1. Pre-synced album (already has target_dir on disk -> must be skipped cleanly)
    pre_src = drive / "media" / "music" / "PreArtist" / "[230101][PRE-1] PreAlbum"
    _make_padded_flac(pre_src / "01. Pre.flac", "PreArtist", "PreAlbum", "Pre")
    pre_dst = drive / "link" / "music" / "PreArtist" / "[230101][PRE-1] PreAlbum"
    pre_dst.mkdir(parents=True, exist_ok=True)
    test_db.upsert_media_item(
        MediaItemRecord(
            source_key=f"music:{drive}:media/music/PreArtist/[230101][PRE-1] PreAlbum",
            drive_root=str(drive),
            source_path=str(pre_src),
            category=MediaCategory.MUSIC,
            disc_role=DiscRole.ALBUM,
            status=ItemStatus.SYNCED,
            target_dir=str(pre_dst),
            confidence=1.0,
        )
    )

    # 2. Two new matchable albums + 1 unmatched album
    specs = [
        ("NewArtist1", "[240101][CAT-1] Song Alpha", "Song Alpha", True),
        ("NewArtist2", "[240202][CAT-2] Song Beta", "Song Beta", True),
        ("UnknownX", "[240303][ZZZ-999] Unmatched Mystery", "Unmatched Mystery", False),
    ]
    for art, folder, title, _ in specs:
        alb_dir = drive / "media" / "music" / art / folder
        _make_padded_flac(alb_dir / f"01. {title}.flac", art, title, title)

    in_flight = 0
    max_in_flight = 0

    async def _itunes_slow(req: httpx.Request) -> httpx.Response:
        nonlocal in_flight, max_in_flight
        in_flight += 1
        max_in_flight = max(max_in_flight, in_flight)
        await asyncio.sleep(0.03)
        in_flight -= 1
        return httpx.Response(200, json={"results": []})

    def _netease_search(req: httpx.Request) -> httpx.Response:
        term = req.url.params.get("s", "")
        if "Alpha" in term:
            return httpx.Response(
                200,
                json={
                    "result": {
                        "albums": [
                            {
                                "id": 101,
                                "name": "Song Alpha",
                                "size": 1,
                                "publishTime": 1704067200000,
                                "artist": {"name": "NewArtist1"},
                            }
                        ]
                    }
                },
            )
        if "Beta" in term:
            return httpx.Response(
                200,
                json={
                    "result": {
                        "albums": [
                            {
                                "id": 102,
                                "name": "Song Beta",
                                "size": 1,
                                "publishTime": 1706832000000,
                                "artist": {"name": "NewArtist2"},
                            }
                        ]
                    }
                },
            )
        return httpx.Response(200, json={"result": {"albums": []}})

    async with ProviderHttpClient(
        db=test_db,
        min_intervals={"itunes": 0.0, "netease": 0.0, "musicbrainz": 0.0, "vgmdb": 0.0, "artwork": 0.0},
    ) as client:
        orch = PipelineOrchestrator(cfg, test_db, http_client=client)
        with respx.mock(assert_all_called=False) as mock_http:
            mock_http.get("https://itunes.apple.com/search").mock(side_effect=_itunes_slow)
            mock_http.get("https://music.163.com/api/search/get/web").mock(side_effect=_netease_search)
            mock_http.get("https://music.163.com/api/album/101").mock(
                return_value=httpx.Response(200, json={"album": {"songs": [{"duration": 1000}]}})
            )
            mock_http.get("https://music.163.com/api/album/102").mock(
                return_value=httpx.Response(200, json={"album": {"songs": [{"duration": 1000}]}})
            )
            mock_http.get("https://musicbrainz.org/ws/2/release/").mock(
                return_value=httpx.Response(200, json={"releases": []})
            )
            mock_http.get(url__startswith="https://vgmdb.info/").mock(
                return_value=httpx.Response(200, json={"results": {"albums": []}})
            )

            scan_res = await orch.scan(categories=[MediaCategory.MUSIC], run_probe=False, auto_sync=True)

    assert scan_res.discovered == 4
    assert scan_res.auto_approved == 2
    assert scan_res.synced_items == 2
    assert scan_res.needs_review == 1
    assert scan_res.sync_errors == 0
    assert max_in_flight >= 2

    items, _ = test_db.list_media_items(category=MediaCategory.MUSIC, page_size=20)
    by_path = {Path(it.source_path).name: it for it in items}
    assert by_path["[230101][PRE-1] PreAlbum"].status == ItemStatus.SYNCED
    assert by_path["[240101][CAT-1] Song Alpha"].status == ItemStatus.SYNCED
    assert by_path["[240202][CAT-2] Song Beta"].status == ItemStatus.SYNCED
    assert by_path["[240303][ZZZ-999] Unmatched Mystery"].status == ItemStatus.NEEDS_REVIEW
    assert by_path["[240303][ZZZ-999] Unmatched Mystery"].review_reason == "no_metadata_match"
    assert (
        drive / "link" / "music" / "NewArtist1" / "[240101][CAT-1] Song Alpha" / "01. Song Alpha.flac"
    ).is_file()
    assert (
        drive / "link" / "music" / "NewArtist2" / "[240202][CAT-2] Song Beta" / "01. Song Beta.flac"
    ).is_file()
    assert not (drive / "link" / "music" / "UnknownX").exists()
