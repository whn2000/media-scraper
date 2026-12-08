"""End-to-end integration tests for music scan, dry-run, safe CoW sync, lyrics, and Navidrome."""

from __future__ import annotations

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
from backend.core.models import ItemStatus, MediaCategory
from backend.output.music_tags import flac_padding_info
from backend.pipeline.engine import PipelineOrchestrator
from backend.providers.http_client import ProviderHttpClient


def _make_padded_flac(path: Path, artist: str, album: str, title: str) -> None:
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
    pad = Padding()
    pad.length = 4096
    audio.metadata_blocks = [b for b in audio.metadata_blocks if b.code != 1] + [pad]
    audio.save(padding=lambda _info: 4096)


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
