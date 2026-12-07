"""iTunes Search API provider with script-aware multi-region routing."""

from __future__ import annotations

import re

from backend.core.models import MediaCategory
from backend.providers.base import MetadataCandidate, MetadataRecord, SearchQuery
from backend.providers.http_client import ProviderHttpClient

_ITUNES_SEARCH_URL = "https://itunes.apple.com/search"
_ITUNES_LOOKUP_URL = "https://itunes.apple.com/lookup"

_KANA_RE = re.compile(r"[\u3040-\u30ff]")
_HAN_RE = re.compile(r"[\u4e00-\u9fff]")
_HANGUL_RE = re.compile(r"[\uac00-\ud7af]")


def _pick_countries(text: str) -> list[str]:
    if _KANA_RE.search(text):
        return ["JP", "US"]
    if _HANGUL_RE.search(text):
        return ["KR", "US"]
    if _HAN_RE.search(text):
        return ["JP", "HK", "TW", "US"]
    return ["US", "JP"]


def _upgrade_artwork(url: str | None) -> str | None:
    if not url:
        return None
    return url.replace("100x100bb", "600x600bb")


class ITunesProvider:
    """Apple iTunes Search API async provider for Music Videos and songs."""

    name = "itunes"

    def __init__(self, client: ProviderHttpClient) -> None:
        self.client = client

    async def search(self, query: SearchQuery) -> list[MetadataCandidate]:
        term = query.query.strip()
        if not term:
            return []

        countries = _pick_countries(term)
        candidates: list[MetadataCandidate] = []
        seen: set[str] = set()

        for country in countries:
            country_hits: list[MetadataCandidate] = []
            for entity in ("musicVideo", "song"):
                cache_key = f"itunes:{country}:{entity}:{term.lower()}"
                try:
                    data = await self.client.get_json(
                        self.name,
                        _ITUNES_SEARCH_URL,
                        params={"term": term, "entity": entity, "country": country, "limit": 8},
                        cache_key=cache_key,
                        bypass_cache=query.bypass_cache,
                    )
                except Exception:
                    continue

                for row in (data or {}).get("results", []):
                    tid = str(row.get("trackId") or "")
                    if not tid or tid in seen:
                        continue
                    seen.add(tid)
                    rel = (row.get("releaseDate") or "")[:10] or None
                    yr = int(rel[:4]) if rel and rel[:4].isdigit() else None
                    artist_name = (row.get("artistName") or "").strip()
                    genre = (row.get("primaryGenreName") or "").strip()
                    country_hits.append(
                        MetadataCandidate(
                            provider=self.name,
                            external_id=tid,
                            title=(row.get("trackName") or "").strip(),
                            artists=[artist_name] if artist_name else [],
                            album=row.get("collectionName") or None,
                            year=yr,
                            premiered=rel,
                            genres=[genre] if genre else [],
                            poster_url=_upgrade_artwork(row.get("artworkUrl100")),
                            raw_payload=row,
                        )
                    )
            candidates.extend(country_hits)
            if country_hits:
                break

        return candidates

    async def get_detail(self, external_id: str, category: MediaCategory) -> MetadataRecord | None:
        try:
            data = await self.client.get_json(
                self.name,
                _ITUNES_LOOKUP_URL,
                params={"id": external_id},
                cache_key=f"itunes:lookup:{external_id}",
            )
        except Exception:
            return None

        rows = (data or {}).get("results", [])
        if not rows:
            return None
        row = rows[0]
        rel = (row.get("releaseDate") or "")[:10] or None
        yr = int(rel[:4]) if rel and rel[:4].isdigit() else None
        artist_name = (row.get("artistName") or "").strip()
        genre = (row.get("primaryGenreName") or "").strip()
        return MetadataRecord(
            provider=self.name,
            external_id=str(row.get("trackId", external_id)),
            title=(row.get("trackName") or "").strip(),
            artists=[artist_name] if artist_name else [],
            album=row.get("collectionName") or None,
            year=yr,
            premiered=rel,
            genres=[genre] if genre else [],
            poster_url=_upgrade_artwork(row.get("artworkUrl100")),
            raw_payload=row,
        )
