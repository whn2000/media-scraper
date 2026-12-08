# Implementation Tasks — `media-scraper` V1

## Milestone 0: Project Scaffold & Environment
- [x] Task: Create `pyproject.toml`, `config.example.yaml`, package skeletons, and `.venv`
  - Acceptance: Editable package `media-scraper[dev]` installs cleanly into `.venv`; `pytest` and `ruff` execute without error.
  - Verify: `.venv\Scripts\python.exe -m pytest --version` and `.venv\Scripts\python.exe -m ruff --version`
  - Files: `pyproject.toml`, `config.example.yaml`, `backend/__init__.py`, `backend/core/__init__.py`, `tests/__init__.py`, `tests/conftest.py`

## Milestone 1: `core-storage` (Layer 0)
- [x] Task: Write failing unit tests for config, SQLite DB, and hardlink engine (TDD RED)
  - Acceptance: All 3 unit test modules exist and fail before `backend/core` implementation.
  - Verify: `.venv\Scripts\python.exe -m pytest tests/unit/test_config.py tests/unit/test_db.py tests/unit/test_hardlink.py -q` (fails as expected)
  - Files: `tests/unit/test_config.py`, `tests/unit/test_db.py`, `tests/unit/test_hardlink.py`
- [x] Task: Implement `models.py` and `config.py` (`AppConfig`, YAML/env/DB merge, secret masking)
  - Acceptance: Config priority merge, secret masking, and YAML loading tests pass.
  - Verify: `.venv\Scripts\python.exe -m pytest tests/unit/test_config.py -q`
  - Files: `backend/core/models.py`, `backend/core/config.py`
- [x] Task: Implement `001_initial.sql` and `db.py` (WAL SQLite, migrations, seeded aliases, repositories)
  - Acceptance: WAL mode active, idempotent migrations, all 16 alias groups seeded, all table CRUD tests pass.
  - Verify: `.venv\Scripts\python.exe -m pytest tests/unit/test_db.py -q`
  - Files: `backend/core/migrations/001_initial.sql`, `backend/core/db.py`
- [x] Task: Implement `hardlink.py` (`safe_hardlink`, `link_tree`, `verify_hardlinks`, `cleanup_orphans`) and package exports
  - Acceptance: Same-dev hardlinks, `CrossDeviceLinkError`, `UnsafePathError`, `dry_run`, BDMV tree linking, audit, and cleanup tests pass; `backend/core` coverage `>= 90%`; `ruff` clean.
  - Verify: `.venv\Scripts\python.exe -m pytest tests/unit/test_config.py tests/unit/test_db.py tests/unit/test_hardlink.py --cov=backend/core --cov-report=term-missing -q`
  - Files: `backend/core/hardlink.py`, `backend/core/__init__.py`, `tests/conftest.py`

## Milestone 2: Layer 1 Modules (Parallelizable)
- [x] Task: Implement `media-scanner` (`bdmv.py`, `discovery.py`, `probe.py`, `parser.py`, `llm_parser.py`, `classifier.py`) via TDD
  - Acceptance: `>= 90%` accuracy on `30+` PT filename fixtures, bonus audio CDs skipped, `suspected_concert_in_mv` and duplicates flagged, mocked LLM cache verified.
  - Verify: `.venv\Scripts\python.exe -m pytest tests/unit/test_discovery.py tests/unit/test_parser.py tests/unit/test_classifier.py -q`
  - Files: `backend/scanner/*.py`, `tests/fixtures/pt_filenames.json`, `tests/unit/test_discovery.py`, `tests/unit/test_parser.py`, `tests/unit/test_classifier.py`
- [x] Task: Implement `metadata-providers` (`base.py`, `http_client.py`, `tmdb.py`, `itunes.py`, `musicbrainz.py`, `vgmdb.py`, `imvdb.py`, `local_art.py`, `aggregator.py`) via TDD
  - Acceptance: Offline `respx` tests pass, SQLite cache hits prevent repeat requests, MusicBrainz rate limit <= 1 req/s, CJK + Latin confidence scoring verified.
  - Verify: `.venv\Scripts\python.exe -m pytest tests/unit/test_providers.py tests/unit/test_aggregator.py -q`
  - Files: `backend/providers/*.py`, `tests/unit/test_providers.py`, `tests/unit/test_aggregator.py`
- [x] Task: Implement `nfo-artwork-jellyfin` (`layout.py`, `nfo.py`, `artwork.py`, `frame_grabber.py`, `jellyfin.py`) via TDD
  - Acceptance: Jellyfin 12.4 layouts, XML round-trip, real `ffmpeg` non-black frame grab, and `MediaBrowser Token` header assertions pass.
  - Verify: `.venv\Scripts\python.exe -m pytest tests/unit/test_layout.py tests/unit/test_nfo.py tests/unit/test_artwork.py tests/unit/test_jellyfin.py -q`
  - Files: `backend/output/*.py`, `tests/unit/test_layout.py`, `tests/unit/test_nfo.py`, `tests/unit/test_artwork.py`, `tests/unit/test_jellyfin.py`

## Milestone 3: `pipeline-orchestrator` & CLI (Layer 2)
- [x] Task: Implement `pipeline-orchestrator` (`engine.py`, `rules.py`, `scheduler.py`, `nas_importer.py`) and `backend/main.py` CLI via TDD
  - Acceptance: Dual-drive E2E test passes (`dry_run`, real hardlinks, `bad_nlink == 0`, manual override re-sync idempotency) and NAS inode importer recovers legacy links/cache cleanly.
  - Verify: `.venv\Scripts\python.exe -m pytest tests/integration/test_pipeline_e2e.py tests/integration/test_nas_importer.py -q`
  - Files: `backend/pipeline/*.py`, `backend/main.py`, `tests/integration/test_pipeline_e2e.py`, `tests/integration/test_nas_importer.py`

## Milestone 4: `web-review-ui` & Container Packaging (Layer 3)
- [x] Task: Implement FastAPI REST + SSE routes (`backend/api/`) via TDD
  - Acceptance: All REST endpoints, SSE stream, secret masking, artwork path safety, and poster upload validation pass `test_api.py`.
  - Verify: `.venv\Scripts\python.exe -m pytest tests/integration/test_api.py -q`
  - Files: `backend/api/*.py`, `backend/api/routes/*.py`, `tests/integration/test_api.py`
- [x] Task: Implement Vue 3 + Tailwind SPA (`web/`)
  - Acceptance: All 5 views (`Dashboard`, `ReviewWorkbench`, `Library`, `Rules`, `Settings`) compile and bundle into `web/dist`.
  - Verify: `npm --prefix web run typecheck` and `npm --prefix web run build`
  - Files: `web/package.json`, `web/tsconfig.json`, `web/vite.config.ts`, `web/src/**`
- [x] Task: Package Docker (`Dockerfile`, `.dockerignore`, `compose.yaml` with `x-casaos`) & `README.md`
  - Acceptance: `docker compose config` validates cleanly; full backend + frontend + lint checks green.
  - Verify: `docker compose config` and full `pytest` + `ruff` + `npm run build`
  - Files: `Dockerfile`, `.dockerignore`, `compose.yaml`, `README.md`

## Milestone 5: `music-library` Integration (`v1.1.0`)
- [x] Task: Phase A — Spec, `mutagen` dep, `NavidromeConfig`/`MusicConfig`, `scanner/music.py`, NetEase/lyrics/taxonomy providers, safe CoW/Padding tagger, `navidrome.py`, and music unit tests
- [x] Task: Phase B — Orchestrator `music` scan/sync & Navidrome trigger, API endpoints, Vue 3 UI (`music` category + Navidrome settings), full local test & lint verification
- [x] Task: Phase C — Anti-split MBID artist identity, multi-artist splitting, local artist.jpg portrait caching, and live/full verification
