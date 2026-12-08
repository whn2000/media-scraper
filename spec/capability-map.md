# Capability Map: media-scraper — V1

## Initiative Overview

**`media-scraper`** is a self-hosted, PT-seeding-safe automated media scraping, hardlink organization, NFO/artwork generation, and Web review system built specifically for **BD原盘 (`bd`)**, **演唱会 (`concerts`)**, and **MV (`mv`)** targeting **Jellyfin 12.4+**.

It replaces hardcoded per-file NAS maintenance scripts (`sync_bd_links.py`, `sync_live_links.py`, `sync_mv_nfo.py`) with a deterministic, rule-first + multi-provider scraping pipeline, an interactive Vue 3 review workbench for low-confidence or ambiguous items, persistent human override rules, and zero-re-scrape migration of existing NAS libraries.

---

## Approved Capability Map

| Module id | Responsibility | Depends on | Spec Document |
| :--- | :--- | :--- | :--- |
| `core-storage` | App config (`AppConfig`), SQLite (WAL) schema & migrations, seeded artist aliases, physical-drive-aware PT-safe hardlink engine & orphan cleanup | — | [`SPEC-core-storage.md`](SPEC-core-storage.md) |
| `media-scanner` | Source directory & BDMV/BDISO/multi-disc/bonus-CD discovery, `ffprobe` inspection, PT filename parser, optional LLM fallback, cross-category & duplicate classifier | `core-storage` | [`SPEC-media-scanner.md`](SPEC-media-scanner.md) |
| `metadata-providers` | Pluggable async adapters (TMDB, iTunes multi-region, MusicBrainz, VGMdb, optional IMVDb, local art), proxy/rate-limit/cache layer, confidence scoring & candidate aggregation | `core-storage` | [`SPEC-metadata-providers.md`](SPEC-metadata-providers.md) |
| `nfo-artwork-jellyfin` | Jellyfin 12.4 layout engine (`bd`/`concerts`/`mv`), `<movie>` & `<musicvideo>` NFO reader/writer, artwork pipeline + `ffmpeg` non-black frame grabber, Jellyfin 12.4 API client | `core-storage` | [`SPEC-nfo-artwork-jellyfin.md`](SPEC-nfo-artwork-jellyfin.md) |
| `pipeline-orchestrator` | End-to-end state machine, confidence gating, dry-run diff preview, manual override persistence, scheduler & webhook trigger, NAS inode-based legacy importer | `media-scanner`, `metadata-providers`, `nfo-artwork-jellyfin` | [`SPEC-pipeline-orchestrator.md`](SPEC-pipeline-orchestrator.md) |
| `web-review-ui` | FastAPI REST/SSE API, Vue 3 + Tailwind review workbench & library/rules/settings UI, single-image Docker + Dockge/`x-casaos` packaging | `pipeline-orchestrator` | [`SPEC-web-review-ui.md`](SPEC-web-review-ui.md) |
| `music-library` | Music discovery (`media/music` → `link/music`, `_Singles`), duration-fingerprinted scraping (NetEase/iTunes/MB/VGMdb), bilingual artist/genre/LRC lyrics, Btrfs CoW & FLAC padding-safe tagger, Navidrome REST client | `core-storage`, `metadata-providers`, `pipeline-orchestrator` | [`SPEC-music-library.md`](SPEC-music-library.md) |

**Build order:** `core-storage` → (`media-scanner`, `metadata-providers`, `nfo-artwork-jellyfin`) → `pipeline-orchestrator` → `web-review-ui` → `music-library`

---

## Shared V1 Technical Baseline

### Tech Stack
- **Backend Runtime:** Python `3.12+`
- **Web & Validation:** `fastapi`, `uvicorn[standard]`, `pydantic>=2.8`, `pydantic-settings`, `pyyaml`, `python-multipart`
- **Persistence:** Standard-library `sqlite3` in `WAL` mode with explicit SQL migrations (no heavy ORM overhead; target container steady-state RAM `<= 150 MiB`)
- **HTTP & Scraping:** `httpx[socks]`, `beautifulsoup4` / `lxml` (for VGMdb HTML fallback when needed)
- **Media & Imaging:** `pillow`, system `ffmpeg` & `ffprobe`
- **Testing & Quality:** `pytest`, `pytest-asyncio`, `respx`, `httpx` (TestClient/AsyncClient), `ruff`
- **Frontend:** Vue 3 (`<script setup lang="ts">`), TypeScript, Vite, Tailwind CSS, Pinia, `lucide-vue-next`
- **Packaging:** Multi-stage Docker (`node:22-alpine` → `python:3.12-slim` + `ffmpeg` + `gosu`/`su-exec`) with `PUID`/`PGID` and `x-casaos` metadata

### Project Directory Structure
```text
E:\PT projects\media-scraper\
├── AGENTS.md
├── .gitignore
├── pyproject.toml
├── Dockerfile
├── compose.yaml
├── config.example.yaml
├── spec/
│   ├── capability-map.md
│   └── SPEC-*.md
├── backend/
│   ├── __init__.py
│   ├── main.py                      # CLI & Uvicorn server entrypoint
│   ├── core/                        # Module: core-storage
│   │   ├── config.py
│   │   ├── db.py
│   │   ├── migrations/
│   │   ├── models.py
│   │   └── hardlink.py
│   ├── scanner/                     # Module: media-scanner
│   │   ├── discovery.py
│   │   ├── bdmv.py
│   │   ├── probe.py
│   │   ├── parser.py
│   │   ├── llm_parser.py
│   │   └── classifier.py
│   ├── providers/                   # Module: metadata-providers
│   │   ├── base.py
│   │   ├── http_client.py
│   │   ├── tmdb.py
│   │   ├── itunes.py
│   │   ├── musicbrainz.py
│   │   ├── vgmdb.py
│   │   ├── imvdb.py
│   │   ├── local_art.py
│   │   └── aggregator.py
│   ├── output/                      # Module: nfo-artwork-jellyfin
│   │   ├── layout.py
│   │   ├── nfo.py
│   │   ├── artwork.py
│   │   ├── frame_grabber.py
│   │   └── jellyfin.py
│   ├── pipeline/                    # Module: pipeline-orchestrator
│   │   ├── engine.py
│   │   ├── rules.py
│   │   ├── scheduler.py
│   │   └── nas_importer.py
│   └── api/                         # Module: web-review-ui (backend)
│       ├── app.py
│       ├── deps.py
│       ├── sse.py
│       └── routes/
├── web/                             # Module: web-review-ui (frontend)
│   ├── package.json
│   ├── tsconfig.json
│   ├── vite.config.ts
│   └── src/
└── tests/
    ├── conftest.py
    ├── fixtures/
    ├── unit/
    └── integration/
```

### Shared Commands

- **Backend Setup (Windows):**
  ```powershell
  python -m venv .venv
  .venv\Scripts\python.exe -m pip install -e ".[dev]"
  ```
- **Backend Setup (Linux/WSL):**
  ```bash
  python3.12 -m venv .venv
  .venv/bin/python -m pip install -e ".[dev]"
  ```
- **Backend Test & Coverage:**
  ```powershell
  .venv\Scripts\python.exe -m pytest -q
  .venv\Scripts\python.exe -m pytest --cov=backend --cov-report=term-missing
  ```
- **Backend Lint & Format:**
  ```powershell
  .venv\Scripts\python.exe -m ruff check backend tests
  .venv\Scripts\python.exe -m ruff format --check backend tests
  ```
- **Frontend Dev, Typecheck & Build:**
  ```powershell
  npm --prefix web install
  npm --prefix web run dev
  npm --prefix web run typecheck
  npm --prefix web run build
  ```
- **Run App Locally:**
  ```powershell
  .venv\Scripts\python.exe -m backend.main serve --config config.yaml --port 8765
  ```
- **Docker Build & Compose Check:**
  ```bash
  docker compose config
  docker build -t media-scraper:local .
  ```

### Out of Scope (Deferred to V2)
1. **General Movies & TV Series:** Handled by MoviePilot v3; `media-scraper` focuses solely on `bd`, `concerts`, and `mv`.
2. **Audio FLAC/WAV Tagging:** Handled by Navidrome + Feishin; bonus CD folders inside BD boxsets are explicitly skipped rather than ingested.
3. **Manga / Doujin Scraping:** Handled by Komga + Komf and LANraragi.
4. **Torrent Client Unpack / Repack Hooks:** V1 assumes files are already extracted/mounted on disk; qB/TR archive extraction is deferred.
5. **Multi-User Auth / RBAC:** V1 targets single-admin LAN/Tailscale usage behind reverse proxy or private network.
