"""MusicBrainz WS/2 and Cover Art Archive metadata provider."""

from __future__ import annotations

from backend.core.models import MediaCategory
from backend.providers.base import MetadataCandidate, MetadataRecord, SearchQuery
from backend.providers.http_client import ProviderHttpClient

_MB_BASE = "https://musicbrainz.org/ws/2"
_CAA_BASE = "https://coverartarchive.org/release"


def _build_mb_query(query: SearchQuery) -> str:
    if query.artists and query.title:
        return f'recording:"{query.title}" AND artist:"{query.artists[0]}"'
    return query.query.strip()


class MusicBrainzProvider:
    """MusicBrainz WS/2 recording lookup with Cover Art Archive front cover support."""

    name = "musicbrainz"

    def __init__(self, client: ProviderHttpClient) -> None:
        self.client = client

    async def search(self, query: SearchQuery) -> list[MetadataCandidate]:
        mb_q = _build_mb_query(query)
        if not mb_q:
            return []

        try:
            data = await self.client.get_json(
                self.name,
                f"{_MB_BASE}/recording/",
                params={"query": mb_q, "fmt": "json", "limit": 6},
                cache_key=f"mb:rec:{mb_q.lower()}",
                bypass_cache=query.bypass_cache,
            )
        except Exception:
            return []

        out: list[MetadataCandidate] = []
        for rec in (data or {}).get("recordings", []):
            rid = rec.get("id")
            if not rid:
                continue
            artists = [
                ac["name"] for ac in rec.get("artist-credit") or [] if isinstance(ac, dict) and ac.get("name")
            ]
            releases = rec.get("releases") or []
            album = releases[0].get("title") if releases else None
            rel_id = releases[0].get("id") if releases else None
            rel_date = rec.get("first-release-date") or (releases[0].get("date") if releases else None)
            year = int(rel_date[:4]) if rel_date and len(rel_date) >= 4 and rel_date[:4].isdigit() else None
            poster = f"{_CAA_BASE}/{rel_id}/front-500" if rel_id else None
            out.append(
                MetadataCandidate(
                    provider=self.name,
                    external_id=rid,
                    title=(rec.get("title") or "").strip(),
                    artists=artists,
                    album=album,
                    year=year,
                    premiered=rel_date if rel_date and len(rel_date) == 10 else None,
                    poster_url=poster,
                    raw_payload=rec,
                )
            )
        return out

    async def get_detail(self, external_id: str, category: MediaCategory) -> MetadataRecord | None:
        try:
            rec = await self.client.get_json(
                self.name,
                f"{_MB_BASE}/recording/{external_id}",
                params={"fmt": "json", "inc": "artists+releases"},
                cache_key=f"mb:detail:{external_id}",
            )
        except Exception:
            return None

        if not rec:
            return None
        artists = [
            ac["name"] for ac in rec.get("artist-credit") or [] if isinstance(ac, dict) and ac.get("name")
        ]
        releases = rec.get("releases") or []
        album = releases[0].get("title") if releases else None
        rel_id = releases[0].get("id") if releases else None
        rel_date = rec.get("first-release-date") or (releases[0].get("date") if releases else None)
        year = int(rel_date[:4]) if rel_date and len(rel_date) >= 4 and rel_date[:4].isdigit() else None
        return MetadataRecord(
            provider=self.name,
            external_id=str(rec.get("id", external_id)),
            title=(rec.get("title") or "").strip(),
            artists=artists,
            album=album,
            year=year,
            premiered=rel_date if rel_date and len(rel_date) == 10 else None,
            poster_url=f"{_CAA_BASE}/{rel_id}/front-500" if rel_id else None,
            raw_payload=rec,
        )
