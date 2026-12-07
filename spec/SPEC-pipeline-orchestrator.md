# Spec: pipeline-orchestrator — V1

## Objective

Connect `media-scanner`, `metadata-providers`, and `nfo-artwork-jellyfin` into an idempotent, single-flight orchestration state machine with confidence-based auto-approval vs. manual review routing, persistent human overrides, dry-run diff planning, scheduled/webhook triggers, and an inode-accurate NAS legacy migration importer that takes over `sync_bd_links.py`, `sync_live_links.py`, and `sync_mv_nfo.py` without re-scraping existing assets.

## Tech Stack

- Python `3.12+`
- Depends on `core-storage`, `media-scanner`, `metadata-providers`, `nfo-artwork-jellyfin`
- `asyncio` (`asyncio.Lock` single-flight task guard, `JobLogger` streaming to SQLite + SSE pub/sub)

## Commands

- **Integration Tests:** `.venv\Scripts\python.exe -m pytest tests/integration/test_pipeline_e2e.py tests/integration/test_nas_importer.py -q`
- **Coverage Check:** `.venv\Scripts\python.exe -m pytest tests/integration --cov=backend/pipeline --cov-report=term-missing`
- **Lint & Format:** `.venv\Scripts\python.exe -m ruff check backend/pipeline tests/integration && .venv\Scripts\python.exe -m ruff format --check backend/pipeline tests/integration`

## Project Structure

```text
backend/pipeline/
├── __init__.py
├── engine.py         # State machine (scan -> match -> plan/dry-run -> apply -> verify -> refresh)
├── rules.py          # Manual review actions (approve, batch_approve, ignore, re_search, override save)
├── scheduler.py      # Single-flight job runner, interval scheduler, polling watcher, webhook trigger
└── nas_importer.py   # Migrates mv_metadata_cache.json + existing /link/{bd,concerts,mv} via (st_dev, st_ino)
```

## Interface & Domain Contract

### 1. Item Lifecycle State Machine (`engine.py`)
States for `media_items.status`:
`discovered` → `parsed` → `matched` → (`needs_review` | `approved`) → `synced` (or `ignored` | `error`)
- **Override precedence**: Before parsing/matching, check `manual_overrides` by `source_key`.
  - If `action == "ignore"`, mark `ignored` and exclude from target linking.
  - If `action == "override"`, apply user's pinned `category`, `title`, `artists`, `year`, `tmdb_id`, `poster_source`, `lockdata`, `version_tag`, `disc_number`, skipping ambiguous auto-guessing (`status = "approved"`).
- **Auto-approval gating** (when no manual override exists):
  - Auto-approve ONLY IF:
    1. `review_reason` is `None` (NOT `suspected_concert_in_mv`, NOT `possible_duplicate`, NOT ambiguous multi-disc BD)
    2. AND confidence `>= config.thresholds.auto_approve_score` (default `0.85`), OR (`category == "bd"` / `"concerts"` with exact TMDB match `>= 0.85`).
  - Otherwise route to `needs_review` with clear `review_reason` and top-N ranked `candidates` stored in `matched_json`.
- **Execution (`sync`)**:
  - Supports `dry_run: bool = False`: computes exact `SyncPlan` (hardlinks to create, XML diffs, posters to fetch/grab, orphans if enabled) without writing disk or calling Jellyfin.
  - Real sync runs hardlinks (`link_tree` / `safe_hardlink`), writes `.nfo`, resolves artwork (`artwork.py`), updates `link_manifest`, runs `verify_hardlinks()` asserting `bad_nlink == 0`, optionally cleans tracked orphans when `cleanup_orphans_on_sync=True`, and triggers targeted `jellyfin.refresh_library()` for modified libraries.

### 2. Human Review & Override Persistence (`rules.py`)
- `approve_item(item_id, payload: ApprovePayload) -> MediaItem`: validates user edits (including category reassignment, e.g., moving a `suspected_concert_in_mv` item from `mv` to `concerts`), persists permanent rule to `manual_overrides`, optionally promotes artist typo to `artist_aliases`, and immediately executes sync for that single item (`sync_item(item_id)`) so the user sees instant target creation.
- `batch_approve(item_ids: list[int], min_confidence: float = 0.70) -> BatchResult`: approves queued items using their top candidate.
- `ignore_item(item_id, reason: str | None) -> MediaItem`: persists `action="ignore"` in `manual_overrides` and removes any previously tracked link manifest entries for that item (never touching source).
- `re_search_item(item_id, query_override: str, provider_filter: str | None, bypass_cache: bool = True) -> list[MetadataCandidate]`: runs live multi-provider search for the Web UI modal.
- `grab_frame_preview(item_id, timestamp_sec: float | None) -> Path`: extracts preview JPEG into `{data_dir}/previews/` so user can inspect and confirm a video frame before applying.

### 3. Scheduler & Webhook Trigger (`scheduler.py`)
- Uses an `asyncio.Lock` per pipeline execution so overlapping UI clicks, cron ticks, and webhook calls queue or return `JobAlreadyRunningError` cleanly rather than corrupting state.
- Optional interval scanner (`scan_interval_minutes > 0`) and MergerFS-friendly polling watcher (periodic directory mtime/entry diff rather than relying on inotify over MergerFS FUSE).
- Webhook handler (`trigger_webhook_scan(category_hint, source_path_hint)`) allows qBittorrent / Transmission / MoviePilot post-download scripts to trigger an incremental scan.

### 4. NAS Legacy Migration Importer (`nas_importer.py`)
Idempotently imports existing NAS setup so zero already-curated items require re-scraping:
1. **Cache import**: Reads `mv_metadata_cache.json` and inserts entries into `provider_cache` (`provider="itunes"`).
2. **Inode-based target takeover**: Scans each drive's `{drv}/link/{bd,concerts,mv}` alongside `{drv}/{bd,media/live,mv}`:
   - Builds `(st_dev, st_ino) -> source_path` map across source directories (O(N), read-only).
   - For each existing hardlinked file under `{drv}/link/...`, locates exact source file via `(st_dev, st_ino)`.
   - Reads existing `[tmdbid-(\d+)]` folder tags, version suffixes (`- 1080p MKV`, `- 本篇`, `- 定点视角`, `- disc1`), and existing `movie.nfo` / `<musicvideo>.nfo` via `parse_nfo()`, plus existing `-poster.*` / `poster.png` / `fanart.png`.
   - Populates `media_items` (`status="synced"`), `manual_overrides` (preserving all 21 concert mappings, 26 MV overrides, and multi-disc BD choices cleanly as data), and `link_manifest`.
   - Reports exact matched, imported-cache, and unmatched-orphan counts without modifying any file on disk.

## Code Style

- Keep the orchestrator cleanly decoupled from FastAPI HTTP concerns: emit structured progress events via an async callback/broker interface so CLI, scheduler, and Web SSE all share one engine.

```python
from __future__ import annotations

from dataclasses import dataclass
from typing import Awaitable, Callable


@dataclass(slots=True)
class SyncPlanItem:
    item_id: int
    category: str
    target_dir: str
    links_to_create: int
    nfo_changed: bool
    artwork_action: str


LogCallback = Callable[[str, str], Awaitable[None]]
```

## Testing Strategy

- **Framework:** `pytest` + `pytest-asyncio` + `respx` + real `ffmpeg` on synthetic dual-drive `tmp_path` (`drive_a`, `drive_b`).
- **Integration tests (`tests/integration/`):**
  - `test_pipeline_e2e.py`: populates `drive_a` & `drive_b` with BD (Remux + multi-disc BDMV + bonus CD), Concerts (TMDB hit + non-TMDB livestream + multi-version + concert misplaced in `mv/`), and MVs (with local companion poster + mocked iTunes hit + no-hit requiring real `ffmpeg` frame grab). Verifies:
    - `dry_run=True` creates 0 target files;
    - Full scan+sync creates valid hardlinks (`st_nlink >= 2`, `bad_nlink == 0`), skips bonus CD, routes low-confidence & misplaced concert to `needs_review`;
    - Manual `approve_item` reclassifies misplaced concert to `concerts`, syncs it, and second full pipeline re-run is 100% idempotent (`0` extra writes, `0` re-scrapes).
  - `test_nas_importer.py`: pre-creates legacy NAS-style `/link/{bd,concerts,mv}` hardlinks + `.nfo` + `mv_metadata_cache.json`, runs `import_nas_legacy()`, and verifies 100% inode recovery into `manual_overrides` + `link_manifest` with zero disk mutation.

## Boundaries

- **Always:** Acquire the single-flight lock before modifying `media_items` or `link_manifest`; run `verify_hardlinks()` at the end of every non-dry-run sync; persist human review choices in `manual_overrides`.
- **Ask first:** Enabling `cleanup_orphans_on_sync=True` by default; changing auto-approval thresholds to be more permissive.
- **Never:** Auto-delete files outside `link_manifest`; auto-ingest `suspected_concert_in_mv` items into `mv` without human confirmation; bypass `manual_overrides` on subsequent syncs.

## Success Criteria

- End-to-end dual-drive pipeline test passes completely offline (mocked HTTP + real `ffmpeg` + real `os.link`), with `bad_nlink == 0` and 100% idempotent second run.
- Legacy NAS importer recovers 100% of existing inode-linked items, `.nfo` metadata, and `mv_metadata_cache.json` without touching target or source files.

## Out of Scope (Deferred)

- Distributed multi-node task workers (Celery/Redis) — overkill for single-NAS deployment within a `<= 150 MiB` memory envelope.

## Open Questions

- None blocking V1 (`cleanup_orphans_on_sync` defaults to `False` for safety and can be toggled in settings).
