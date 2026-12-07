# Spec: core-storage — V1

## Objective

Provide the foundational configuration system, SQLite (`WAL`) persistence layer with versioned migrations, pre-seeded artist alias dictionary, and **physical-drive-aware PT-seeding-safe hardlink engine** shared by all downstream modules. Success means zero possibility of cross-device fallback copying, zero source file mutation, deterministic schema initialization, and reliable tracking of every created link/sidecar path.

## Tech Stack

- Python `3.12+`
- `pydantic>=2.8`, `pydantic-settings`, `pyyaml` (configuration loading & validation)
- Standard-library `sqlite3` in `WAL` mode (raw SQL + explicit versioned `.sql` / Python migrations)
- Standard-library `os`, `pathlib`, `dataclasses`, `hashlib`

## Commands

- **Unit Tests:** `.venv\Scripts\python.exe -m pytest tests/unit/test_config.py tests/unit/test_db.py tests/unit/test_hardlink.py -q`
- **Coverage Check:** `.venv\Scripts\python.exe -m pytest tests/unit/test_config.py tests/unit/test_db.py tests/unit/test_hardlink.py --cov=backend/core --cov-report=term-missing`
- **Lint & Format:** `.venv\Scripts\python.exe -m ruff check backend/core tests/unit && .venv\Scripts\python.exe -m ruff format --check backend/core tests/unit`

## Project Structure

```text
backend/core/
├── __init__.py
├── config.py          # AppConfig, LibraryConfig, LLMConfig, env/YAML/DB merge
├── db.py              # SQLite WAL connection factory, migration runner, repositories
├── migrations/
│   └── 001_initial.sql
├── models.py          # Shared domain enums & Pydantic/dataclass models
└── hardlink.py        # PT-safe hardlink primitives, BDMV tree linker, verification, cleanup
```

## Interface & Domain Contract

### 1. Configuration (`AppConfig`)
Loaded in priority order: `env vars (MS_*)` > `app_settings` table (runtime Web UI overrides) > `config.yaml` > model defaults.
- `drives: list[str]` (default `["/mnt/hc620", "/mnt/hc6202"]`; supports single-drive paths for local Windows/Linux testing)
- `libraries`:
  - `bd`: `source_rel="bd"`, `target_rel="link/bd"`, `jellyfin_library_name="BD原盘"`
  - `concerts`: `source_rel="media/live"`, `target_rel="link/concerts"`, `jellyfin_library_name="演唱会"`
  - `mv`: `source_rel="mv"`, `target_rel="link/mv"`, `jellyfin_library_name="MV"`
- `proxy_url: str | None` (e.g., `http://127.0.0.1:20171`)
- `providers`: `tmdb_read_token`, `tmdb_api_key`, `imvdb_api_key`, `tmdb_languages=["zh-CN", "zh-HK", "en-US", "ja-JP"]`, `cache_ttl_days=30`
- `jellyfin`: `url`, `api_key`, `refresh_after_sync=True`
- `llm`: `enabled=False`, `provider="openai_compatible"` (`openai_compatible` | `gemini`), `base_url`, `api_key`, `model`
- `thresholds`: `auto_approve_score=0.85`, `concert_duration_min_sec=1080`
- `data_dir: Path` (default `/data` in Docker, `./data` locally)
- `scan_interval_minutes: int` (default `0`, manual/webhook; `>0` enables periodic scan)
- `cleanup_orphans_on_sync: bool` (default `False` — explicit opt-in before unlinking orphaned target links)

### 2. SQLite Schema (`001_initial.sql`, WAL Mode)
Pragmas enforced on every connection: `journal_mode=WAL`, `foreign_keys=ON`, `busy_timeout=5000`, `synchronous=NORMAL`.
Tables:
- `schema_migrations(version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)`
- `media_items(id INTEGER PRIMARY KEY, source_key TEXT UNIQUE NOT NULL, drive_root TEXT NOT NULL, source_path TEXT NOT NULL, category TEXT NOT NULL, disc_role TEXT NOT NULL, status TEXT NOT NULL, source_inode TEXT, file_size INTEGER, duration_sec REAL, parsed_json TEXT, matched_provider TEXT, matched_external_id TEXT, matched_json TEXT, confidence REAL, review_reason TEXT, target_dir TEXT, target_files_json TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL)`
- `manual_overrides(id INTEGER PRIMARY KEY, source_key TEXT UNIQUE NOT NULL, category TEXT NOT NULL, action TEXT NOT NULL, title TEXT, original_title TEXT, year INTEGER, premiered TEXT, artists_json TEXT, genres_json TEXT, tags_json TEXT, album TEXT, tmdb_id TEXT, external_id TEXT, external_provider TEXT, lockdata INTEGER NOT NULL DEFAULT 1, version_tag TEXT, disc_number INTEGER, poster_source TEXT, poster_path TEXT, fanart_path TEXT, frame_timestamp_sec REAL, updated_at TEXT NOT NULL)`
- `artist_aliases(id INTEGER PRIMARY KEY, alias TEXT UNIQUE NOT NULL, canonical_name TEXT NOT NULL, note TEXT)`
- `provider_cache(cache_key TEXT PRIMARY KEY, provider TEXT NOT NULL, query_text TEXT NOT NULL, response_json TEXT NOT NULL, expires_at TEXT, updated_at TEXT NOT NULL)`
- `jobs(id INTEGER PRIMARY KEY, job_type TEXT NOT NULL, status TEXT NOT NULL, dry_run INTEGER NOT NULL DEFAULT 0, summary_json TEXT, started_at TEXT NOT NULL, finished_at TEXT)`
- `job_logs(id INTEGER PRIMARY KEY, job_id INTEGER NOT NULL, level TEXT NOT NULL, message TEXT NOT NULL, created_at TEXT NOT NULL, FOREIGN KEY(job_id) REFERENCES jobs(id) ON DELETE CASCADE)`
- `link_manifest(id INTEGER PRIMARY KEY, item_id INTEGER NOT NULL, drive_root TEXT NOT NULL, source_path TEXT, target_path TEXT UNIQUE NOT NULL, kind TEXT NOT NULL, st_dev INTEGER, st_ino INTEGER, updated_at TEXT NOT NULL, FOREIGN KEY(item_id) REFERENCES media_items(id) ON DELETE CASCADE)`
- `app_settings(key TEXT PRIMARY KEY, value_json TEXT NOT NULL, is_secret INTEGER NOT NULL DEFAULT 0, updated_at TEXT NOT NULL)`

Pre-seeded `artist_aliases` (inserted idempotently via `INSERT OR IGNORE`):
- `KAF` / `花谱` → `花譜`
- `Isekaijoucho` / `异世界情绪` → `ヰ世界情緒`
- `Harusaruhi` / `春猿火` → `春猿火`
- `RIME` / `理芽` → `理芽`
- `KOKO` / `幸祜` → `幸祜`
- `V.W.P` / `VWP` → `V.W.P`
- `Yorushika` / `夜鹿` → `夜鹿`
- `Nakajima Miyuki` / `中島みゆき` → `中岛美雪`
- `BTS(防弹少年团)` → `BTS`
- `Girls Generation` / `Girls' Generation` / `少女時代` → `少女时代`
- `Jane Zhang` → `张靓颖`
- `Taylor.Swiftft` / `Taylor Swiftft` → `Taylor Swift`
- `Celine Dion` → `Céline Dion`
- `李艺真(Ailee)` → `Ailee`
- `R.Kelly` → `R. Kelly`
- `keith Urban` → `Keith Urban`

### 3. PT-Safe Hardlink Engine (`backend/core/hardlink.py`)
- `CrossDeviceLinkError(RuntimeError)`
- `UnsafePathError(ValueError)`
- `safe_hardlink(src: Path, dst: Path, allowed_target_root: Path, dry_run: bool = False) -> LinkStatus` (`"linked"` | `"exists"` | `"would_link"`):
  1. Validates `dst.resolve(strict=False)` is strictly inside `allowed_target_root.resolve(strict=False)` (prevents path traversal).
  2. Checks `st_src = os.stat(src)` and `st_dir = os.stat(dst.parent)` (creating dirs with `0o755` unless `dry_run=True`; in `dry_run`, resolves nearest existing parent for `st_dev` check).
  3. Raises `CrossDeviceLinkError` immediately if `st_src.st_dev != st_dir.st_dev`.
  4. If `dst` exists and shares `(st_dev, st_ino)` with `src`, returns `"exists"`.
  5. If `dst` exists with a different inode, replaces `dst` only (never `src`).
  6. Calls `os.link(src, dst)` when not `dry_run`.
- `link_tree(src_root: Path, dst_root: Path, allowed_target_root: Path, dry_run: bool = False) -> TreeLinkReport`: recursively mirrors directory structure (`0o755`) and hardlinks every file inside `src_root`.
- `verify_hardlinks(target_root: Path, exclude_exts: set[str] | None = None) -> HardlinkAudit`: walks `target_root`, ignores sidecar extensions (`.nfo`, `.jpg`, `.jpeg`, `.png`, `.webp`), counts `total_files` and `bad_nlink` (`st_nlink < 2`).
- `cleanup_orphans(tracked_paths: list[Path], active_paths: set[Path], allowed_target_root: Path, dry_run: bool = False) -> list[Path]`: unlinks only tracked paths inside `allowed_target_root` not present in `active_paths`, and prunes empty parent directories up to (not including) `allowed_target_root`.

## Code Style

- Full Python 3.12 type hints (`X | Y`, `list[...]`, `Path`), `from __future__ import annotations`, explicit domain exceptions, small single-purpose functions with early returns, and docstrings on public classes/functions.

```python
from __future__ import annotations

import os
from pathlib import Path


class CrossDeviceLinkError(RuntimeError):
    """Raised when source and target live on different filesystems."""


def safe_hardlink(
    src: Path,
    dst: Path,
    allowed_target_root: Path,
    *,
    dry_run: bool = False,
) -> str:
    """Create an idempotent same-device hardlink from src to dst."""
    resolved_root = allowed_target_root.resolve()
    resolved_dst_parent = dst.parent.resolve()
    if not resolved_dst_parent.is_relative_to(resolved_root):
        raise ValueError(f"Target escapes root: {dst}")

    st_src = os.stat(src)
    probe_dir = resolved_dst_parent if resolved_dst_parent.exists() else resolved_root
    if st_src.st_dev != os.stat(probe_dir).st_dev:
        raise CrossDeviceLinkError(f"Cross-device hardlink refused: {src} -> {dst}")

    if dry_run:
        return "exists" if dst.exists() and os.stat(dst).st_ino == st_src.st_ino else "would_link"

    dst.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
    if dst.exists():
        st_dst = os.stat(dst)
        if (st_dst.st_dev, st_dst.st_ino) == (st_src.st_dev, st_src.st_ino):
            return "exists"
        dst.unlink()

    os.link(src, dst)
    return "linked"
```

## Testing Strategy

- **Framework:** `pytest` with `tmp_path` isolated filesystems and SQLite databases.
- **Unit tests (`tests/unit/`):**
  - `test_config.py`: YAML loading, env overrides (`MS_PROXY_URL`), `app_settings` precedence, secret masking helpers.
  - `test_db.py`: WAL mode check, migration idempotency, seeded `artist_aliases` presence, CRUD round-trips for `media_items`, `manual_overrides`, and `link_manifest`.
  - `test_hardlink.py`: same-device hardlink (`st_nlink == 2`), idempotent re-run (`"exists"`), mocked cross-device `st_dev` mismatch raising `CrossDeviceLinkError` (verifying no copy occurred), path traversal rejection, `dry_run=True` making zero disk mutations, `verify_hardlinks` catching `nlink == 1`, and `cleanup_orphans` sparing untracked files and source files.

## Boundaries

- **Always:** Enforce `st_src.st_dev == st_dst_dir.st_dev`; use parameterized SQL queries (`?`); keep `dry_run` side-effect-free; run `pytest` and `ruff` after changes.
- **Ask first:** Changing the SQLite schema in a breaking way after V1 ships; changing default `drives` or `libraries` paths.
- **Never:** Fall back to `shutil.copy` / `shutil.move` on `CrossDeviceLinkError`; unlink or modify any file under source directories; store plaintext secrets inside versioned files or fixture snapshots.

## Success Criteria

- `safe_hardlink` and `link_tree` preserve `st_nlink >= 2` and refuse cross-device links 100% of the time in unit tests.
- Database initializes cleanly in WAL mode from an empty `data_dir` and re-runs migrations idempotently without errors.
- `core-storage` unit tests achieve `>= 90%` line coverage with zero `ruff` warnings.

## Out of Scope (Deferred)

- Remote SSH/SFTP hardlinking across separate NAS hosts (V1 assumes local/container volume access to physical drives).
- Distributed multi-worker SQLite locking (V1 runs single-process FastAPI + asyncio/worker pool).

## Open Questions

- None blocking V1 (`core-storage` defaults mirror the verified NAS paths `/mnt/hc620` and `/mnt/hc6202` and can be overridden in `config.yaml`).
