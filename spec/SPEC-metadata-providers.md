# Spec: metadata-providers — V1

## Objective

Provide pluggable, proxy-aware, rate-limited, and SQLite-cached online/local metadata providers for `bd`, `concerts`, and `mv`, paired with a deterministic confidence scoring and candidate aggregation engine. Success means reproducible offline-testable matching, zero redundant API bursts (via persistent `provider_cache`), accurate CJK + Latin token scoring, and cleanly ranked top-N candidates for both automatic approval and Web UI review.

## Tech Stack

- Python `3.12+`
- `core-storage` (`AppConfig`, `provider_cache` repository)
- `httpx[socks]` (async HTTP/HTTPS/SOCKS5 proxy client)
- `beautifulsoup4` + `lxml` (for VGMdb structured fallback parsing when JSON endpoints lack detail)
- `respx` + `pytest-asyncio` (deterministic HTTP mocking in tests)

## Commands

- **Unit Tests:** `.venv\Scripts\python.exe -m pytest tests/unit/test_providers.py tests/unit/test_aggregator.py -q`
- **Coverage Check:** `.venv\Scripts\python.exe -m pytest tests/unit/test_providers.py tests/unit/test_aggregator.py --cov=backend/providers --cov-report=term-missing`
- **Lint & Format:** `.venv\Scripts\python.exe -m ruff check backend/providers tests/unit && .venv\Scripts\python.exe -m ruff format --check backend/providers tests/unit`

## Project Structure

```text
backend/providers/
├── __init__.py
├── base.py            # BaseProvider Protocol, MetadataCandidate, MetadataRecord dataclasses
├── http_client.py     # Shared proxy-aware httpx client, per-provider rate limiters, retry & SQLite cache
├── tmdb.py            # TMDB v3 Movie search & detail (zh-CN/zh-HK/en-US/ja-JP)
├── itunes.py          # iTunes Search API (musicVideo -> song, multi-country routing, Hi-Res artwork)
├── musicbrainz.py     # MusicBrainz WS/2 recording/release + Cover Art Archive (<= 1 req/s)
├── vgmdb.py           # VGMdb album/video search & detail (JPOP/ACG/Kamitsubaki specialization)
├── imvdb.py           # Optional IMVDb Western MV director/year enrichment (if API key configured)
├── local_art.py       # Wraps discovered companion poster/fanart as top-priority artwork
└── aggregator.py      # Category priority routing, CJK/Latin NFKD scoring, candidate ranking
```

## Interface & Domain Contract

### 1. Unified Provider Protocol (`base.py`)
```python
class BaseProvider(Protocol):
    name: str
    async def search(self, query: SearchQuery) -> list[MetadataCandidate]: ...
    async def get_detail(self, external_id: str, category: MediaCategory) -> MetadataRecord | None: ...
```
- `MetadataCandidate`: `provider`, `external_id`, `title`, `original_title`, `artists`, `album`, `year`, `premiered`, `genres`, `poster_url`, `backdrop_url`, `overview`, `score`, `raw_payload`.
- `MetadataRecord`: enriched detail returned after selecting a candidate, including `tmdb_id`, `imdb_id`, `catalog_number`, `tags`, `artists`, `poster_url`, `backdrop_url`.

### 2. Shared HTTP, Proxy, Cache & Rate Limiter (`http_client.py`)
- Single `httpx.AsyncClient` honoring `config.proxy_url` (`http://` or `socks5://`), explicit `timeout=12.0s`.
- Per-provider token-bucket / min-interval limiter:
  - `tmdb`: `<= 4 req/s`
  - `itunes`: `<= 2 req/s`
  - `musicbrainz`: strictly `<= 1 req/s` with compliant `User-Agent: media-scraper/1.0`
  - `vgmdb`: `<= 1 req/s` with graceful `5s/12s` timeout fallback (never fails pipeline)
- Retry with exponential backoff + jitter (max 2 retries) on HTTP `429`, `502`, `503`, `504` or transient connect errors.
- Persistent `provider_cache`: keys `{provider}:{op}:{norm_query_or_id}`, default TTL `30` days (`provider_cache.expires_at`), respects `bypass_cache=True` when user triggers manual re-search.

### 3. Provider Adapters
- **`tmdb.py`**:
  - Supports Bearer `<TMDB_API_TOKEN>` (`tmdb_read_token`) or `api_key` query param (`<TMDB_API_KEY>`).
  - Searches `/3/search/movie` with `year` hint if available; fetches `/3/movie/{id}?append_to_response=external_ids,credits` in preferred language (`zh-CN` / `zh-HK`), falling back to `en-US` / `ja-JP` for missing title/overview; resolves full `image.tmdb.org/t/p/original/...` URLs.
- **`itunes.py`**:
  - Queries `https://itunes.apple.com/search` (`entity=musicVideo` first, then `entity=song`).
  - Script-aware multi-country routing: CJK/Kana queries try `JP` and `HK`/`TW`; Hangul tries `KR`; Latin defaults `US` (+ `JP` fallback).
  - Upgrades `artworkUrl100` → `600x600bb` (and verifies `1200x1200bb` fallback).
  - Rejects obvious false positives where neither title tokens nor artist tokens meet overlap rules.
- **`musicbrainz.py`**:
  - Queries `/ws/2/recording/?query=...&fmt=json` and `/ws/2/release/...` to fill release date, primary album, and Cover Art Archive front cover URL when iTunes lacks coverage.
- **`vgmdb.py`**:
  - Queries VGMdb search / `vgmdb.info` JSON or HTML pages for catalog numbers (e.g., `KTR-xxxx`), JPOP/ACG/Kamitsubaki concerts, and limited-edition BD releases.
- **`imvdb.py`**:
  - Activated only when `config.providers.imvdb_api_key` is set; enriches MV `directors` and `year`.
- **`local_art.py`**:
  - Wraps companion `poster_src` / `fanart_src` discovered by `media-scanner` so artwork resolution prefers zero-copy local hardlinks over network downloads.

### 4. Aggregator & Confidence Scoring (`aggregator.py`)
- **Provider routing by category**:
  - `bd`: `tmdb` → `vgmdb` (if catalog no. or anime/JPOP BD detected)
  - `concerts`: `tmdb` → `vgmdb` → `musicbrainz` (manual/locked NFO fallback always allowed)
  - `mv`: `itunes` → `musicbrainz` → `imvdb` (optional) → `vgmdb` (if JPOP/ACG)
- **Confidence formula (`0.0–1.0`)**:
  - Weighted combination of: title token overlap (NFKD ASCII + CJK n-gram similarity, ignoring parenthetical annotations like `(Live)`/`(字幕)`), artist token match (`artist_aliases` aware), and year proximity (`|y_cand - y_parsed| == 0` → bonus, `<= 1` → mild bonus, `>= 3` → heavy penalty).
  - Deduplicates candidates by `(provider, external_id)` and returns top 10 ranked candidates.

## Code Style

- Isolate HTTP parsing inside each provider module; convert all external payloads into typed Pydantic/dataclass objects at the adapter boundary; never leak raw API credentials in logs or exceptions.

```python
from __future__ import annotations

import unicodedata
import re


def normalize_tokens(text: str) -> set[str]:
    """Normalize Latin and CJK text into comparable search tokens."""
    cleaned = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", text)
    ascii_part = unicodedata.normalize("NFKD", cleaned).encode("ascii", "ignore").decode("ascii").lower()
    tokens = set(re.findall(r"[a-z0-9]+", ascii_part))
    cjk_chars = re.findall(r"[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]+", cleaned)
    for chunk in cjk_chars:
        tokens.add(chunk)
        for i in range(len(chunk) - 1):
            tokens.add(chunk[i : i + 2])
    return tokens
```

## Testing Strategy

- **Framework:** `pytest` + `pytest-asyncio` + `respx` (100% offline mocked HTTP tests; live network tests strictly excluded from default `pytest`).
- **Unit tests (`tests/unit/`):**
  - `test_providers.py`: TMDB v3 search/detail with `zh-CN` fallback, iTunes `musicVideo` → `song` fallback + `600x600bb` URL rewrite + country routing, MusicBrainz `<= 1 req/s` throttling & `User-Agent` header check, VGMdb timeout resilience, proxy configuration passed to `httpx`, SQLite `provider_cache` hit skipping HTTP on second call, retry on `429`.
  - `test_aggregator.py`: CJK + Latin confidence scoring (`Taylor Swift - I Knew You Were Trouble (2012)` vs unrelated remix), year mismatch penalty, candidate deduplication and ranking order.

## Boundaries

- **Always:** Route HTTP requests through `http_client.py` (proxy + cache + limiter); sanitize API tokens out of error logs; keep MusicBrainz `<= 1 req/s`.
- **Ask first:** Adding new external scraping providers or HTML scraping targets beyond VGMdb.
- **Never:** Hardcode API keys (`<TMDB_API_TOKEN>`, `<IMVDB_API_KEY>`) in code or test fixtures; hit real external APIs during default `pytest` runs; allow a single provider timeout to crash the whole scan/sync job.

## Success Criteria

- 100% of provider and aggregator tests run deterministically offline via `respx` in `< 3s`.
- Second identical query hits SQLite `provider_cache` with zero outbound HTTP calls.
- Scoring accurately separates true matches (`>= 0.85`) from false positives (`< 0.60`) across EN/ZH/JP/KO test cases.

## Out of Scope (Deferred)

- Authenticated site scrapers requiring browser cookies (e.g., Douban web scraping with captcha risk; use TMDB/VGMdb/iTunes/MusicBrainz in V1).
- Lyrics fetching (`.lrc`) — handled by Navidrome/Feishin.

## Open Questions

- None blocking V1; TMDB Bearer Token and optional IMVDb key can be configured via `config.yaml` or Web UI `/settings` at any time.
