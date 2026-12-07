# Spec: nfo-artwork-jellyfin — V1

## Objective

Render and parse Jellyfin 12.4-compliant directory layouts, `.nfo` XML metadata (`movie.nfo` and `<musicvideo>.nfo`), artwork assets (local companion hardlink, downloaded online artwork, and `ffmpeg` smart frame extraction), and trigger Jellyfin 12.4 library refreshes cleanly using `Authorization: MediaBrowser Token=...`.

## Tech Stack

- Python `3.12+`
- `core-storage` (`AppConfig`, `safe_hardlink`, `link_tree`)
- Standard-library `xml.etree.ElementTree`
- `pillow` (image verification & frame variance scoring)
- `httpx` (artwork download & Jellyfin 12.4 REST API client)
- System `ffmpeg` (`-ss ... -vframes 1` high-quality JPEG frame extraction)

## Commands

- **Unit Tests:** `.venv\Scripts\python.exe -m pytest tests/unit/test_layout.py tests/unit/test_nfo.py tests/unit/test_artwork.py tests/unit/test_jellyfin.py -q`
- **Coverage Check:** `.venv\Scripts\python.exe -m pytest tests/unit/test_layout.py tests/unit/test_nfo.py tests/unit/test_artwork.py tests/unit/test_jellyfin.py --cov=backend/output --cov-report=term-missing`
- **Lint & Format:** `.venv\Scripts\python.exe -m ruff check backend/output tests/unit && .venv\Scripts\python.exe -m ruff format --check backend/output tests/unit`

## Project Structure

```text
backend/output/
├── __init__.py
├── layout.py          # Jellyfin 12.4 target path builder & filename sanitizer (bd, concerts, mv)
├── nfo.py             # <movie> and <musicvideo> XML reader & idempotent writer
├── artwork.py         # Artwork priority pipeline (custom -> local hardlink -> online -> ffmpeg)
├── frame_grabber.py   # Multi-point ffmpeg sampler + Pillow non-black variance picker
└── jellyfin.py        # Jellyfin 12.4+ API client (MediaBrowser Token auth, library refresh)
```

## Interface & Domain Contract

### 1. Jellyfin 12.4 Directory & File Layout (`layout.py`)
Character sanitization replaces `[\\/:*?"<>|]+` with `_`, strips trailing dots/spaces, and guarantees unique target directory names (`(2)`, `(3)` suffix only on distinct non-merged collisions).
- **`bd`**:
  - Single Remux/ISO: `{drv}/link/bd/{Title} ({Year}) [tmdbid-{tmdb_id}]/{orig_filename}` (or `{Title} ({Year})/{orig_filename}` when no TMDB ID)
  - Single-disc BDMV: `{drv}/link/bd/{Title} ({Year}) [tmdbid-{tmdb_id}]/BDMV/...` (+ `CERTIFICATE/...`)
  - Multi-disc BDMV:
    - Disc 1 → `{drv}/link/bd/{Title} ({Year}) [tmdbid-{tmdb_id}]/BDMV/...`
    - Disc 2+ → `{drv}/link/bd/{Title} - Disc {N} ({Year}) [tmdbid-{tmdb_id}]/BDMV/...` + explicit `movie.nfo` (`<title>{Title}（Disc {N}）</title>`, `<tmdbid>`, `<uniqueid type="tmdb" default="true">`) so Jellyfin separates discs cleanly
- **`concerts`**:
  - TMDB-matched single file: `{drv}/link/concerts/{Title} ({Year}) [tmdbid-{tmdb_id}]/{Title} ({Year}) [tmdbid-{tmdb_id}].{ext}`
  - Multi-version TMDB concert (e.g. `1080p MKV` + `MP4`, or `本篇` + `定点视角`): `{folder}/{folder} - {version_label}.{ext}`
  - Multi-disc concert: `{folder}/{folder} - disc{N}.{ext}`
  - Non-TMDB concert/livestream: `{drv}/link/concerts/{Title}{ (Year)}/{same_name}.{ext}` + `movie.nfo` with `<lockdata>true</lockdata>` (plus optional `poster.{ext}`, `fanart.{ext}`)
- **`mv`**:
  - **Strict per-MV dedicated folder rule (verified against Jellyfin 12.4)**:
    - Folder: `{drv}/link/mv/{PrimaryArtist} - {Title}{ [Version]}{ (Year)}/`
    - Video: `{folder}/{folder_name}.{ext}` (hardlinked)
    - NFO: `{folder}/{folder_name}.nfo` (`<musicvideo>` + `<lockdata>true</lockdata>`)
    - Poster: `{folder}/{folder_name}-poster.{jpg|png}`

### 2. NFO Reader & Writer (`nfo.py`)
- Writes UTF-8 XML (`<?xml version="1.0" encoding="utf-8" standalone="yes"?>`) indented with 2 spaces; **idempotent** (compares full rendered XML string before writing; preserves file mtime if identical; `chmod 0o644`).
- `<movie>` tags supported: `title`, `originaltitle`, `year`, `premiered`, `plot`, `tmdbid`, `uniqueid` (`type="tmdb" default="true"`), `genre` (multiple), `tag` (multiple), `actor` (`<name>`, `<type>Artist</type>`), `lockdata`.
- `<musicvideo>` tags supported: `title`, `artist` (multiple), `album`, `year`, `premiered`, `genre` (multiple, fallback `Music Video`), `tag` (multiple, always includes `MV` + optional version tag), `director` (optional), `lockdata` (`true`).
- `parse_nfo(path: Path) -> NfoData`: parses existing `<movie>` or `<musicvideo>` XML safely (used by `nas_importer` and Web UI NFO editor).

### 3. Artwork Pipeline & Smart Frame Grabber (`artwork.py`, `frame_grabber.py`)
Priority order for resolving poster/fanart:
1. **User-uploaded / custom URL override** (stored in `{data_dir}/custom_art/...`)
2. **Local companion image** (`poster_src` / `fanart_src` in source dir): **hardlinked** directly (`safe_hardlink`) with zero extra disk usage
3. **Cached / online artwork URL** (`artworkUrl` / TMDB poster): downloaded via `http_client`, verified via Pillow (`Image.verify()`, `> 2048` bytes, valid JPEG/PNG), cached under `{data_dir}/poster_cache/`
4. **FFmpeg smart frame grabber (`frame_grabber.py`)**:
   - When `timestamp_sec` is specified by user in Web UI, captures exact timestamp;
   - Otherwise probes duration (`ffprobe`) and captures candidate frames at `[0.15, 0.30, 0.50, 0.65]` of duration (bounded to `>= 2s`), converts to RGB via Pillow, scores luminance & pixel standard deviation (`stddev`) to reject black/fade frames, saves highest-scoring JPEG (`quality=92`, max width `1280px`) to target `-poster.jpg` and returns preview thumbnail for Web UI.
   - BDMV disc without online poster can optionally fall back to largest `.m2ts` under `BDMV/STREAM/` for frame capture.

### 4. Jellyfin 12.4+ API Client (`jellyfin.py`)
- Strictly authenticates every request with header:
  `Authorization: MediaBrowser Token="<JELLYFIN_API_KEY>"` (NEVER `X-Emby-Token`).
- Methods:
  - `health_check() -> JellyfinStatus` (`GET /System/Info`, `GET /Health`)
  - `list_libraries() -> list[JellyfinLibrary]` (`GET /Library/VirtualFolders`)
  - `refresh_library(library_name: str) -> bool` (`POST /Items/{item_id}/Refresh?Recursive=true&MetadataRefreshMode=Default&ImageRefreshMode=Default`)
  - `notify_media_updated(paths: list[str]) -> bool` (`POST /Library/Media/Updated`)

## Code Style

- Keep XML generation declarative via helper functions and `ET.indent`; always enforce UTF-8 encoding and idempotent no-op writes when file bytes are unchanged.

```python
from __future__ import annotations

from pathlib import Path
import xml.etree.ElementTree as ET


def write_xml_if_changed(root: ET.Element, target: Path, *, dry_run: bool = False) -> bool:
    """Serialize an XML element with Jellyfin-standard indentation and write only on diff."""
    ET.indent(root, space="  ")
    rendered = '<?xml version="1.0" encoding="utf-8" standalone="yes"?>\n' + ET.tostring(
        root, encoding="unicode"
    ) + "\n"
    if target.exists() and target.read_text(encoding="utf-8") == rendered:
        return False
    if dry_run:
        return True
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
    target.write_text(rendered, encoding="utf-8")
    target.chmod(0o644)
    return True
```

## Testing Strategy

- **Framework:** `pytest`, `respx`, Pillow, and real `ffmpeg` (available in local PATH and Docker image).
- **Unit tests (`tests/unit/`):**
  - `test_layout.py`: verifies exact path outputs for BD Remux, BDMV Disc 1 & Disc 2, TMDB concert multi-version (`- 1080p MKV`, `- MP4`), multi-day concert (`- 本篇`, `- 定点视角`), multi-disc concert (`- disc1`, `- disc2`), and per-MV single-folder rule.
  - `test_nfo.py`: `<movie>` and `<musicvideo>` schema validation, XML round-trip via `parse_nfo()`, special character escaping (`&`, `「」`), `<lockdata>true</lockdata>` rules, and mtime preservation on idempotent rewrite.
  - `test_artwork.py`: priority fallback order, local companion hardlink (`st_nlink == 2`), Pillow validation rejecting corrupt/HTML 404 payloads, and **real `ffmpeg` integration test** generating a black-intro + color-bars test `.mp4` with `ffmpeg` and verifying `frame_grabber.py` skips the black frame and saves a valid JPEG poster.
  - `test_jellyfin.py`: `respx` assertions verifying `Authorization: MediaBrowser Token="..."` header (and absence of `X-Emby-Token`), library lookup by name (`BD原盘`, `演唱会`, `MV`), and refresh endpoint calls.

## Boundaries

- **Always:** Write NFO/artwork ONLY inside configured target `link/` directories; authenticate Jellyfin 12.4 with `Authorization: MediaBrowser Token=...`; validate images with Pillow before saving.
- **Ask first:** Changing target directory naming patterns after V1 libraries are populated (would trigger Jellyfin re-indexing).
- **Never:** Write `.nfo` or `-poster.jpg` into PT source directories; use legacy `X-Emby-Token`; overwrite user-customized artwork during automatic re-sync.

## Success Criteria

- Generated NFOs and folder structures pass all layout invariants matching NAS `/mnt/storage/link/{bd,concerts,mv}`.
- `frame_grabber.py` reliably rejects black intro frames and produces valid JPEG posters in real `ffmpeg` test runs.
- `jellyfin.py` tests assert zero occurrences of `X-Emby-Token`.

## Out of Scope (Deferred)

- Writing Jellyfin Trickplay / Bif thumbnail bundles or custom Web UI CSS skinning inside Jellyfin.
- Downloading animated GIF/video trailers (`theme.mp4`).

## Open Questions

- None blocking V1.
