# Implementation Plan — `media-scraper` V1

## Overview

`media-scraper` is an automated PT-seeding-safe media scraping, hardlink organization, NFO/artwork generation, and Web review tool tailored for **BD原盘 (`bd`)**, **演唱会 (`concerts`)**, and **MV (`mv`)** targeting **Jellyfin 12.4+**.

All implementation strictly follows the module boundaries and dependency order defined in [`spec/capability-map.md`](../spec/capability-map.md):

```text
core-storage
   ├──► media-scanner
   ├──► metadata-providers
   └──► nfo-artwork-jellyfin
            └──► pipeline-orchestrator
                      └──► web-review-ui
```

---

## Milestones & Verification Gates

### Milestone 0 — Project Scaffold & Toolchain
- Create `pyproject.toml`, `config.example.yaml`, package skeletons (`backend/`, `tests/`), and isolated Python 3.12 `.venv` with dev dependencies (`pytest`, `pytest-asyncio`, `pytest-cov`, `respx`, `ruff`).
- **Gate:** `.venv` created, editable package installed, `ruff` and `pytest` runnable.

### Milestone 1 (Layer 0) — `core-storage`
- Implement [`spec/SPEC-core-storage.md`](../spec/SPEC-core-storage.md) via strict TDD:
  - `models.py` (domain enums & Pydantic models)
  - `config.py` (`AppConfig` YAML + `MS_*` env + DB `app_settings` merge + secret masking)
  - `migrations/001_initial.sql` + `db.py` (SQLite WAL mode, migrations, pre-seeded `artist_aliases`, repositories)
  - `hardlink.py` (PT-safe same-device hardlinks, BDMV tree linking, `st_nlink >= 2` verification, tracked orphan cleanup)
- **Gate:** Unit tests (`test_config.py`, `test_db.py`, `test_hardlink.py`) pass with `>= 90%` coverage on `backend/core` and zero `ruff` errors. Hand back for Layer 1 planning checkpoint.

### Milestone 2 (Layer 1, Parallelizable) — Scanner, Providers, Output
1. **`media-scanner`** ([`spec/SPEC-media-scanner.md`](../spec/SPEC-media-scanner.md)):
   - `bdmv.py`, `discovery.py`, `probe.py`, `parser.py`, `llm_parser.py`, `classifier.py`
   - **Gate:** `>= 90%` accuracy across `30+` PT filename fixtures; bonus CD skip; `suspected_concert_in_mv` detection.
2. **`metadata-providers`** ([`spec/SPEC-metadata-providers.md`](../spec/SPEC-metadata-providers.md)):
   - `base.py`, `http_client.py`, `tmdb.py`, `itunes.py`, `musicbrainz.py`, `vgmdb.py`, `imvdb.py`, `local_art.py`, `aggregator.py`
   - **Gate:** Offline `respx` suite passes; SQLite cache avoids duplicate outbound calls; MusicBrainz <= 1 req/s verified.
3. **`nfo-artwork-jellyfin`** ([`spec/SPEC-nfo-artwork-jellyfin.md`](../spec/SPEC-nfo-artwork-jellyfin.md)):
   - `layout.py`, `nfo.py`, `artwork.py`, `frame_grabber.py`, `jellyfin.py`
   - **Gate:** XML round-trip tests pass; real `ffmpeg` frame grab skips black frames; Jellyfin 12.4 client uses `Authorization: MediaBrowser Token="..."` only.

### Milestone 3 (Layer 2) — `pipeline-orchestrator` & CLI
- Implement [`spec/SPEC-pipeline-orchestrator.md`](../spec/SPEC-pipeline-orchestrator.md) plus `backend/main.py` CLI (`serve`, `scan`, `sync`, `import-nas`):
  - `engine.py`, `rules.py`, `scheduler.py`, `nas_importer.py`
- **Gate:** End-to-end dual-drive `tmp_path` integration test passes (`dry_run`, real hardlinks, `bad_nlink == 0`, manual override persistence, idempotent re-run, and `(st_dev, st_ino)` NAS legacy migration test).

### Milestone 4 (Layer 3) — `web-review-ui` & Container Packaging
- Implement [`spec/SPEC-web-review-ui.md`](../spec/SPEC-web-review-ui.md):
  - FastAPI REST + SSE routes (`backend/api/`)
  - Vue 3 + TypeScript + Tailwind SPA (`web/`)
  - `Dockerfile`, `compose.yaml` (with `x-casaos`), `README.md`
- **Gate:** `pytest` full suite green, `ruff` clean, `npm --prefix web run typecheck && npm --prefix web run build` green, `docker compose config` valid.

---

## Key Risks & Mitigations

| Risk | Mitigation |
| :--- | :--- |
| **MergerFS cross-drive hardlink failure (`EXDEV`) or silent copy fallback** | Always operate against configured physical drives (`/mnt/hc620`, `/mnt/hc6202`), enforce `st_src.st_dev == st_dst_dir.st_dev` before `os.link`, raise `CrossDeviceLinkError`, and verify `st_nlink >= 2` after sync. |
| **Jellyfin 12.4 breaking layout/auth changes** | Enforce per-MV dedicated folders + `<lockdata>true</lockdata>`, separate Disc 2+ BDMV `movie.nfo`, and strictly send `Authorization: MediaBrowser Token=...`. |
| **Windows SQLite file lock (`PermissionError` in `tmp_path`)** | Always close SQLite connections explicitly in context managers (`conn.close()`). |
| **Provider rate limits / proxy outages** | Centralize `httpx` proxy wiring, token-bucket rate limiters, retry/backoff on 429/5xx, and 30-day SQLite `provider_cache`. |
| **Container RAM limit (`<= 150 MiB` on 15 GiB NAS)** | Use lightweight `sqlite3` + `httpx` + single-worker Uvicorn without heavy ORMs or background browsers. |
