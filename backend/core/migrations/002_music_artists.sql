CREATE TABLE IF NOT EXISTS music_artists (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    canonical_key TEXT NOT NULL UNIQUE,
    mb_artist_id TEXT UNIQUE,
    canonical_name TEXT NOT NULL,
    sort_name TEXT NOT NULL,
    zh_name TEXT NOT NULL DEFAULT '',
    is_chinese INTEGER NOT NULL DEFAULT 0,
    aliases_json TEXT NOT NULL DEFAULT '[]',
    image_url TEXT,
    image_source TEXT,
    image_cache_path TEXT,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_music_artists_name ON music_artists(lower(canonical_name));
