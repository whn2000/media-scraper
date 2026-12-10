"""SQLite WAL persistence layer, schema migrations, and repositories."""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from backend.core.models import (
    ArtistAliasRecord,
    DiscRole,
    ItemStatus,
    JobLogRecord,
    JobRecord,
    JobStatus,
    LinkKind,
    LinkManifestRecord,
    ManualOverrideRecord,
    MediaCategory,
    MediaItemRecord,
    MusicArtistRecord,
    OverrideAction,
    ProviderCacheRecord,
)

SEEDED_ARTIST_ALIASES: list[tuple[str, str, str]] = [
    ("KAF", "花譜", "Kamitsubaki canonical"),
    ("花谱", "花譜", "Simplified Chinese to Japanese Kanji"),
    ("Isekaijoucho", "ヰ世界情緒", "Kamitsubaki canonical"),
    ("异世界情绪", "ヰ世界情緒", "Simplified Chinese to canonical"),
    ("Harusaruhi", "春猿火", "Kamitsubaki canonical"),
    ("RIME", "理芽", "Kamitsubaki canonical"),
    ("KOKO", "幸祜", "Kamitsubaki canonical"),
    ("VWP", "V.W.P", "Kamitsubaki group"),
    ("Yorushika", "夜鹿", "Artist alias"),
    ("Nakajima Miyuki", "中岛美雪", "Artist alias"),
    ("中島みゆき", "中岛美雪", "Artist alias"),
    ("BTS(防弹少年团)", "BTS", "Normalize group name"),
    ("Girls Generation", "少女时代", "Artist alias"),
    ("Girls' Generation", "少女时代", "Artist alias"),
    ("少女時代", "少女时代", "Artist alias"),
    ("Jane Zhang", "张靓颖", "Artist alias"),
    ("Taylor.Swiftft", "Taylor Swift", "Fix PT filename typo"),
    ("Taylor Swiftft", "Taylor Swift", "Fix PT filename typo"),
    ("Celine Dion", "Céline Dion", "Diacritic canonical"),
    ("李艺真(Ailee)", "Ailee", "Artist alias"),
    ("R.Kelly", "R. Kelly", "Spacing canonical"),
    ("keith Urban", "Keith Urban", "Capitalization canonical"),
]


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


def _to_json(val: Any) -> str | None:
    if val is None:
        return None
    return json.dumps(val, ensure_ascii=False)


def _from_json(raw: str | None) -> Any:
    if raw is None or raw == "":
        return None
    return json.loads(raw)


def _row_to_media_item(row: sqlite3.Row) -> MediaItemRecord:
    return MediaItemRecord(
        id=row["id"],
        source_key=row["source_key"],
        drive_root=row["drive_root"],
        source_path=row["source_path"],
        category=MediaCategory(row["category"]),
        disc_role=DiscRole(row["disc_role"]),
        status=ItemStatus(row["status"]),
        source_inode=row["source_inode"],
        file_size=row["file_size"],
        duration_sec=row["duration_sec"],
        parsed_json=_from_json(row["parsed_json"]),
        matched_provider=row["matched_provider"],
        matched_external_id=row["matched_external_id"],
        matched_json=_from_json(row["matched_json"]),
        confidence=row["confidence"],
        review_reason=row["review_reason"],
        target_dir=row["target_dir"],
        target_files_json=_from_json(row["target_files_json"]),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _row_to_override(row: sqlite3.Row) -> ManualOverrideRecord:
    return ManualOverrideRecord(
        id=row["id"],
        source_key=row["source_key"],
        category=MediaCategory(row["category"]),
        action=OverrideAction(row["action"]),
        title=row["title"],
        original_title=row["original_title"],
        year=row["year"],
        premiered=row["premiered"],
        artists_json=_from_json(row["artists_json"]),
        genres_json=_from_json(row["genres_json"]),
        tags_json=_from_json(row["tags_json"]),
        album=row["album"],
        tmdb_id=row["tmdb_id"],
        external_id=row["external_id"],
        external_provider=row["external_provider"],
        lockdata=bool(row["lockdata"]),
        version_tag=row["version_tag"],
        disc_number=row["disc_number"],
        poster_source=row["poster_source"],
        poster_path=row["poster_path"],
        fanart_path=row["fanart_path"],
        frame_timestamp_sec=row["frame_timestamp_sec"],
        updated_at=row["updated_at"],
    )


def _norm_artist_lookup(name: str) -> str:
    from backend.providers.music_taxonomy import normalize_artist_key

    return normalize_artist_key(name or "")


def _row_to_music_artist(row: sqlite3.Row) -> MusicArtistRecord:
    return MusicArtistRecord(
        id=row["id"],
        canonical_key=row["canonical_key"],
        mb_artist_id=row["mb_artist_id"],
        canonical_name=row["canonical_name"],
        sort_name=row["sort_name"],
        zh_name=row["zh_name"] or "",
        is_chinese=bool(row["is_chinese"]),
        aliases_json=list(_from_json(row["aliases_json"]) or []),
        image_url=row["image_url"],
        image_source=row["image_source"],
        image_cache_path=row["image_cache_path"],
        updated_at=row["updated_at"],
    )


def _row_to_job(row: sqlite3.Row) -> JobRecord:
    return JobRecord(
        id=row["id"],
        job_type=row["job_type"],
        status=JobStatus(row["status"]),
        dry_run=bool(row["dry_run"]),
        summary_json=_from_json(row["summary_json"]),
        started_at=row["started_at"],
        finished_at=row["finished_at"],
    )


class Database:
    """Thread-safe/handle-safe SQLite WAL repository wrapper."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        """Open a WAL-configured SQLite connection and close its handle on exit."""
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.db_path, timeout=30.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA foreign_keys=ON;")
            conn.execute("PRAGMA busy_timeout=5000;")
            conn.execute("PRAGMA synchronous=NORMAL;")
            conn.execute("BEGIN;")
            yield conn
            conn.commit()
        except Exception:
            if conn.in_transaction:
                conn.rollback()
            raise
        finally:
            conn.close()

    def initialize(self) -> None:
        """Apply pending SQL migrations and seed canonical artist aliases."""
        migrations_dir = Path(__file__).resolve().parent / "migrations"
        migration_files = sorted(
            migrations_dir.glob("*.sql"),
            key=lambda p: int(p.stem.split("_", 1)[0]),
        )
        with self.connection() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    version INTEGER PRIMARY KEY,
                    applied_at TEXT NOT NULL
                );
                """
            )
            applied = {row[0] for row in conn.execute("SELECT version FROM schema_migrations").fetchall()}
            for mig in migration_files:
                version = int(mig.stem.split("_", 1)[0])
                if version in applied:
                    continue
                sql_text = mig.read_text(encoding="utf-8")
                # executescript issues implicit COMMIT; execute statements individually to keep txn atomic
                for stmt in [s.strip() for s in sql_text.split(";") if s.strip()]:
                    conn.execute(stmt)
                conn.execute(
                    "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                    (version, _utc_now()),
                )

            conn.executemany(
                "INSERT OR IGNORE INTO artist_aliases (alias, canonical_name, note) VALUES (?, ?, ?)",
                SEEDED_ARTIST_ALIASES,
            )

    # --- media_items ---

    def upsert_media_item(self, item: MediaItemRecord) -> MediaItemRecord:
        now = _utc_now()
        with self.connection() as conn:
            existing = conn.execute(
                "SELECT id, created_at FROM media_items WHERE source_key = ?",
                (item.source_key,),
            ).fetchone()
            if existing is None:
                cur = conn.execute(
                    """
                    INSERT INTO media_items (
                        source_key, drive_root, source_path, category, disc_role, status,
                        source_inode, file_size, duration_sec, parsed_json, matched_provider,
                        matched_external_id, matched_json, confidence, review_reason,
                        target_dir, target_files_json, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        item.source_key,
                        item.drive_root,
                        item.source_path,
                        item.category.value,
                        item.disc_role.value,
                        item.status.value,
                        item.source_inode,
                        item.file_size,
                        item.duration_sec,
                        _to_json(item.parsed_json),
                        item.matched_provider,
                        item.matched_external_id,
                        _to_json(item.matched_json),
                        item.confidence,
                        item.review_reason,
                        item.target_dir,
                        _to_json(item.target_files_json),
                        now,
                        now,
                    ),
                )
                item_id = int(cur.lastrowid)
            else:
                item_id = int(existing["id"])
                conn.execute(
                    """
                    UPDATE media_items SET
                        drive_root = ?, source_path = ?, category = ?, disc_role = ?, status = ?,
                        source_inode = ?, file_size = ?, duration_sec = ?, parsed_json = ?,
                        matched_provider = ?, matched_external_id = ?, matched_json = ?,
                        confidence = ?, review_reason = ?, target_dir = ?, target_files_json = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        item.drive_root,
                        item.source_path,
                        item.category.value,
                        item.disc_role.value,
                        item.status.value,
                        item.source_inode,
                        item.file_size,
                        item.duration_sec,
                        _to_json(item.parsed_json),
                        item.matched_provider,
                        item.matched_external_id,
                        _to_json(item.matched_json),
                        item.confidence,
                        item.review_reason,
                        item.target_dir,
                        _to_json(item.target_files_json),
                        now,
                        item_id,
                    ),
                )
            row = conn.execute("SELECT * FROM media_items WHERE id = ?", (item_id,)).fetchone()
            assert row is not None
            return _row_to_media_item(row)

    def get_media_item(self, item_id: int) -> MediaItemRecord | None:
        with self.connection() as conn:
            row = conn.execute("SELECT * FROM media_items WHERE id = ?", (item_id,)).fetchone()
            return _row_to_media_item(row) if row is not None else None

    def get_media_item_by_source_key(self, source_key: str) -> MediaItemRecord | None:
        with self.connection() as conn:
            row = conn.execute("SELECT * FROM media_items WHERE source_key = ?", (source_key,)).fetchone()
            return _row_to_media_item(row) if row is not None else None

    def list_media_items(
        self,
        *,
        category: MediaCategory | str | None = None,
        status: ItemStatus | str | None = None,
        review_reason: str | None = None,
        query: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[MediaItemRecord], int]:
        clauses: list[str] = []
        params: list[Any] = []
        if category:
            cat_val = category.value if isinstance(category, MediaCategory) else str(category)
            clauses.append("category = ?")
            params.append(cat_val)
        if status:
            st_val = status.value if isinstance(status, ItemStatus) else str(status)
            clauses.append("status = ?")
            params.append(st_val)
        if review_reason:
            clauses.append("review_reason = ?")
            params.append(review_reason)
        if query:
            like = f"%{query}%"
            clauses.append(
                "(source_path LIKE ? OR parsed_json LIKE ? OR matched_json LIKE ? OR target_dir LIKE ?)"
            )
            params.extend([like, like, like, like])

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        offset = max(page - 1, 0) * page_size
        with self.connection() as conn:
            total = int(conn.execute(f"SELECT COUNT(*) FROM media_items {where_sql}", params).fetchone()[0])
            rows = conn.execute(
                f"SELECT * FROM media_items {where_sql} ORDER BY updated_at DESC, id DESC LIMIT ? OFFSET ?",
                [*params, page_size, offset],
            ).fetchall()
            return ([_row_to_media_item(r) for r in rows], total)

    def get_stats(self) -> dict[str, Any]:
        with self.connection() as conn:
            total = int(conn.execute("SELECT COUNT(*) FROM media_items").fetchone()[0])
            cat_rows = conn.execute(
                "SELECT category, COUNT(*) AS cnt FROM media_items GROUP BY category"
            ).fetchall()
            st_rows = conn.execute(
                "SELECT status, COUNT(*) AS cnt FROM media_items GROUP BY status"
            ).fetchall()
            reason_rows = conn.execute(
                "SELECT review_reason, COUNT(*) AS cnt FROM media_items "
                "WHERE review_reason IS NOT NULL GROUP BY review_reason"
            ).fetchall()
        return {
            "total": total,
            "by_category": {r["category"]: int(r["cnt"]) for r in cat_rows},
            "by_status": {r["status"]: int(r["cnt"]) for r in st_rows},
            "by_review_reason": {r["review_reason"]: int(r["cnt"]) for r in reason_rows},
        }

    # --- manual_overrides ---

    def upsert_override(self, override: ManualOverrideRecord) -> ManualOverrideRecord:
        now = _utc_now()
        with self.connection() as conn:
            conn.execute(
                """
                INSERT INTO manual_overrides (
                    source_key, category, action, title, original_title, year, premiered,
                    artists_json, genres_json, tags_json, album, tmdb_id, external_id,
                    external_provider, lockdata, version_tag, disc_number, poster_source,
                    poster_path, fanart_path, frame_timestamp_sec, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(source_key) DO UPDATE SET
                    category = excluded.category,
                    action = excluded.action,
                    title = excluded.title,
                    original_title = excluded.original_title,
                    year = excluded.year,
                    premiered = excluded.premiered,
                    artists_json = excluded.artists_json,
                    genres_json = excluded.genres_json,
                    tags_json = excluded.tags_json,
                    album = excluded.album,
                    tmdb_id = excluded.tmdb_id,
                    external_id = excluded.external_id,
                    external_provider = excluded.external_provider,
                    lockdata = excluded.lockdata,
                    version_tag = excluded.version_tag,
                    disc_number = excluded.disc_number,
                    poster_source = excluded.poster_source,
                    poster_path = excluded.poster_path,
                    fanart_path = excluded.fanart_path,
                    frame_timestamp_sec = excluded.frame_timestamp_sec,
                    updated_at = excluded.updated_at
                """,
                (
                    override.source_key,
                    override.category.value,
                    override.action.value,
                    override.title,
                    override.original_title,
                    override.year,
                    override.premiered,
                    _to_json(override.artists_json),
                    _to_json(override.genres_json),
                    _to_json(override.tags_json),
                    override.album,
                    override.tmdb_id,
                    override.external_id,
                    override.external_provider,
                    1 if override.lockdata else 0,
                    override.version_tag,
                    override.disc_number,
                    override.poster_source,
                    override.poster_path,
                    override.fanart_path,
                    override.frame_timestamp_sec,
                    now,
                ),
            )
            row = conn.execute(
                "SELECT * FROM manual_overrides WHERE source_key = ?", (override.source_key,)
            ).fetchone()
            assert row is not None
            return _row_to_override(row)

    def get_override(self, source_key: str) -> ManualOverrideRecord | None:
        with self.connection() as conn:
            row = conn.execute(
                "SELECT * FROM manual_overrides WHERE source_key = ?", (source_key,)
            ).fetchone()
            return _row_to_override(row) if row is not None else None

    def list_overrides(self) -> list[ManualOverrideRecord]:
        with self.connection() as conn:
            rows = conn.execute("SELECT * FROM manual_overrides ORDER BY updated_at DESC").fetchall()
            return [_row_to_override(r) for r in rows]

    def delete_override(self, source_key: str) -> bool:
        with self.connection() as conn:
            cur = conn.execute("DELETE FROM manual_overrides WHERE source_key = ?", (source_key,))
            return cur.rowcount > 0

    # --- artist_aliases ---

    def upsert_alias(self, alias: str, canonical_name: str, note: str | None = None) -> ArtistAliasRecord:
        with self.connection() as conn:
            conn.execute(
                """
                INSERT INTO artist_aliases (alias, canonical_name, note)
                VALUES (?, ?, ?)
                ON CONFLICT(alias) DO UPDATE SET
                    canonical_name = excluded.canonical_name,
                    note = excluded.note
                """,
                (alias, canonical_name, note),
            )
            row = conn.execute("SELECT * FROM artist_aliases WHERE alias = ?", (alias,)).fetchone()
            assert row is not None
            return ArtistAliasRecord(
                id=row["id"],
                alias=row["alias"],
                canonical_name=row["canonical_name"],
                note=row["note"],
            )

    def list_aliases(self) -> list[ArtistAliasRecord]:
        with self.connection() as conn:
            rows = conn.execute("SELECT * FROM artist_aliases ORDER BY alias ASC").fetchall()
            return [
                ArtistAliasRecord(
                    id=r["id"],
                    alias=r["alias"],
                    canonical_name=r["canonical_name"],
                    note=r["note"],
                )
                for r in rows
            ]

    def get_alias_map(self) -> dict[str, str]:
        with self.connection() as conn:
            rows = conn.execute("SELECT alias, canonical_name FROM artist_aliases").fetchall()
            return {r["alias"]: r["canonical_name"] for r in rows}

    def delete_alias(self, alias_id: int) -> bool:
        with self.connection() as conn:
            cur = conn.execute("DELETE FROM artist_aliases WHERE id = ?", (alias_id,))
            return cur.rowcount > 0

    # --- provider_cache ---

    def set_cache(
        self,
        cache_key: str,
        provider: str,
        query_text: str,
        response_json: Any,
        ttl_days: int | None = 30,
    ) -> None:
        now_dt = datetime.now(UTC)
        expires_at = (now_dt + timedelta(days=ttl_days)).isoformat() if ttl_days is not None else None
        with self.connection() as conn:
            conn.execute(
                """
                INSERT INTO provider_cache (
                    cache_key, provider, query_text, response_json, expires_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    provider = excluded.provider,
                    query_text = excluded.query_text,
                    response_json = excluded.response_json,
                    expires_at = excluded.expires_at,
                    updated_at = excluded.updated_at
                """,
                (
                    cache_key,
                    provider,
                    query_text,
                    json.dumps(response_json, ensure_ascii=False),
                    expires_at,
                    now_dt.isoformat(),
                ),
            )

    def get_cache(self, cache_key: str, *, ignore_expiry: bool = False) -> ProviderCacheRecord | None:
        with self.connection() as conn:
            row = conn.execute("SELECT * FROM provider_cache WHERE cache_key = ?", (cache_key,)).fetchone()
        if row is None:
            return None
        expires_at = row["expires_at"]
        if not ignore_expiry and expires_at:
            if datetime.fromisoformat(expires_at) <= datetime.now(UTC):
                return None
        return ProviderCacheRecord(
            cache_key=row["cache_key"],
            provider=row["provider"],
            query_text=row["query_text"],
            response_json=json.loads(row["response_json"]),
            expires_at=expires_at,
            updated_at=row["updated_at"],
        )

    # --- jobs & job_logs ---

    def create_job(self, job_type: str, *, dry_run: bool = False) -> JobRecord:
        now = _utc_now()
        with self.connection() as conn:
            cur = conn.execute(
                """
                INSERT INTO jobs (job_type, status, dry_run, started_at)
                VALUES (?, ?, ?, ?)
                """,
                (job_type, JobStatus.RUNNING.value, 1 if dry_run else 0, now),
            )
            row = conn.execute("SELECT * FROM jobs WHERE id = ?", (int(cur.lastrowid),)).fetchone()
            assert row is not None
            return _row_to_job(row)

    def get_job(self, job_id: int) -> JobRecord | None:
        with self.connection() as conn:
            row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            return _row_to_job(row) if row is not None else None

    def list_jobs(self, limit: int = 20) -> list[JobRecord]:
        with self.connection() as conn:
            rows = conn.execute("SELECT * FROM jobs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
            return [_row_to_job(r) for r in rows]

    def finish_job(
        self, job_id: int, status: JobStatus, summary: dict[str, Any] | None = None
    ) -> JobRecord | None:
        now = _utc_now()
        with self.connection() as conn:
            conn.execute(
                "UPDATE jobs SET status = ?, summary_json = ?, finished_at = ? WHERE id = ?",
                (status.value, _to_json(summary), now, job_id),
            )
            row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            return _row_to_job(row) if row is not None else None

    def fail_interrupted_jobs(self, reason: str = "Interrupted by service restart") -> int:
        """Mark stale RUNNING jobs as FAILED on startup so UI/DB history stays consistent."""
        now = _utc_now()
        fallback_summary = _to_json({"error": reason})
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT id FROM jobs WHERE status = ?",
                (JobStatus.RUNNING.value,),
            ).fetchall()
            if not rows:
                return 0
            for row in rows:
                jid = int(row["id"])
                conn.execute(
                    """
                    UPDATE jobs
                    SET status = ?,
                        summary_json = COALESCE(summary_json, ?),
                        finished_at = ?
                    WHERE id = ?
                    """,
                    (JobStatus.FAILED.value, fallback_summary, now, jid),
                )
                conn.execute(
                    "INSERT INTO job_logs (job_id, level, message, created_at) VALUES (?, ?, ?, ?)",
                    (jid, "WARNING", reason, now),
                )
            return len(rows)

    def append_job_log(self, job_id: int, level: str, message: str) -> JobLogRecord:
        now = _utc_now()
        with self.connection() as conn:
            cur = conn.execute(
                "INSERT INTO job_logs (job_id, level, message, created_at) VALUES (?, ?, ?, ?)",
                (job_id, level, message, now),
            )
            row = conn.execute("SELECT * FROM job_logs WHERE id = ?", (int(cur.lastrowid),)).fetchone()
            assert row is not None
            return JobLogRecord(
                id=row["id"],
                job_id=row["job_id"],
                level=row["level"],
                message=row["message"],
                created_at=row["created_at"],
            )

    def list_job_logs(self, job_id: int, *, after_id: int = 0) -> list[JobLogRecord]:
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM job_logs WHERE job_id = ? AND id > ? ORDER BY id ASC",
                (job_id, after_id),
            ).fetchall()
            return [
                JobLogRecord(
                    id=r["id"],
                    job_id=r["job_id"],
                    level=r["level"],
                    message=r["message"],
                    created_at=r["created_at"],
                )
                for r in rows
            ]

    # --- link_manifest ---

    def record_link(self, record: LinkManifestRecord) -> LinkManifestRecord:
        now = _utc_now()
        with self.connection() as conn:
            conn.execute(
                """
                INSERT INTO link_manifest (
                    item_id, drive_root, source_path, target_path, kind, st_dev, st_ino, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(target_path) DO UPDATE SET
                    item_id = excluded.item_id,
                    drive_root = excluded.drive_root,
                    source_path = excluded.source_path,
                    kind = excluded.kind,
                    st_dev = excluded.st_dev,
                    st_ino = excluded.st_ino,
                    updated_at = excluded.updated_at
                """,
                (
                    record.item_id,
                    record.drive_root,
                    record.source_path,
                    record.target_path,
                    record.kind.value,
                    record.st_dev,
                    record.st_ino,
                    now,
                ),
            )
            row = conn.execute(
                "SELECT * FROM link_manifest WHERE target_path = ?", (record.target_path,)
            ).fetchone()
            assert row is not None
            return LinkManifestRecord(
                id=row["id"],
                item_id=row["item_id"],
                drive_root=row["drive_root"],
                source_path=row["source_path"],
                target_path=row["target_path"],
                kind=LinkKind(row["kind"]),
                st_dev=row["st_dev"],
                st_ino=row["st_ino"],
                updated_at=row["updated_at"],
            )

    def list_manifest_for_item(self, item_id: int) -> list[LinkManifestRecord]:
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM link_manifest WHERE item_id = ? ORDER BY target_path ASC", (item_id,)
            ).fetchall()
            return [
                LinkManifestRecord(
                    id=r["id"],
                    item_id=r["item_id"],
                    drive_root=r["drive_root"],
                    source_path=r["source_path"],
                    target_path=r["target_path"],
                    kind=LinkKind(r["kind"]),
                    st_dev=r["st_dev"],
                    st_ino=r["st_ino"],
                    updated_at=r["updated_at"],
                )
                for r in rows
            ]

    def list_all_manifest_paths(self) -> list[Path]:
        with self.connection() as conn:
            rows = conn.execute("SELECT target_path FROM link_manifest ORDER BY target_path ASC").fetchall()
            return [Path(r["target_path"]) for r in rows]

    def delete_manifest_for_item(self, item_id: int) -> int:
        with self.connection() as conn:
            cur = conn.execute("DELETE FROM link_manifest WHERE item_id = ?", (item_id,))
            return cur.rowcount

    def delete_manifest_paths(self, paths: list[Path]) -> int:
        if not paths:
            return 0
        with self.connection() as conn:
            cur = conn.executemany(
                "DELETE FROM link_manifest WHERE target_path = ?",
                [(str(p),) for p in paths],
            )
            return cur.rowcount

    # --- app_settings ---

    def set_setting(self, key: str, value: Any, *, is_secret: bool = False) -> None:
        now = _utc_now()
        with self.connection() as conn:
            conn.execute(
                """
                INSERT INTO app_settings (key, value_json, is_secret, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value_json = excluded.value_json,
                    is_secret = excluded.is_secret,
                    updated_at = excluded.updated_at
                """,
                (key, json.dumps(value, ensure_ascii=False), 1 if is_secret else 0, now),
            )

    def get_all_settings(self) -> dict[str, Any]:
        with self.connection() as conn:
            rows = conn.execute("SELECT key, value_json FROM app_settings").fetchall()
            return {r["key"]: json.loads(r["value_json"]) for r in rows}

    # --- music_artists ---

    def get_music_artist_by_mbid(self, mb_artist_id: str) -> MusicArtistRecord | None:
        clean = (mb_artist_id or "").strip()
        if not clean:
            return None
        with self.connection() as conn:
            row = conn.execute(
                "SELECT * FROM music_artists WHERE mb_artist_id = ?",
                (clean,),
            ).fetchone()
            return _row_to_music_artist(row) if row is not None else None

    def find_music_artist_by_alias(self, name: str) -> MusicArtistRecord | None:
        from backend.providers.music_taxonomy import is_generic_placeholder_artist

        key = _norm_artist_lookup(name)
        if not key or is_generic_placeholder_artist(key):
            return None
        stripped = re.sub(r"\s*\([^\)]*[\u4e00-\u9fff][^\)]*\)$", "", key).strip()
        targets = {key, stripped} - {""}
        with self.connection() as conn:
            rows = conn.execute("SELECT * FROM music_artists ORDER BY id ASC").fetchall()
            for row in rows:
                rec = _row_to_music_artist(row)
                pool = {
                    _norm_artist_lookup(rec.canonical_key),
                    _norm_artist_lookup(rec.canonical_name),
                    _norm_artist_lookup(rec.zh_name),
                    *(
                        _norm_artist_lookup(a)
                        for a in rec.aliases_json
                        if a and not is_generic_placeholder_artist(a)
                    ),
                } - {""}
                if targets & pool:
                    return rec
            return None

    def upsert_music_artist(
        self,
        record: MusicArtistRecord,
        *,
        prefer_record_canonical: bool = False,
    ) -> MusicArtistRecord:
        now = _utc_now()
        with self.connection() as conn:
            existing_row: sqlite3.Row | None = None
            if record.mb_artist_id:
                existing_row = conn.execute(
                    "SELECT * FROM music_artists WHERE mb_artist_id = ?",
                    (record.mb_artist_id,),
                ).fetchone()
            if existing_row is None:
                existing_row = conn.execute(
                    "SELECT * FROM music_artists WHERE canonical_key = ?",
                    (record.canonical_key,),
                ).fetchone()

            if existing_row is None:
                cur = conn.execute(
                    """
                    INSERT INTO music_artists (
                        canonical_key, mb_artist_id, canonical_name, sort_name, zh_name,
                        is_chinese, aliases_json, image_url, image_source, image_cache_path, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        record.canonical_key,
                        record.mb_artist_id,
                        record.canonical_name,
                        record.sort_name,
                        record.zh_name,
                        1 if record.is_chinese else 0,
                        _to_json(list(dict.fromkeys(a for a in record.aliases_json if a))),
                        record.image_url,
                        record.image_source,
                        record.image_cache_path,
                        now,
                    ),
                )
                row = conn.execute(
                    "SELECT * FROM music_artists WHERE id = ?",
                    (int(cur.lastrowid),),
                ).fetchone()
                assert row is not None
                return _row_to_music_artist(row)

            existing = _row_to_music_artist(existing_row)
            merged_aliases: list[str] = []
            seen_norm: set[str] = set()
            for a in [
                *existing.aliases_json,
                *record.aliases_json,
                record.canonical_name,
                existing.canonical_name,
            ]:
                clean_a = (a or "").strip()
                norm_a = _norm_artist_lookup(clean_a)
                if clean_a and norm_a not in seen_norm:
                    seen_norm.add(norm_a)
                    merged_aliases.append(clean_a)

            mb_id = record.mb_artist_id or existing.mb_artist_id
            zh_name = record.zh_name or existing.zh_name
            canon_key = existing.canonical_key
            if (
                prefer_record_canonical
                and record.canonical_key
                and record.canonical_key != existing.canonical_key
            ):
                clash = conn.execute(
                    "SELECT id FROM music_artists WHERE canonical_key = ? AND id != ?",
                    (record.canonical_key, existing.id),
                ).fetchone()
                if clash is None:
                    canon_key = record.canonical_key
            canon_name = (
                (record.canonical_name or existing.canonical_name)
                if prefer_record_canonical
                else (existing.canonical_name or record.canonical_name)
            )
            sort_name = (
                (record.sort_name or existing.sort_name)
                if prefer_record_canonical
                else (record.sort_name or existing.sort_name)
            )
            is_cn = (
                record.is_chinese if prefer_record_canonical else (existing.is_chinese or record.is_chinese)
            )
            img_url = record.image_url or existing.image_url
            img_src = record.image_source or existing.image_source
            img_cache = record.image_cache_path or existing.image_cache_path

            conn.execute(
                """
                UPDATE music_artists SET
                    canonical_key = ?,
                    mb_artist_id = ?,
                    canonical_name = ?,
                    sort_name = ?,
                    zh_name = ?,
                    is_chinese = ?,
                    aliases_json = ?,
                    image_url = ?,
                    image_source = ?,
                    image_cache_path = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    canon_key,
                    mb_id,
                    canon_name,
                    sort_name,
                    zh_name,
                    1 if is_cn else 0,
                    _to_json(merged_aliases),
                    img_url,
                    img_src,
                    img_cache,
                    now,
                    existing.id,
                ),
            )
            row = conn.execute("SELECT * FROM music_artists WHERE id = ?", (existing.id,)).fetchone()
            assert row is not None
            return _row_to_music_artist(row)

    def list_music_artists(self, limit: int = 200) -> list[MusicArtistRecord]:
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM music_artists ORDER BY canonical_name ASC LIMIT ?",
                (limit,),
            ).fetchall()
            return [_row_to_music_artist(r) for r in rows]
