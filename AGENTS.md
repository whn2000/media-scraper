# AGENTS.md — `media-scraper` Project Guidelines

## 1. Specification Index
This project follows spec-driven development. Always check [`spec/capability-map.md`](spec/capability-map.md) first as the index of all six V1 module specifications (`spec/SPEC-*.md`) and their dependency order:
- `core-storage` → [`spec/SPEC-core-storage.md`](spec/SPEC-core-storage.md)
- `media-scanner` → [`spec/SPEC-media-scanner.md`](spec/SPEC-media-scanner.md)
- `metadata-providers` → [`spec/SPEC-metadata-providers.md`](spec/SPEC-metadata-providers.md)
- `nfo-artwork-jellyfin` → [`spec/SPEC-nfo-artwork-jellyfin.md`](spec/SPEC-nfo-artwork-jellyfin.md)
- `pipeline-orchestrator` → [`spec/SPEC-pipeline-orchestrator.md`](spec/SPEC-pipeline-orchestrator.md)
- `web-review-ui` → [`spec/SPEC-web-review-ui.md`](spec/SPEC-web-review-ui.md)

## 2. PT Seeding Safety Invariant (Never Violate)
- **Source media directories are strictly READ-ONLY**: `/mnt/hc620*/bd`, `/mnt/hc620*/media/live`, `/mnt/hc620*/mv` (and any configured source paths) must NEVER be modified, renamed, deleted, or written to (no `.nfo`, no artwork, no temp files in source dirs).
- **Physical-drive-aware hardlinks only**: Because NAS storage pools multiple Btrfs drives behind MergerFS (`/mnt/hc620` + `/mnt/hc6202` → `/mnt/storage`), every hardlink operation MUST check `os.stat(src).st_dev == os.stat(dst_dir).st_dev` before calling `os.link`, and assert `st_nlink >= 2` on all linked target media files afterward.
- **Never copy multi-GB media**: If source and destination reside on different filesystems/devices, raise `CrossDeviceLinkError` and fail fast — NEVER fall back to `shutil.copy2` or `shutil.move` on media files.
- **Safe orphan cleanup**: Only files explicitly recorded in `link_manifest` inside the configured target root may be unlinked, and only after verifying path containment and never touching source directories.

## 3. Jellyfin 12.4+ Invariants
- **API authentication**: Jellyfin 12.4 removed legacy `X-Emby-Token`. Always authenticate using `Authorization: MediaBrowser Token="<JELLYFIN_API_KEY>"`.
- **MV layout**: Every MV MUST be placed in its own dedicated single-video directory:
  `{drive}/link/mv/{PrimaryArtist} - {Title} [{Version}] ({Year})/{same_name}.{ext}` accompanied by `{same_name}.nfo` (`<musicvideo>` + `<lockdata>true</lockdata>`) and `{same_name}-poster.{jpg|png}`. Never flatten multiple MVs or share folders by artist in Jellyfin 12.4.
- **Concerts layout**: TMDB-matched concerts use `[tmdbid-{id}]` folders (`movie` library type); non-TMDB concerts/livestreams MUST generate `movie.nfo` with `<lockdata>true</lockdata>` to prevent TMDB misidentification.
- **BDMV boxsets**: Multi-disc BDMV releases MUST detect actual `BDMV/index.bdmv` disc roots, automatically skip audio-only bonus CD folders (e.g., `特典CD`, `CDs`, `Scans`, FLAC/CUE-only folders), and distinguish Disc 2+ with `{Title} - Disc {N} ({Year}) [tmdbid-{id}]/movie.nfo`.

## 4. Security Red Line
- NEVER commit `.env`, `config.yaml`, SQLite `*.db` files, API keys, passwords, cookies, or real NAS IP addresses/hostnames into code, tests, fixtures, docs, or Git commits. Use placeholders such as `<JELLYFIN_API_KEY>`, `<TMDB_API_TOKEN>`, `<OPENAI_API_KEY>`, and `http://127.0.0.1:20171`.

## 5. Verification Commands
- Backend lint & tests (Windows):
  - `.venv\Scripts\python.exe -m ruff check backend tests`
  - `.venv\Scripts\python.exe -m pytest -q`
- Backend lint & tests (Linux/Docker):
  - `.venv/bin/python -m ruff check backend tests`
  - `.venv/bin/python -m pytest -q`
- Frontend typecheck & build:
  - `npm --prefix web run typecheck`
  - `npm --prefix web run build`
