"""Unit tests for SQLite WAL database, migrations, aliases, and repositories."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from backend.core.db import Database
from backend.core.models import (
    DiscRole,
    ItemStatus,
    JobStatus,
    LinkKind,
    LinkManifestRecord,
    ManualOverrideRecord,
    MediaCategory,
    MediaItemRecord,
    OverrideAction,
)


def test_db_initializes_wal_and_seeded_aliases_idempotently(tmp_path: Path) -> None:
    db_path = tmp_path / "nested" / "app.db"
    db = Database(db_path)
    db.initialize()
    db.initialize()  # Idempotent second call

    with db.connection() as conn:
        journal = conn.execute("PRAGMA journal_mode;").fetchone()[0]
        fk = conn.execute("PRAGMA foreign_keys;").fetchone()[0]
        migrations = conn.execute("SELECT version FROM schema_migrations").fetchall()

    assert str(journal).lower() == "wal"
    assert fk == 1
    assert [row[0] for row in migrations] == [1, 2]

    aliases = db.get_alias_map()
    assert aliases["KAF"] == "花譜"
    assert aliases["花谱"] == "花譜"
    assert aliases["Isekaijoucho"] == "ヰ世界情緒"
    assert aliases["Yorushika"] == "夜鹿"
    assert aliases["BTS(防弹少年团)"] == "BTS"
    assert aliases["Taylor.Swiftft"] == "Taylor Swift"
    assert aliases["Celine Dion"] == "Céline Dion"


def test_media_items_and_stats_crud(tmp_path: Path) -> None:
    db = Database(tmp_path / "app.db")
    db.initialize()

    item1 = db.upsert_media_item(
        MediaItemRecord(
            source_key="mv:drive1:/mnt/d1/mv/a.mkv",
            drive_root="/mnt/d1",
            source_path="/mnt/d1/mv/a.mkv",
            category=MediaCategory.MV,
            disc_role=DiscRole.SINGLE,
            status=ItemStatus.NEEDS_REVIEW,
            file_size=123456,
            duration_sec=240.5,
            parsed_json={"artists": ["Taylor Swift"], "title": "Red"},
            confidence=0.65,
            review_reason="low_confidence",
        )
    )
    item2 = db.upsert_media_item(
        MediaItemRecord(
            source_key="bd:drive1:/mnt/d1/bd/film.mkv",
            drive_root="/mnt/d1",
            source_path="/mnt/d1/bd/film.mkv",
            category=MediaCategory.BD,
            disc_role=DiscRole.SINGLE,
            status=ItemStatus.SYNCED,
            target_dir="/mnt/d1/link/bd/Film (2020) [tmdbid-10]",
            target_files_json=["/mnt/d1/link/bd/Film (2020) [tmdbid-10]/film.mkv"],
            confidence=0.98,
        )
    )
    assert item1.id is not None
    assert item2.id is not None

    fetched = db.get_media_item_by_source_key("mv:drive1:/mnt/d1/mv/a.mkv")
    assert fetched is not None
    assert fetched.parsed_json == {"artists": ["Taylor Swift"], "title": "Red"}

    # Update via upsert
    item1.status = ItemStatus.SYNCED
    item1.review_reason = None
    updated = db.upsert_media_item(item1)
    assert updated.id == item1.id
    assert updated.status == ItemStatus.SYNCED

    rows, total = db.list_media_items(category=MediaCategory.MV, query="Red")
    assert total == 1
    assert rows[0].id == item1.id

    stats = db.get_stats()
    assert stats["total"] == 2
    assert stats["by_category"]["mv"] == 1
    assert stats["by_category"]["bd"] == 1
    assert stats["by_status"]["synced"] == 2


def test_overrides_aliases_cache_jobs_manifest_and_settings_crud(tmp_path: Path) -> None:
    db = Database(tmp_path / "app.db")
    db.initialize()

    # Manual overrides
    ov = db.upsert_override(
        ManualOverrideRecord(
            source_key="mv:drive1:/mnt/d1/mv/concert.mkv",
            category=MediaCategory.CONCERTS,
            action=OverrideAction.OVERRIDE,
            title="Live Concert",
            year=2024,
            artists_json=["花譜"],
            genres_json=["演唱会"],
            tags_json=["KAMITSUBAKI"],
            tmdb_id="1644563",
            lockdata=True,
        )
    )
    assert ov.id is not None
    got_ov = db.get_override("mv:drive1:/mnt/d1/mv/concert.mkv")
    assert got_ov is not None
    assert got_ov.category == MediaCategory.CONCERTS
    assert got_ov.artists_json == ["花譜"]
    assert len(db.list_overrides()) == 1
    assert db.delete_override("mv:drive1:/mnt/d1/mv/concert.mkv") is True
    assert db.get_override("mv:drive1:/mnt/d1/mv/concert.mkv") is None

    # Aliases
    rec = db.upsert_alias("Kaf Test", "花譜", note="custom")
    assert rec.id is not None
    assert db.get_alias_map()["Kaf Test"] == "花譜"
    assert db.delete_alias(rec.id) is True

    # Provider cache & expiry
    db.set_cache("itunes:mv:test", "itunes", "test query", {"trackName": "Test"}, ttl_days=30)
    cached = db.get_cache("itunes:mv:test")
    assert cached is not None
    assert cached.response_json == {"trackName": "Test"}

    past = (datetime.now(UTC) - timedelta(days=1)).isoformat()
    with db.connection() as conn:
        conn.execute("UPDATE provider_cache SET expires_at = ? WHERE cache_key = ?", (past, "itunes:mv:test"))
    assert db.get_cache("itunes:mv:test") is None
    assert db.get_cache("itunes:mv:test", ignore_expiry=True) is not None

    # Jobs & Logs
    job = db.create_job("scan", dry_run=True)
    assert job.id is not None
    l1 = db.append_job_log(job.id, "INFO", "Started")
    l2 = db.append_job_log(job.id, "INFO", "Finished")
    assert l1.id is not None and l2.id is not None
    assert [x.message for x in db.list_job_logs(job.id, after_id=l1.id)] == ["Finished"]
    finished = db.finish_job(job.id, JobStatus.COMPLETED, {"scanned": 3})
    assert finished is not None
    assert finished.status == JobStatus.COMPLETED
    assert finished.summary_json == {"scanned": 3}

    # Link manifest
    item = db.upsert_media_item(
        MediaItemRecord(
            source_key="bd:k1",
            drive_root="/mnt/d1",
            source_path="/mnt/d1/bd/a.mkv",
            category=MediaCategory.BD,
        )
    )
    assert item.id is not None
    t1 = tmp_path / "link" / "bd" / "a.mkv"
    db.record_link(
        LinkManifestRecord(
            item_id=item.id,
            drive_root="/mnt/d1",
            source_path="/mnt/d1/bd/a.mkv",
            target_path=str(t1),
            kind=LinkKind.MEDIA,
            st_dev=1,
            st_ino=2,
        )
    )
    assert db.list_all_manifest_paths() == [t1]
    assert db.delete_manifest_paths([t1]) == 1
    assert db.list_manifest_for_item(item.id) == []

    # App settings
    db.set_setting("proxy_url", "http://127.0.0.1:20171", is_secret=False)
    db.set_setting("jellyfin.api_key", "jf-secret", is_secret=True)
    settings = db.get_all_settings()
    assert settings["proxy_url"] == "http://127.0.0.1:20171"
    assert settings["jellyfin.api_key"] == "jf-secret"


def test_fail_interrupted_jobs_marks_running_jobs_failed(tmp_path: Path) -> None:
    db = Database(tmp_path / "app.db")
    db.initialize()

    j_running = db.create_job("webhook_scan")
    j_done = db.create_job("scan")
    assert j_running.id is not None and j_done.id is not None
    db.finish_job(j_done.id, JobStatus.COMPLETED, {"ok": True})

    updated = db.fail_interrupted_jobs()
    assert updated == 1

    got_running = db.get_job(j_running.id)
    got_done = db.get_job(j_done.id)
    assert got_running is not None and got_running.status == JobStatus.FAILED
    assert got_running.finished_at is not None
    logs = db.list_job_logs(j_running.id)
    assert any(entry.level == "WARNING" for entry in logs)
    assert got_done is not None and got_done.status == JobStatus.COMPLETED
