"""End-to-end dual-drive integration tests for PipelineOrchestrator and PipelineScheduler."""

from __future__ import annotations

import asyncio
import io
import os
import subprocess
from pathlib import Path

import httpx
import pytest
import respx
from PIL import Image

from backend.core import AppConfig, Database, ItemStatus, JobStatus, MediaCategory
from backend.core.hardlink import verify_hardlinks
from backend.pipeline import (
    ApprovePayload,
    JobAlreadyRunningError,
    PipelineOrchestrator,
    PipelineScheduler,
)
from backend.providers.http_client import ProviderHttpClient


def _make_jpeg_bytes(color: tuple[int, int, int] = (40, 140, 210)) -> bytes:
    buf = io.BytesIO()
    img = Image.new("RGB", (400, 400), color=color)
    for x in range(0, 400, 4):
        for y in range(0, 400, 4):
            img.putpixel((x, y), ((x * 5) % 255, (y * 9) % 255, color[2]))
    img.save(buf, format="JPEG", quality=95)
    return buf.getvalue()


def _make_ffmpeg_clip(dst: Path) -> None:
    cmd = [
        "ffmpeg",
        "-y",
        "-f",
        "lavfi",
        "-i",
        "color=c=black:s=320x180:d=1",
        "-f",
        "lavfi",
        "-i",
        "smptebars=s=320x180:d=2",
        "-filter_complex",
        "[0:v][1:v]concat=n=2:v=1:a=0[v]",
        "-map",
        "[v]",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        str(dst),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30, check=False)
    assert proc.returncode == 0, proc.stderr


def _touch_bdmv(disc_root: Path) -> None:
    (disc_root / "BDMV" / "STREAM").mkdir(parents=True, exist_ok=True)
    (disc_root / "BDMV" / "index.bdmv").write_bytes(b"INDX")
    (disc_root / "BDMV" / "STREAM" / "00001.m2ts").write_bytes(b"STREAM-DATA")
    (disc_root / "CERTIFICATE").mkdir(parents=True, exist_ok=True)
    (disc_root / "CERTIFICATE" / "id.bdmv").write_bytes(b"CERT")


def _setup_dual_drive_sources(cfg: AppConfig) -> dict[str, Path]:
    da = Path(cfg.drives[0])
    db = Path(cfg.drives[1])

    # BD: single Remux + multi-disc BDMV + skipped audio bonus CD
    remux = da / "bd" / "A.Chinese.Ghost.Story.1987.2160p.Blu-ray.Remux.mkv"
    remux.write_bytes(b"remux-bytes")

    box = da / "bd" / "[BDMV][260909][Cosmic Princess Kaguya][特装限定版]"
    _touch_bdmv(box / "Disc 1" / "COSMIC")
    _touch_bdmv(box / "Disc 2" / "COSMIC")
    bonus = box / "Disc 3" / "特典CD"
    bonus.mkdir(parents=True)
    (bonus / "01.flac").write_bytes(b"audio-only")

    # Concerts: 1 TMDB hit + 1 unindexed livestream
    kaika = da / "media" / "live" / "240114 KAF 4th ONE-MAN LIVE「KAIKA」.mp4"
    kaika.write_bytes(b"kaika-bytes")
    offkai = da / "media" / "live" / "OffKai_Gen5_Kaf_2026-7-26.mp4"
    offkai.write_bytes(b"offkai-bytes")

    # MV: 1 with local poster, 1 iTunes online, 1 real ffmpeg clip (no match), 1 misplaced concert
    mv_ad_dir = db / "mv" / "Adrenalina 2014.WEBRip.4K-CMCTV"
    mv_ad_dir.mkdir(parents=True)
    ad_vid = mv_ad_dir / "Ricky Martin+Wisin+Jennifer Lopez - Adrenalina 2014-CMCTV.mkv"
    ad_vid.write_bytes(b"adrenalina")
    ad_jpg = mv_ad_dir / "cover.jpg"
    ad_jpg.write_bytes(_make_jpeg_bytes((220, 60, 40)))

    mocking = db / "mv" / "Eminem-Mockingbird.DVDRip.x264.AAC-CMCT.mkv"
    mocking.write_bytes(b"mockingbird")

    stage_clip = db / "mv" / "Unknown - Stage Clip.mp4"
    _make_ffmpeg_clip(stage_clip)

    misplaced_dir = db / "mv" / "recovered_from_nvme_76" / "live"
    misplaced_dir.mkdir(parents=True)
    yorushika = misplaced_dir / "YORUSHIKA.LIVE.Zense.2024.1080p.BluRay.mkv"
    yorushika.write_bytes(b"yorushika-zense")

    return {
        "remux": remux,
        "kaika": kaika,
        "offkai": offkai,
        "ad_vid": ad_vid,
        "ad_jpg": ad_jpg,
        "mocking": mocking,
        "stage_clip": stage_clip,
        "yorushika": yorushika,
    }


def _mock_providers_and_jellyfin(mock_http: respx.MockRouter, jpg_bytes: bytes) -> dict[str, respx.Route]:
    def tmdb_search(request: httpx.Request) -> httpx.Response:
        q = (request.url.params.get("query") or "").lower()
        if "ghost story" in q:
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "id": 30421,
                            "title": "倩女幽魂",
                            "original_title": "A Chinese Ghost Story",
                            "release_date": "1987-07-18",
                            "overview": "经典奇幻电影。",
                            "poster_path": "/30421.jpg",
                        }
                    ]
                },
            )
        if "cosmic princess" in q:
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "id": 1575337,
                            "title": "超辉夜姬！",
                            "original_title": "Cosmic Princess Kaguya",
                            "release_date": "2026-09-09",
                            "overview": "动画电影。",
                            "poster_path": "/1575337.jpg",
                        }
                    ]
                },
            )
        if "kaika" in q:
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "id": 1644563,
                            "title": "花谱 4th ONE-MAN LIVE「KAIKA」",
                            "original_title": "花譜 4th ONE-MAN LIVE「怪歌」",
                            "release_date": "2024-01-14",
                            "overview": "花譜 4th ONE-MAN LIVE。",
                            "poster_path": "/1644563.jpg",
                        }
                    ]
                },
            )
        return httpx.Response(200, json={"results": []})

    def tmdb_detail(request: httpx.Request) -> httpx.Response:
        mid = request.url.path.rsplit("/", 1)[-1]
        titles = {
            "30421": ("倩女幽魂", "1987-07-18", "经典奇幻电影。"),
            "1575337": ("超辉夜姬！", "2026-09-09", "动画电影。"),
            "1644563": ("花谱 4th ONE-MAN LIVE「怪歌」", "2024-01-14", "花譜第四次个人演唱会。"),
        }
        t, rel, ov = titles.get(mid, ("Unknown", "2024-01-01", ""))
        return httpx.Response(
            200,
            json={
                "id": int(mid),
                "title": t,
                "release_date": rel,
                "overview": ov,
                "genres": [{"name": "音乐"}],
                "poster_path": f"/{mid}.jpg",
            },
        )

    def itunes_search(request: httpx.Request) -> httpx.Response:
        term = (request.url.params.get("term") or "").lower()
        if "adrenalina" in term:
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "trackId": 1001,
                            "trackName": "Adrenalina",
                            "artistName": "Ricky Martin",
                            "collectionName": "A Quien Quiera Escuchar",
                            "primaryGenreName": "Latin",
                            "releaseDate": "2014-03-03T00:00:00Z",
                            "artworkUrl100": "https://img.test/adrenalina/100x100bb.jpg",
                        }
                    ]
                },
            )
        if "mockingbird" in term:
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "trackId": 1002,
                            "trackName": "Mockingbird",
                            "artistName": "Eminem",
                            "collectionName": "Encore",
                            "primaryGenreName": "Hip-Hop/Rap",
                            "releaseDate": "2004-04-25T00:00:00Z",
                            "artworkUrl100": "https://img.test/mockingbird/100x100bb.jpg",
                        }
                    ]
                },
            )
        return httpx.Response(200, json={"results": []})

    mock_http.get("https://api.themoviedb.org/3/search/movie").mock(side_effect=tmdb_search)
    mock_http.get(url__regex=r"https://api\.themoviedb\.org/3/movie/\d+").mock(side_effect=tmdb_detail)
    mock_http.get("https://itunes.apple.com/search").mock(side_effect=itunes_search)
    mock_http.get("https://musicbrainz.org/ws/2/recording/").mock(
        return_value=httpx.Response(200, json={"recordings": []})
    )
    mock_http.get(url__regex=r"https://vgmdb\.info/.*").mock(
        return_value=httpx.Response(200, json={"results": {"albums": []}})
    )
    mock_http.get(url__regex=r"https://(image\.tmdb\.org|img\.test)/.*").mock(
        return_value=httpx.Response(200, content=jpg_bytes)
    )

    jf_libs = mock_http.get("http://127.0.0.1:8097/Library/VirtualFolders").mock(
        return_value=httpx.Response(
            200,
            json=[
                {"Name": "BD原盘", "ItemId": "lib-bd", "CollectionType": "movies", "Locations": []},
                {"Name": "演唱会", "ItemId": "lib-con", "CollectionType": "movies", "Locations": []},
                {"Name": "MV", "ItemId": "lib-mv", "CollectionType": "musicvideos", "Locations": []},
            ],
        )
    )
    jf_refresh = mock_http.post(url__regex=r"http://127\.0\.0\.1:8097/Items/.*/Refresh").mock(
        return_value=httpx.Response(204)
    )
    return {"jf_libs": jf_libs, "jf_refresh": jf_refresh}


@pytest.mark.asyncio
async def test_pipeline_e2e_scan_dryrun_sync_review_idempotency_and_ignore(
    tmp_config: AppConfig, test_db: Database
) -> None:
    tmp_config.providers.tmdb_read_token = "tmdb-tok"
    tmp_config.jellyfin.url = "http://127.0.0.1:8097"
    tmp_config.jellyfin.api_key = "jf-tok"

    paths = _setup_dual_drive_sources(tmp_config)
    jpg_bytes = _make_jpeg_bytes()

    async with ProviderHttpClient(
        db=test_db,
        min_intervals={"tmdb": 0.0, "itunes": 0.0, "musicbrainz": 0.0, "vgmdb": 0.0, "artwork": 0.0},
    ) as client:
        orch = PipelineOrchestrator(tmp_config, test_db, http_client=client)
        with respx.mock() as mock_http:
            routes = _mock_providers_and_jellyfin(mock_http, jpg_bytes)

            # 1. Scan discovers 9 units (3 BD + 2 Concert + 4 MV; bonus CD skipped)
            scan_res = await orch.scan(run_probe=False)
            assert scan_res.discovered == 9
            assert scan_res.auto_approved >= 6

            all_items, total = test_db.list_media_items(page_size=50)
            assert total == 9
            by_name = {Path(i.source_path).name: i for i in all_items}
            assert by_name["OffKai_Gen5_Kaf_2026-7-26.mp4"].status == ItemStatus.NEEDS_REVIEW
            assert by_name["Unknown - Stage Clip.mp4"].status == ItemStatus.NEEDS_REVIEW
            assert by_name["YORUSHIKA.LIVE.Zense.2024.1080p.BluRay.mkv"].status == ItemStatus.NEEDS_REVIEW
            assert (
                by_name["YORUSHIKA.LIVE.Zense.2024.1080p.BluRay.mkv"].review_reason
                == "suspected_concert_in_mv"
            )

            # 2. Dry-run creates zero files on disk
            dry_res = await orch.sync(dry_run=True)
            assert dry_res.dry_run is True
            assert len(dry_res.plans) >= 6
            for drv in tmp_config.drives:
                for rel in ("link/bd", "link/concerts", "link/mv"):
                    assert list((Path(drv) / rel).rglob("*")) == []

            # 3. Real sync creates hardlinks, NFOs, artwork, and calls Jellyfin 12.4
            sync_res = await orch.sync(dry_run=False)
            assert sync_res.links_created > 0
            assert sync_res.bad_nlink == 0
            assert routes["jf_refresh"].call_count >= 1
            for call in routes["jf_libs"].calls:
                assert call.request.headers["authorization"] == 'MediaBrowser Token="jf-tok"'

            # Verify Disc 2 movie.nfo and local MV poster hardlink
            da, db_drv = Path(tmp_config.drives[0]), Path(tmp_config.drives[1])
            d2_nfo = da / "link" / "bd" / "超辉夜姬！ - Disc 2 (2026) [tmdbid-1575337]" / "movie.nfo"
            assert d2_nfo.is_file()
            assert "Disc 2" in d2_nfo.read_text(encoding="utf-8")

            ad_poster = (
                db_drv
                / "link"
                / "mv"
                / "Ricky Martin - Adrenalina (2014)"
                / "Ricky Martin - Adrenalina (2014)-poster.jpg"
            )
            assert ad_poster.is_file()
            assert os.stat(ad_poster).st_ino == os.stat(paths["ad_jpg"]).st_ino

            # 4. Manual review: reclassify misplaced Yorushika concert + approve Stage Clip with frame grab
            y_item = by_name["YORUSHIKA.LIVE.Zense.2024.1080p.BluRay.mkv"]
            assert y_item.id is not None
            y_updated = await orch.approve_item(
                y_item.id,
                ApprovePayload(
                    category=MediaCategory.CONCERTS,
                    title="夜鹿：2024「前世」巡回演唱会",
                    artists=["夜鹿"],
                    year=2025,
                    tmdb_id="1490334",
                    genres=["演唱会"],
                    lockdata=False,
                ),
            )
            assert y_updated is not None and y_updated.status == ItemStatus.SYNCED
            assert (
                db_drv
                / "link"
                / "concerts"
                / "夜鹿：2024「前世」巡回演唱会 (2025) [tmdbid-1490334]"
                / "夜鹿：2024「前世」巡回演唱会 (2025) [tmdbid-1490334].mkv"
            ).is_file()

            clip_item = by_name["Unknown - Stage Clip.mp4"]
            assert clip_item.id is not None
            preview_img = orch.grab_frame_preview(clip_item.id, timestamp_sec=2.0)
            assert preview_img is not None and preview_img.is_file()

            clip_updated = await orch.approve_item(
                clip_item.id,
                ApprovePayload(
                    category=MediaCategory.MV,
                    title="Stage Clip",
                    artists=["Indie Artist"],
                    year=2025,
                    poster_source="frame_grab",
                    frame_timestamp_sec=2.0,
                    lockdata=True,
                ),
            )
            assert clip_updated is not None and clip_updated.status == ItemStatus.SYNCED
            clip_poster = (
                db_drv
                / "link"
                / "mv"
                / "Indie Artist - Stage Clip (2025)"
                / "Indie Artist - Stage Clip (2025)-poster.jpg"
            )
            assert clip_poster.is_file()

            # 5. Second scan + sync is 100% idempotent (manual overrides preserved, 0 new links/NFOs)
            scan2 = await orch.scan(run_probe=False)
            assert scan2.discovered == 9
            sync2 = await orch.sync(dry_run=False)
            assert sync2.links_created == 0
            assert sync2.nfo_written == 0
            assert sync2.bad_nlink == 0

            # 6. Ignore item cleans tracked target links without touching source
            ignored = await orch.ignore_item(clip_item.id)
            assert ignored is not None and ignored.status == ItemStatus.IGNORED
            assert not clip_poster.exists()
            assert paths["stage_clip"].is_file()

            # Verify hardlinks across both drives
            for drv in tmp_config.drives:
                for rel in ("link/bd", "link/concerts", "link/mv"):
                    assert verify_hardlinks(Path(drv) / rel).bad_nlink == 0

        await orch.aclose()


@pytest.mark.asyncio
async def test_scheduler_single_flight_and_job_logs(tmp_config: AppConfig, test_db: Database) -> None:
    async with ProviderHttpClient(db=test_db) as client:
        orch = PipelineOrchestrator(tmp_config, test_db, http_client=client)
        scheduler = PipelineScheduler(orch, test_db, tmp_config)

        started = asyncio.Event()
        release = asyncio.Event()

        async def slow_runner(job_id: int, log_cb) -> dict[str, int]:
            await log_cb("INFO", "slow step started")
            started.set()
            await release.wait()
            await log_cb("INFO", "slow step finished")
            return {"count": 1}

        t1 = asyncio.create_task(scheduler.run_job("scan", slow_runner, dry_run=True))
        await started.wait()

        with pytest.raises(JobAlreadyRunningError):
            await scheduler.run_job("sync", slow_runner)

        release.set()
        job = await t1
        assert job.status == JobStatus.COMPLETED
        assert job.summary_json == {"count": 1}
        assert job.id is not None
        logs = test_db.list_job_logs(job.id)
        assert [entry.message for entry in logs] == ["slow step started", "slow step finished"]

        await orch.aclose()
