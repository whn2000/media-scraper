CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS media_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_key TEXT UNIQUE NOT NULL,
    drive_root TEXT NOT NULL,
    source_path TEXT NOT NULL,
    category TEXT NOT NULL,
    disc_role TEXT NOT NULL,
    status TEXT NOT NULL,
    source_inode TEXT,
    file_size INTEGER,
    duration_sec REAL,
    parsed_json TEXT,
    matched_provider TEXT,
    matched_external_id TEXT,
    matched_json TEXT,
    confidence REAL,
    review_reason TEXT,
    target_dir TEXT,
    target_files_json TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_media_items_status ON media_items (status);
CREATE INDEX IF NOT EXISTS idx_media_items_category ON media_items (category);
CREATE INDEX IF NOT EXISTS idx_media_items_review_reason ON media_items (review_reason);

CREATE TABLE IF NOT EXISTS manual_overrides (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_key TEXT UNIQUE NOT NULL,
    category TEXT NOT NULL,
    action TEXT NOT NULL,
    title TEXT,
    original_title TEXT,
    year INTEGER,
    premiered TEXT,
    artists_json TEXT,
    genres_json TEXT,
    tags_json TEXT,
    album TEXT,
    tmdb_id TEXT,
    external_id TEXT,
    external_provider TEXT,
    lockdata INTEGER NOT NULL DEFAULT 1,
    version_tag TEXT,
    disc_number INTEGER,
    poster_source TEXT,
    poster_path TEXT,
    fanart_path TEXT,
    frame_timestamp_sec REAL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS artist_aliases (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    alias TEXT UNIQUE NOT NULL,
    canonical_name TEXT NOT NULL,
    note TEXT
);

CREATE TABLE IF NOT EXISTS provider_cache (
    cache_key TEXT PRIMARY KEY,
    provider TEXT NOT NULL,
    query_text TEXT NOT NULL,
    response_json TEXT NOT NULL,
    expires_at TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_type TEXT NOT NULL,
    status TEXT NOT NULL,
    dry_run INTEGER NOT NULL DEFAULT 0,
    summary_json TEXT,
    started_at TEXT NOT NULL,
    finished_at TEXT
);

CREATE TABLE IF NOT EXISTS job_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id INTEGER NOT NULL,
    level TEXT NOT NULL,
    message TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (job_id) REFERENCES jobs (id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_job_logs_job_id ON job_logs (job_id, id);

CREATE TABLE IF NOT EXISTS link_manifest (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id INTEGER NOT NULL,
    drive_root TEXT NOT NULL,
    source_path TEXT,
    target_path TEXT UNIQUE NOT NULL,
    kind TEXT NOT NULL,
    st_dev INTEGER,
    st_ino INTEGER,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (item_id) REFERENCES media_items (id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_link_manifest_item_id ON link_manifest (item_id);

CREATE TABLE IF NOT EXISTS app_settings (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    is_secret INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);
