# Spec: web-review-ui — V1

## Objective

Expose the orchestration engine through a lean FastAPI REST + SSE backend and a clean, responsive Vue 3 + Tailwind CSS review workbench, packaged together into a single lightweight Docker container (`<= 150 MiB` steady-state RAM) with Dockge and CasaOS (`x-casaos`) support. Success means users can run scans/syncs, inspect dry-run diffs, fix low-confidence or misplaced items in seconds, pick/grab video frames as MV posters, manage artist aliases, and monitor logs live from any desktop or mobile browser.

## Tech Stack

- **Backend API:** `fastapi`, `uvicorn[standard]`, `python-multipart`, `sse` via FastAPI `StreamingResponse`
- **Frontend SPA:** `vue@3` (`<script setup lang="ts">`), `typescript`, `vite`, `tailwindcss`, `pinia`, `vue-router`, `lucide-vue-next`
- **Packaging:** Multi-stage `Dockerfile` (`node:22-alpine` build stage → `python:3.12-slim` runtime + `ffmpeg` + `gosu`), `compose.yaml` with `PUID`/`PGID` and `x-casaos` metadata

## Commands

- **Backend API Tests:** `.venv\Scripts\python.exe -m pytest tests/integration/test_api.py -q`
- **Frontend Install & Dev:** `npm --prefix web install` && `npm --prefix web run dev`
- **Frontend Typecheck & Build:** `npm --prefix web run typecheck && npm --prefix web run build`
- **Serve Combined App:** `.venv\Scripts\python.exe -m backend.main serve --config config.yaml --port 8765`
- **Docker Validation:** `docker compose config`

## Project Structure

```text
backend/api/
├── __init__.py
├── app.py              # FastAPI factory, lifespan (DB init + scheduler), static SPA mount
├── deps.py             # Shared AppState / DB / Orchestrator dependencies
├── sse.py              # Async log & progress event broadcaster
└── routes/
    ├── health.py       # GET /api/health, GET /api/stats
    ├── items.py        # CRUD/filter/search/approve/ignore/grab-frame/upload-poster/batch
    ├── jobs.py         # Trigger scan/sync/import-nas, dry-run preview, SSE /events
    ├── rules.py        # Artist aliases & manual overrides CRUD
    └── settings.py     # Masked settings read/update, Jellyfin/TMDB/Proxy connectivity test
web/
├── package.json
├── tsconfig.json
├── vite.config.ts
└── src/
    ├── api/            # Typed fetch client + SSE wrapper
    ├── stores/         # Pinia stores (jobs, reviewQueue, settings)
    ├── views/
    │   ├── DashboardView.vue
    │   ├── ReviewWorkbenchView.vue
    │   ├── LibraryView.vue
    │   ├── RulesView.vue
    │   └── SettingsView.vue
    └── components/     # CandidatePicker, NfoEditorModal, FrameGrabberModal, LogConsole
Dockerfile
compose.yaml
config.example.yaml
```

## Interface & Domain Contract

### 1. REST & SSE Endpoints (`backend/api/`)
- `GET /api/health` → `{ "status": "ok", "version": "1.0.0", "ffmpeg_available": bool, "jellyfin_ok": bool | null }`
- `GET /api/stats` → counts by library (`bd`, `concerts`, `mv`) and status (`synced`, `needs_review`, `ignored`, `error`), `bad_nlink` audit summary, last job status.
- `GET /api/items?category=&status=&q=&review_reason=&page=1&page_size=50` → paginated items with parsed info, matched summary, and target paths.
- `GET /api/items/{id}` → full detail including `probe_info`, `candidates`, `override`, `nfo_preview`, `target_files`, and artwork preview URL (`/api/artwork/{key}`).
- `POST /api/items/{id}/search` (`{ query, category, provider?, bypass_cache? }`) → live multi-provider search returning ranked candidates.
- `POST /api/items/{id}/approve` (`ApprovePayload`: category, title, artists, year, premiered, album, genres, tags, tmdb_id, external_provider, external_id, version_tag, disc_number, lockdata, poster_source, frame_timestamp_sec, add_artist_aliases) → persists override + triggers single-item sync.
- `POST /api/items/{id}/ignore` → marks ignored and persists override.
- `POST /api/items/batch-approve` (`{ item_ids, min_confidence }`) → batch approves confident queue items.
- `POST /api/items/{id}/grab-frame` (`{ timestamp_sec? }`) → captures preview frame via `ffmpeg` and returns preview URL.
- `POST /api/items/{id}/upload-poster` (`multipart/form-data`, JPEG/PNG only, max `10 MiB`, Pillow-verified) → saves custom poster override.
- `GET /api/artwork/{key}` → serves cached/preview/target artwork safely inside `{data_dir}` or configured `link/` roots (prevents arbitrary filesystem read).
- `POST /api/jobs/scan`, `POST /api/jobs/sync` (`{ dry_run: bool, categories?: [...] }`), `POST /api/jobs/import-nas` (`{ cache_json_path?, dry_run: bool }`), `POST /api/webhooks/scan` (for qB/TR/MoviePilot).
- `GET /api/jobs/{id}/events` → `text/event-stream` SSE log stream with live progress and completion event.
- `GET/POST/DELETE /api/aliases`, `GET/DELETE /api/overrides`.
- `GET/PUT /api/settings` & `POST /api/settings/test` (`jellyfin` | `tmdb` | `proxy` | `llm`): secret fields (`api_key`, `tmdb_read_token`, etc.) are masked (`"***xxxx"`) on `GET` and preserved when unchanged on `PUT`.
- Static SPA serving: serves `web/dist` at `/` with `index.html` fallback for Vue Router history paths (non-`/api/*` only).

### 2. Frontend Views (`web/src/`)
- **Dashboard (`/`)**: Library totals (`BD原盘`, `演唱会`, `MV`), pending review badge, `bad_nlink == 0` PT safety badge, one-click `扫描`, `试跑预览 (Dry-Run)`, `立即同步入库`, and collapsible live SSE log console.
- **Review Workbench (`/review`)**: Filter chips (`全部待审`, `MV 疑似演唱会`, `低置信度`, `疑似重复`, `匹配失败`), split-pane layout:
  - Left list: items with parsed artist/title, file size, duration, reason tag.
  - Right inspector: source path + `ffprobe` codec/resolution/duration, category switcher (`bd` ↔ `concerts` ↔ `mv`), live online candidate search bar (TMDB / iTunes / MusicBrainz / VGMdb cards with cover preview & score badge), editable NFO fields (`title`, `artists`, `year`, `premiered`, `album`, `genres`, `tags`, `tmdbid`, `lockdata`), cover switcher (**上传 / 本地原图 / 在线封面 / FFmpeg 时间轴滑块即时抽帧预览**), and `确认并入库` / `忽略此项`.
- **Library (`/library`)**: Searchable table/card view of all `synced` items showing target path, NFO `<lockdata>` badge, and quick `重新刮削/编辑` action.
- **Rules & Aliases (`/rules`)**: Manage `artist_aliases` (e.g. `KAF → 花譜`) and inspect/delete saved `manual_overrides`.
- **Settings & NAS Migration (`/settings`)**: Configure drives, proxy (`http://127.0.0.1:20171`), TMDB/IMVDb/Jellyfin 12.4 tokens, optional LLM fallback toggle, one-click connectivity testers, and **NAS Legacy Migration Wizard** (import `mv_metadata_cache.json` + existing `/link/{bd,concerts,mv}` via inode matching).

### 3. Docker & CasaOS/Dockge Packaging (`Dockerfile`, `compose.yaml`)
- `Dockerfile`: builds `web/dist` on `node:22-alpine`, copies into `python:3.12-slim` with `ffmpeg` & `gosu`, entrypoint honors `PUID`/`PGID` (`0` or `1000`), runs `uvicorn backend.api.app:create_app --factory --host 0.0.0.0 --port 8765`.
- `compose.yaml`: mounts `/mnt:/mnt:rw` (preserving physical drive `/mnt/hc620` & `/mnt/hc6202` same-dev access), `/DATA/AppData/media-scraper:/data:rw`, optional `network_mode: host` or bridge + host proxy, `/api/health` healthcheck, and top-level `x-casaos` block (`port_map: "8765"`, `scheme: http`, `index: /`, `title: Media Scraper`) so CasaOS renders a bright clickable card.

## Code Style

- FastAPI routes stay thin (Pydantic request/response schemas delegating to `pipeline` services); Vue 3 components use strict TypeScript interfaces and `<script setup lang="ts">`.

```python
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status

from backend.api.deps import get_orchestrator
from backend.pipeline.engine import PipelineOrchestrator

router = APIRouter(prefix="/api/items", tags=["items"])


@router.post("/{item_id}/ignore")
async def ignore_media_item(
    item_id: int,
    orchestrator: PipelineOrchestrator = Depends(get_orchestrator),
) -> dict[str, object]:
    """Persist an ignore override for a media item and clean tracked target links."""
    updated = await orchestrator.ignore_item(item_id)
    if updated is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Item not found")
    return {"id": updated.id, "status": updated.status}
```

## Testing Strategy

- **Backend API tests (`tests/integration/test_api.py`):** FastAPI `TestClient` / `httpx.AsyncClient` verifying `/api/health`, `/api/stats`, paginated `/api/items`, live mocked `/api/items/{id}/search`, `/api/items/{id}/approve`, `/api/items/{id}/upload-poster` (rejecting non-image / oversized uploads), `/api/artwork/{key}` path-safety check, secret masking on `GET /api/settings`, and `/api/jobs/{id}/events` SSE stream.
- **Frontend verification:** `npm --prefix web run typecheck` and `npm --prefix web run build` producing clean `web/dist` with zero TypeScript errors.
- **Container config verification:** `docker compose config` validates `compose.yaml` (including `x-casaos` syntax compatibility).

## Boundaries

- **Always:** Mask all secret fields in API responses (`GET /api/settings`); validate uploaded posters via Pillow and enforce strict size limits; sanitize `/api/artwork` paths against allowlisted directories.
- **Ask first:** Exposing `media-scraper` beyond LAN/Tailscale or adding authentication/user management beyond single-admin V1.
- **Never:** Leak API keys or tokens in API JSON responses, SSE logs, or frontend bundles; allow arbitrary filesystem path reads/writes from query parameters; ship `.env` or personal `config.yaml` inside Docker build context (exclude via `.dockerignore`).

## Success Criteria

- Full backend API test suite passes and `npm --prefix web run typecheck && npm --prefix web run build` succeeds cleanly.
- FastAPI serves the built Vue 3 SPA directly on port `8765`, and `docker compose config` validates cleanly with `x-casaos` metadata.
- Steady-state container memory usage stays compact (`<= 150 MiB` idle target).

## Out of Scope (Deferred)

- Built-in video streaming player in the Web UI (frame grabber + metadata inspection cover V1 review needs; playback happens in Jellyfin).
- Multi-user login / OIDC / RBAC authentication (V1 assumes trusted LAN/Tailscale access).

## Open Questions

1. **默认 Web 端口**：`8765` 是否和您 NAS 上现有端口冲突？（目前确认 `8085` Komf、`3080` LANraragi、`25600` Komga、`9696` Prowlarr、`8000` PackBreaker、`8097` Jellyfin，均不冲突，可确认 `8765`）。
2. **已有凭据与 LLM 开关**：TMDB Read Token、Jellyfin API Key 是否已有现成可用（部署时填入 `config.yaml` 或 Web UI 设置页），以及 V1 是否默认先关闭 LLM 兜底解析（仅在 Web UI 按需开启）？
