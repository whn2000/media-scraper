# Spec: media-scanner — V1

## Objective

Automatically discover media assets across `bd`, `concerts`, and `mv` source trees across physical drives, detect complex structures (single Remux/ISO, single/multi-disc BDMV while skipping bonus audio CDs, multi-version concerts, multi-day bundles with sibling artwork, MV companion posters), probe technical video metadata (`ffprobe`), clean noisy PT filenames into structured entities via rules + alias normalization + optional LLM fallback, and flag suspected cross-category or duplicate files for review.

## Tech Stack

- Python `3.12+`
- `core-storage` (`AppConfig`, `artist_aliases`, `provider_cache`)
- System `ffprobe` via `asyncio.create_subprocess_exec` / `subprocess.run`
- `httpx` (only when `llm.enabled=True` and rule confidence falls below threshold)

## Commands

- **Unit Tests:** `.venv\Scripts\python.exe -m pytest tests/unit/test_discovery.py tests/unit/test_parser.py tests/unit/test_classifier.py -q`
- **Coverage Check:** `.venv\Scripts\python.exe -m pytest tests/unit/test_discovery.py tests/unit/test_parser.py tests/unit/test_classifier.py --cov=backend/scanner --cov-report=term-missing`
- **Lint & Format:** `.venv\Scripts\python.exe -m ruff check backend/scanner tests/unit && .venv\Scripts\python.exe -m ruff format --check backend/scanner tests/unit`

## Project Structure

```text
backend/scanner/
├── __init__.py
├── discovery.py     # Drive-aware source tree scanner, multi-version/multi-day grouping, companion art lookup
├── bdmv.py          # BDMV/BDISO detector, multi-disc scanner, bonus audio CD exclusion
├── probe.py         # ffprobe JSON metadata extractor + size/mtime cache
├── parser.py        # PT filename normalizer, artist/title/year/version/catalog extractor
├── llm_parser.py    # Optional OpenAI-compatible & Gemini fallback parser (cached)
└── classifier.py    # Cross-category detector (concert in MV) & duplicate detector
```

## Interface & Domain Contract

### 1. Discovery & BDMV Structure (`discovery.py`, `bdmv.py`)
Supported video extensions: `{".mkv", ".mp4", ".m2ts", ".ts", ".flv", ".webm", ".avi", ".mov", ".iso"}`.
- **`bd` scanner**:
  - Single `.mkv` / `.iso` / video files at root or inside a release directory → `DiscoveredUnit(category="bd", disc_role="single", ...)`
  - Single-disc BDMV folder containing `BDMV/index.bdmv` → `disc_role="bdmv"` (tracks `bdmv_root` and preserves `CERTIFICATE/` sibling if present)
  - Multi-disc boxsets (e.g. `[BDMV][260909][Cosmic Princess Kaguya][特装限定版]/Disc 1/.../BDMV`, `Disc 2/.../BDMV`, `Disc 3/...特典CD`) → discovers each valid `BDMV/index.bdmv` disc root in order (`disc_number=1, 2, ...`), **automatically skips** directories whose contents are audio-only (`特典CD`, `CD`, `CDs`, `Scans`, `Booklet`, or directories with `.flac/.wav/.mp3/.cue/.log` and no `BDMV/index.bdmv` or video files).
- **`concerts` scanner**:
  - Root single files (`.mp4`, `.mkv`, `.ts`, `.flv`, `.webm`) → individual `DiscoveredUnit`
  - Subfolders:
    - Multi-disc concert folder (contains `Disc 1`/`Disc 2`, `CD1`/`CD2`, `D1`/`D2` video files) → grouped `DiscoveredUnit` with `disc_files`
    - Multi-day concert bundle (e.g., `DAY-1「...」` and `DAY-2「...」` inside one parent folder, with main + `Fixed-angle 定点` files and sibling `イラスト/` artwork directory) → splits into per-day `DiscoveredUnit`s attaching matched `poster_src` and `fanart_src`
    - Multi-version concert files sharing one event title (e.g. `MKV` + `MP4`, or `本篇` + `定点视角`) → preserves `version_label` so output groups cleanly under one Jellyfin movie folder
- **`mv` scanner**:
  - Walks `{drv}/mv` recursively while ignoring noise-only directories (e.g. `1` or empty temp folders).
  - Companion poster matching (`find_mv_poster`): searches ONLY inside a dedicated MV subfolder (never the shared `{drv}/mv` root) for `.jpg/.jpeg/.png`. When multiple images exist in one folder, matches video keywords (`live`/`awards`/`vma` vs `outtakes`/`花絮` vs default studio MV cover).

### 2. Media Probing (`probe.py`)
- `probe_media(path: Path, cache_repo) -> ProbeInfo | None`: runs `ffprobe -v quiet -print_format json -show_format -show_streams` with `timeout=10s`.
- Extracts `duration_sec`, `width`, `height`, `video_codec`, `audio_codec`, `hdr_type` (`DV` / `HDR10` / `SDR`), cached by `(file_size, mtime_ns)` in memory/SQLite. If `ffprobe` is missing or errors on `.iso`/BDMV, returns `None` gracefully (or probes largest `.m2ts` under `BDMV/STREAM` when available).

### 3. Rule-Based PT Parser (`parser.py`)
`parse_media(unit: DiscoveredUnit, aliases: dict[str, str]) -> ParsedMedia`
- Normalizes fullwidth characters/spaces, strips release-group suffixes (`-CMCT`, `-CMCTV`, `-Fermata`, `-KRUPPE`, `-ZooeyDes`, `-Wiki`, `-CHD`, `-HDSky`, etc.), quality/codec tokens (`2160p`, `1080p`, `1080i`, `720p`, `4K`, `HDR10`, `DV`, `HEVC`, `H264`, `H.265`, `x264`, `10bit`, `BluRay`, `Blu-ray`, `Remux`, `WEBRip`, `WEB-DL`, `HDTV`, `DVDRip`, `NF`, `FLAC`, `LPCM`, `DTS-HD`, `DTS`, `AAC`, `AC3`, `DDP5.1`), archive prefixes (`[BiliBili Archive]`, `recovered_from_*`), and YouTube IDs (`-djh1PZnZ3AE` when 11 chars at end).
- Extracts:
  - Dates (`YYYY-MM-DD`, `YYYYMMDD`, `YYMMDD` like `240114` → `2024`) and years (`(19|20)\d{2}`), cross-checking parent folder name (e.g., folder has actual `2013` when file lacks year or has encode date)
  - Chinese bracket annotations `[泰勒·斯威夫特-烦 烦 烦]Taylor Swift - I Knew You Were Trouble` → recovers artist/title cleanly even when English name follows bracketed Chinese hint
  - Multi-artists split on `+`, `&`, `feat.`, `ft.` (with word-boundary safety so `ft` inside `Swift` is never split) and mapped through `artist_aliases`
  - Version labels (`1080p`, `720p`, `4K`, `Live`, `Outtakes #1`, `American Idiot Cast`, `本篇`, `定点视角`, `特装限定版`)
  - `clean_query` (strips `(Live)`, `(字幕版)`, etc. for metadata search) + deterministic `confidence: float` (`0.0–1.0`) + `parse_reasons: list[str]`.

### 4. Optional LLM Fallback (`llm_parser.py`)
- Only invoked if `config.llm.enabled is True` AND `parsed.confidence < 0.70` (or `artists == ["Unknown Artist"]`).
- Sends filename + parent folder + duration to OpenAI-compatible (`/chat/completions` JSON mode) or Gemini API (`generateContent` with JSON schema), validates response with Pydantic (`LLMParseResult`), and caches by normalized `(source_rel_path, parent_name)` in `provider_cache`.
- Never blocks or crashes the pipeline on LLM timeout/error — logs warning and proceeds with rule-based output (`needs_review`).

### 5. Cross-Category & Duplicate Classifier (`classifier.py`)
- **Suspected concert in MV**: Flags any `mv` item if `duration_sec >= config.thresholds.concert_duration_min_sec` (default `1080`s / 18 min) OR filename/path matches full-concert signals (`ONE-MAN LIVE`, `In Concert`, `TOUR`, `Live at`, `Live on the`, `演唱会`, `/live/`). Sets `review_reason = "suspected_concert_in_mv"` and routes to `needs_review` (never auto-links into `mv` silently).
- **Duplicate detection**: Computes normalized key `(tuple(a.lower() for a in artists), clean_title.lower(), version_tag.lower())`. Exact binary/size duplicates or multi-file conflicts are flagged with `review_reason = "possible_duplicate"` for human confirmation (distinct resolution versions like `[1080p]` vs `[720p]` or `[4K]` are NOT collapsed as duplicates).

## Code Style

- Keep regex token tables centralized in module constants; never hardcode per-filename override dictionaries inside `parser.py` (user overrides belong exclusively in `manual_overrides` / `artist_aliases`).

```python
from __future__ import annotations

import re

_ARTIST_SPLIT_RE = re.compile(
    r"\s*(?:\+|&|\bfeat\.?(?:\b|\s)|(?<=[\s.])ft\.?(?:\b|\s))\s*",
    re.IGNORECASE,
)


def split_and_normalize_artists(raw: str, aliases: dict[str, str]) -> list[str]:
    """Split multi-artist strings safely and map each to its canonical alias."""
    parts = [p.strip() for p in _ARTIST_SPLIT_RE.split(raw) if p.strip()]
    normalized: list[str] = []
    for part in parts:
        canonical = aliases.get(part, aliases.get(part.lower(), part))
        if canonical and canonical not in normalized:
            normalized.append(canonical)
    return normalized or ["Unknown Artist"]
```

## Testing Strategy

- **Framework:** `pytest` using synthetic directory trees on `tmp_path` and a fixture dataset (`tests/fixtures/pt_filenames.json`) containing `>= 30` realistic PT/NAS cases:
  - BD: Remux (`A.Chinese.Ghost.Story.1987...`), single BDMV (`ONCE_UPON_A_TIME_IN_CHINA_IV_CC-KRUPPE`), multi-disc BDMV + skipped audio CD (`[BDMV][260909][Cosmic Princess Kaguya][特装限定版]`)
  - Concerts: Kamitsubaki (`花譜1st`, `不可解弐Q1/Q2/Q3`, `240114 KAIKA`, `现象1/2/2(再)/4`), Yorushika BluRay, 中島みゆき `歌会 VOL.1` multi-disc, `Isekaijoucho 2DAYS LIVE` + `イラスト/` art, `Justin Bieber Coachella`, `Taylor Swift Live on the Seine`
  - MVs: CMCT/CMCTV (`21 Gun-Green Day...`, `[Taylor.Swiftft.&.Ed.Sheeran...]`, `[少女时代-Genie.MV.GOMTV]`, `Jane Zhang - Hua Xin Live`, `[向梦想出发]...20190801...`, `Taylor Swift - Shake It Off` + Outtakes multi-poster folder)
- Assertions verify `>= 90%` rule-only extraction accuracy across the 30+ fixture cases, 100% skip of bonus audio CDs, 100% flagging of `suspected_concert_in_mv`, and mocked LLM fallback caching (`respx`).

## Boundaries

- **Always:** Validate every parsed structure with Pydantic; handle malformed filenames and missing `ffprobe` without crashing; respect `artist_aliases` from SQLite.
- **Ask first:** Changing `concert_duration_min_sec` auto-flag threshold or adding new LLM provider SDK dependencies beyond `httpx`.
- **Never:** Hardcode specific user filenames into `parser.py`; modify or touch any file in source directories; run uncached LLM calls on high-confidence rule matches.

## Success Criteria

- `bdmv.py` discovers Disc 1 and Disc 2 BDMV roots while skipping Disc 3 audio `特典CD` cleanly.
- `parser.py` achieves `>= 90%` accuracy across the `30+` PT filename fixture suite with `llm.enabled=False`.
- `classifier.py` catches all concerts misplaced in `mv/` and preserves distinct resolution variants (`1080p` vs `720p` / `4K`).

## Out of Scope (Deferred)

- Audio acoustic fingerprinting (Chromaprint/AcoustID) for completely untitled video clips.
- Parsing inside unextracted `.rar`/`.zip` archives or `.iso` UDF internals (BDISO is linked as `.iso`).

## Open Questions

- Should `parser.py` treat `240114` (6-digit `YYMMDD`) prefixes in live recordings as `2024-01-14` by default when `YY <= current_year_two_digits + 1`? (Spec assumes **yes**, fallback to generic title if month `>12` or day `>31`).
