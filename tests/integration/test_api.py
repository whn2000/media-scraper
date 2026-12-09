"""Integration tests for FastAPI web-review-ui endpoints, SSE logs, artwork safety, and settings."""

from __future__ import annotations

import base64
import io
import json
import os
import shutil
import subprocess
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from backend.core.config import AppConfig, JellyfinConfig, NavidromeConfig, ProvidersConfig
from backend.core.db import Database
from backend.core.models import ItemStatus, MediaCategory


def _make_jpeg_bytes(size: tuple[int, int] = (320, 180)) -> bytes:
    buf = io.BytesIO()
    img = Image.new("RGB", size, color=(42, 120, 200))
    img.save(buf, format="JPEG", quality=88)
    return buf.getvalue()


def _make_test_media_file(path: Path, *, duration_sec: int = 2) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg and duration_sec > 0:
        proc = subprocess.run(
            [
                ffmpeg,
                "-y",
                "-f",
                "lavfi",
                "-i",
                f"testsrc=duration={duration_sec}:size=160x90:rate=10",
                "-c:v",
                "mpeg4",
                str(path),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
        )
        if proc.returncode == 0 and path.is_file():
            return
    path.write_bytes(b"\x00\x00\x00\x18ftypmp42fake-video-content")


@pytest.fixture
def api_env(tmp_path: Path):
    """Build an isolated config, initialized DB, fake media tree, and mocked HTTP client."""
    drive_a = tmp_path / "drive_a"
    for rel in ("bd", "media/live", "mv", "link/bd", "link/concerts", "link/mv"):
        (drive_a / rel).mkdir(parents=True, exist_ok=True)

    mv_file = drive_a / "mv" / "[2023] 花譜 - 不可解.mp4"
    _make_test_media_file(mv_file, duration_sec=3)

    concert_file = drive_a / "media/live" / "KAF.Live.2022.1080p.mkv"
    _make_test_media_file(concert_file, duration_sec=2)

    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    yaml_path = tmp_path / "config.yaml"

    cfg = AppConfig(
        drives=[str(drive_a)],
        data_dir=data_dir,
        providers=ProvidersConfig(
            tmdb_read_token="secret_tmdb_token_9876",
            tmdb_api_key="tmdb_key_5555",
            cache_ttl_days=1,
        ),
        jellyfin=JellyfinConfig(
            url="http://jellyfin.local:8097",
            api_key="secret_jf_key_4321",
            refresh_after_sync=True,
        ),
        navidrome=NavidromeConfig(
            url="http://navidrome.local:4533",
            username="admin",
            password="nv_secret_8888",
            refresh_after_sync=True,
        ),
    )

    db = Database(cfg.db_path)
    db.initialize()

    def _mock_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "api.themoviedb.org" in url and "/search/movie" in url:
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "id": 77123,
                            "title": "KAF Live 2022",
                            "original_title": "花譜 3rd ONE-MAN LIVE 不可解参",
                            "release_date": "2022-08-24",
                            "overview": "Live concert at Nippon Budokan.",
                            "poster_path": "/kaf_poster.jpg",
                            "backdrop_path": "/kaf_backdrop.jpg",
                            "vote_average": 8.6,
                        }
                    ]
                },
            )
        if "api.themoviedb.org" in url and "/movie/77123" in url:
            return httpx.Response(
                200,
                json={
                    "id": 77123,
                    "title": "KAF Live 2022",
                    "original_title": "花譜 3rd ONE-MAN LIVE 不可解参",
                    "release_date": "2022-08-24",
                    "overview": "Live concert at Nippon Budokan.",
                    "genres": [{"id": 10402, "name": "Music"}],
                    "credits": {"cast": [{"name": "花譜"}]},
                    "external_ids": {"imdb_id": "tt9999999"},
                    "poster_path": "/kaf_poster.jpg",
                    "backdrop_path": "/kaf_backdrop.jpg",
                },
            )
        if "itunes.apple.com" in url:
            if "Ado" in url or "%E5%94%B1" in url:
                return httpx.Response(
                    200,
                    json={
                        "results": [
                            {
                                "trackId": 9902,
                                "trackName": "唱",
                                "artistName": "Ado",
                                "collectionName": "Show",
                                "releaseDate": "2023-09-06T00:00:00Z",
                                "primaryGenreName": "J-Pop",
                                "artworkUrl100": "https://is1-ssl.mzstatic.com/image/thumb/100x100bb.jpg",
                            }
                        ]
                    },
                )
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "trackId": 9901,
                            "trackName": "不可解",
                            "artistName": "花譜",
                            "collectionName": "観測",
                            "releaseDate": "2023-03-04T00:00:00Z",
                            "primaryGenreName": "J-Pop",
                            "artworkUrl100": "https://is1-ssl.mzstatic.com/image/thumb/100x100bb.jpg",
                        }
                    ]
                },
            )
        if "jellyfin.local:8097/System/Info" in url:
            return httpx.Response(200, json={"Version": "12.4.0", "ServerName": "TestJellyfin"})
        if "jellyfin.local:8097/Library/VirtualFolders" in url:
            return httpx.Response(
                200,
                json=[
                    {"ItemId": "lib-mv", "Name": "MV"},
                    {"ItemId": "lib-conc", "Name": "演唱会"},
                ],
            )
        if "jellyfin.local:8097/Library/Refresh" in url:
            return httpx.Response(204)
        if "navidrome.local:4533/rest/ping" in url:
            return httpx.Response(
                200,
                json={
                    "subsonic-response": {
                        "status": "ok",
                        "version": "1.16.1",
                        "type": "navidrome",
                        "serverVersion": "0.53.3",
                    }
                },
            )
        if "generativelanguage.googleapis.com/v1beta/models" in url:
            goog_key = request.headers.get("x-goog-api-key")
            auth_hdr = request.headers.get("authorization")
            if goog_key == "gemini_secret_9999" and not auth_hdr:
                return httpx.Response(
                    200,
                    json={
                        "models": [
                            {"name": "models/gemini-2.5-flash", "displayName": "Gemini 2.5 Flash"},
                            {"name": "models/gemini-2.0-flash", "displayName": "Gemini 2.0 Flash"},
                            {"name": "models/gemini-4-hydrogen", "displayName": "Gemini 4 Hydrogen"},
                        ]
                    },
                )
            return httpx.Response(401, json={"error": {"message": "Unauthorized"}})
        if "mzstatic.com" in url or "image.tmdb.org" in url:
            return httpx.Response(200, content=_make_jpeg_bytes())
        return httpx.Response(200, json={"results": [], "recordings": []})

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(_mock_handler))

    static_dir = tmp_path / "web_dist"
    (static_dir / "assets").mkdir(parents=True, exist_ok=True)
    (static_dir / "index.html").write_text(
        "<!doctype html><html><body><div>MediaScraperSPA</div></body></html>",
        encoding="utf-8",
    )
    (static_dir / "assets" / "app.js").write_text("console.log('spa');", encoding="utf-8")

    return {
        "tmp_path": tmp_path,
        "drive_a": drive_a,
        "mv_file": mv_file,
        "concert_file": concert_file,
        "config": cfg,
        "yaml_path": yaml_path,
        "db": db,
        "http_client": http_client,
        "static_dir": static_dir,
    }


def _build_client(api_env: dict[str, object]) -> TestClient:
    from backend.api.app import create_app

    app = create_app(
        config=api_env["config"],
        db=api_env["db"],
        yaml_path=api_env["yaml_path"],
        http_client=api_env["http_client"],
        static_dir=api_env["static_dir"],
    )
    return TestClient(app)


def test_health_stats_and_security_headers(api_env: dict[str, object]) -> None:
    with _build_client(api_env) as client:
        res = client.get("/api/health")
        assert res.status_code == 200
        body = res.json()
        assert body["status"] == "ok"
        assert body["version"] == "1.2.0"
        assert "ffmpeg_available" in body
        assert isinstance(body["ffmpeg_available"], bool)
        assert body["jellyfin_ok"] is True
        assert body["navidrome_ok"] is True
        assert body["navidrome_version"] == "0.53.3"
        assert res.headers.get("X-Content-Type-Options") == "nosniff"
        assert res.headers.get("X-Frame-Options") == "SAMEORIGIN"

        stats = client.get("/api/stats")
        assert stats.status_code == 200
        sbody = stats.json()
        assert "by_category" in sbody
        assert "by_status" in sbody
        assert sbody["bad_nlink"]["bad_nlink"] == 0


def test_scan_list_detail_search_approve_ignore_and_batch(api_env: dict[str, object]) -> None:
    drive_a: Path = api_env["drive_a"]  # type: ignore[assignment]
    with _build_client(api_env) as client:
        scan_res = client.post("/api/jobs/scan", json={})
        assert scan_res.status_code == 200
        job = scan_res.json()
        assert job["status"] == "completed"
        assert job["summary_json"]["discovered"] == 2

        list_res = client.get("/api/items")
        assert list_res.status_code == 200
        listed = list_res.json()
        assert listed["total"] == 2
        assert len(listed["items"]) == 2

        mv_item = next(it for it in listed["items"] if it["category"] == MediaCategory.MV.value)
        conc_item = next(it for it in listed["items"] if it["category"] == MediaCategory.CONCERTS.value)

        detail_res = client.get(f"/api/items/{mv_item['id']}")
        assert detail_res.status_code == 200
        detail = detail_res.json()
        assert "<musicvideo>" in detail["nfo_preview"]
        assert "probe_info" in detail

        assert client.get("/api/items/999999").status_code == 404

        search_res = client.post(
            f"/api/items/{conc_item['id']}/search",
            json={"query": "KAF Live 2022", "category": "concerts", "bypass_cache": True},
        )
        assert search_res.status_code == 200
        candidates = search_res.json()["candidates"]
        assert len(candidates) >= 1
        assert candidates[0]["title"] == "KAF Live 2022"

        approve_res = client.post(
            f"/api/items/{mv_item['id']}/approve",
            json={
                "category": "mv",
                "title": "不可解",
                "artists": ["花譜"],
                "year": 2023,
                "album": "観測",
                "lockdata": True,
                "add_artist_aliases": {"KAF": "花譜"},
            },
        )
        assert approve_res.status_code == 200
        approved = approve_res.json()
        assert approved["status"] == ItemStatus.SYNCED.value
        assert approved["target_dir"] is not None
        target_video = next(Path(p) for p in approved["target_files_json"] if p.endswith(".mp4"))
        assert target_video.is_file()
        assert os.stat(target_video).st_nlink >= 2

        aliases_res = client.get("/api/aliases")
        assert aliases_res.status_code == 200
        assert any(a["alias"] == "KAF" and a["canonical_name"] == "花譜" for a in aliases_res.json())

        ignore_res = client.post(f"/api/items/{conc_item['id']}/ignore")
        assert ignore_res.status_code == 200
        assert ignore_res.json()["status"] == ItemStatus.IGNORED.value

        overrides_res = client.get("/api/overrides")
        assert overrides_res.status_code == 200
        assert len(overrides_res.json()) == 2

        # Batch approve test on a synthetic needs_review item with selected candidate
        extra_mv = drive_a / "mv" / "[2024] Ado - 唱.mp4"
        _make_test_media_file(extra_mv, duration_sec=2)
        rescan = client.post("/api/jobs/scan", json={"categories": ["mv"]})
        assert rescan.status_code == 200
        mv_items = client.get("/api/items?category=mv").json()["items"]
        ado_item = next(it for it in mv_items if "Ado" in it["source_path"])
        batch_res = client.post(
            "/api/items/batch-approve",
            json={"item_ids": [ado_item["id"]], "min_confidence": 0.1},
        )
        assert batch_res.status_code == 200
        assert batch_res.json()["approved"] == 1


def test_poster_upload_grab_frame_and_artwork_path_safety(api_env: dict[str, object]) -> None:
    tmp_path: Path = api_env["tmp_path"]  # type: ignore[assignment]
    outside_secret = tmp_path / "outside_secret.jpg"
    outside_secret.write_bytes(_make_jpeg_bytes())

    with _build_client(api_env) as client:
        client.post("/api/jobs/scan", json={})
        items = client.get("/api/items").json()["items"]
        mv_item = next(it for it in items if it["category"] == "mv")
        iid = mv_item["id"]

        bad_upload = client.post(
            f"/api/items/{iid}/upload-poster",
            files={"file": ("bad.txt", b"definitely not an image", "text/plain")},
        )
        assert bad_upload.status_code == 400

        good_jpeg = _make_jpeg_bytes((400, 300))
        ok_upload = client.post(
            f"/api/items/{iid}/upload-poster",
            files={"file": ("cover.jpg", good_jpeg, "image/jpeg")},
        )
        assert ok_upload.status_code == 200
        up_data = ok_upload.json()
        assert up_data["artwork_url"].startswith("/api/artwork/")

        art_res = client.get(up_data["artwork_url"])
        assert art_res.status_code == 200
        assert art_res.headers["content-type"].startswith("image/")

        if shutil.which("ffmpeg"):
            grab_res = client.post(f"/api/items/{iid}/grab-frame", json={"timestamp_sec": 1.0})
            assert grab_res.status_code == 200
            grab_url = grab_res.json()["artwork_url"]
            grab_art = client.get(grab_url)
            assert grab_art.status_code == 200
            assert grab_art.headers["content-type"].startswith("image/")

        # Path traversal attempt targeting outside file must be rejected with 403
        traversal_key = base64.urlsafe_b64encode(str(outside_secret).encode("utf-8")).decode("ascii")
        assert client.get(f"/api/artwork/{traversal_key}").status_code == 403

        dotdot_key = base64.urlsafe_b64encode(b"../../etc/passwd").decode("ascii")
        assert client.get(f"/api/artwork/{dotdot_key}").status_code == 403


def test_jobs_sse_sync_dry_run_import_nas_and_rules(api_env: dict[str, object]) -> None:
    tmp_path: Path = api_env["tmp_path"]  # type: ignore[assignment]
    cache_file = tmp_path / "mv_metadata_cache.json"
    cache_payload = {"花譜 - 不可解": {"artist": "花譜", "title": "不可解"}}
    cache_file.write_text(json.dumps(cache_payload), encoding="utf-8")

    with _build_client(api_env) as client:
        scan_job = client.post("/api/jobs/scan", json={}).json()
        with client.stream("GET", f"/api/jobs/{scan_job['id']}/events") as sse_res:
            assert sse_res.status_code == 200
            assert "text/event-stream" in sse_res.headers["content-type"]
            raw_sse = "".join(sse_res.iter_text())
        assert "event: log" in raw_sse
        assert "event: done" in raw_sse

        dry_sync = client.post("/api/jobs/sync", json={"dry_run": True})
        assert dry_sync.status_code == 200
        assert dry_sync.json()["status"] == "completed"
        assert dry_sync.json()["dry_run"] is True

        nas_job = client.post(
            "/api/jobs/import-nas",
            json={"cache_json_path": str(cache_file), "dry_run": True},
        )
        assert nas_job.status_code == 200
        assert nas_job.json()["summary_json"]["cache_entries"] == 1

        webhook_res = client.post("/api/webhooks/scan", json={"category": "mv"})
        assert webhook_res.status_code == 200
        assert webhook_res.json()["status"] == "completed"

        created_alias = client.post(
            "/api/aliases",
            json={"alias": "V.W.P", "canonical_name": "V.W.P", "note": "group"},
        )
        assert created_alias.status_code == 200
        aid = created_alias.json()["id"]
        assert client.delete(f"/api/aliases/{aid}").status_code == 200

        jobs_list = client.get("/api/jobs")
        assert jobs_list.status_code == 200
        assert len(jobs_list.json()) >= 4


def test_settings_masking_preservation_test_and_spa_fallback(api_env: dict[str, object]) -> None:
    with _build_client(api_env) as client:
        get_res = client.get("/api/settings")
        assert get_res.status_code == 200
        settings = get_res.json()
        assert settings["providers"]["tmdb_read_token"] == "***9876"
        assert settings["jellyfin"]["api_key"] == "***4321"
        assert settings["navidrome"]["password"] == "***8888"
        assert "secret_tmdb_token_9876" not in get_res.text
        assert "secret_jf_key_4321" not in get_res.text
        assert "nv_secret_8888" not in get_res.text

        # Send masked secret back unchanged; underlying secret must be preserved
        updated_payload = dict(settings)
        updated_payload["scan_interval_minutes"] = 30
        updated_payload["music"]["min_free_gb"] = 900.0
        put_res = client.put("/api/settings", json=updated_payload)
        assert put_res.status_code == 200
        assert put_res.json()["scan_interval_minutes"] == 30
        assert put_res.json()["music"]["min_free_gb"] == 900.0
        assert put_res.json()["providers"]["tmdb_read_token"] == "***9876"
        assert put_res.json()["navidrome"]["password"] == "***8888"
        assert api_env["config"].providers.tmdb_read_token == "secret_tmdb_token_9876"  # type: ignore[union-attr]
        assert api_env["config"].navidrome.password == "nv_secret_8888"  # type: ignore[union-attr]

        test_jf = client.post("/api/settings/test", json={"target": "jellyfin"})
        assert test_jf.status_code == 200
        assert test_jf.json()["ok"] is True

        test_nv = client.post("/api/settings/test", json={"target": "navidrome"})
        assert test_nv.status_code == 200
        assert test_nv.json()["ok"] is True
        assert "0.53.3" in test_nv.json()["detail"]

        # SPA static serving vs /api/* 404 JSON isolation
        root_html = client.get("/")
        assert root_html.status_code == 200
        assert "MediaScraperSPA" in root_html.text

        vue_route = client.get("/review")
        assert vue_route.status_code == 200
        assert "MediaScraperSPA" in vue_route.text

        missing_api = client.get("/api/does-not-exist")
        assert missing_api.status_code == 404
        assert missing_api.json()["detail"] == "Not Found"


def test_llm_gemini_native_auth_and_model_validation(api_env: dict[str, object]) -> None:
    with _build_client(api_env) as client:
        current = client.get("/api/settings").json()
        current["llm"] = {
            "enabled": True,
            "provider": "openai_compatible",
            "base_url": "https://generativelanguage.googleapis.com/v1beta",
            "api_key": "gemini_secret_9999",
            "model": "gemini 4 hydrogen",
        }
        put_res = client.put("/api/settings", json=current)
        assert put_res.status_code == 200
        assert put_res.json()["llm"]["api_key"] == "***9999"

        bad_model_test = client.post("/api/settings/test", json={"target": "llm"})
        assert bad_model_test.status_code == 200
        bad_body = bad_model_test.json()
        assert bad_body["ok"] is False
        assert "gemini-4-hydrogen" in bad_body["detail"]
        assert "gemini_secret_9999" not in bad_model_test.text

        updated = client.get("/api/settings").json()
        updated["llm"]["model"] = "gemini-4-hydrogen"
        assert client.put("/api/settings", json=updated).status_code == 200

        ok_test = client.post("/api/settings/test", json={"target": "llm"})
        assert ok_test.status_code == 200
        assert ok_test.json()["ok"] is True


def test_scan_endpoint_auto_sync_immediately_links_approved_items(api_env: dict[str, object]) -> None:
    with _build_client(api_env) as client:
        scan_res = client.post("/api/jobs/scan", json={"categories": ["mv"], "auto_sync": True})
        assert scan_res.status_code == 200
        job = scan_res.json()
        assert job["status"] == "completed"
        assert job["summary_json"]["synced_items"] >= 1

        mv_items = client.get("/api/items?category=mv").json()["items"]
        synced_mv = [it for it in mv_items if it["status"] == ItemStatus.SYNCED.value]
        assert len(synced_mv) >= 1
        target_video = next(Path(p) for p in synced_mv[0]["target_files_json"] if p.endswith(".mp4"))
        assert target_video.is_file()
        assert os.stat(target_video).st_nlink >= 2
