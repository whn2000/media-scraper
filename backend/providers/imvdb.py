"""Optional IMVDb provider for Western music video director and year enrichment."""

from __future__ import annotations

from backend.core.models import MediaCategory
from backend.providers.base import MetadataCandidate, MetadataRecord, SearchQuery
from backend.providers.http_client import ProviderHttpClient

_IMVDB_BASE = "https://imvdb.com/api/v1"


class IMVDbProvider:
    """IMVDb async search & video detail provider (active only when API key is configured)."""

    name = "imvdb"

    def __init__(self, client: ProviderHttpClient, *, api_key: str = "") -> None:
        self.client = client
        self.api_key = api_key.strip()

    @property
    def enabled(self) -> bool:
        return bool(self.api_key)

    async def search(self, query: SearchQuery) -> list[MetadataCandidate]:
        if not self.enabled or not query.query.strip():
            return []

        headers = {"IMVDB-APP-KEY": self.api_key}
        try:
            data = await self.client.get_json(
                self.name,
                f"{_IMVDB_BASE}/search/videos",
                params={"q": query.query.strip()},
                headers=headers,
                cache_key=f"imvdb:search:{query.query.strip().lower()}",
                bypass_cache=query.bypass_cache,
            )
        except Exception:
            return []

        out: list[MetadataCandidate] = []
        for row in (data or {}).get("results", [])[:8]:
            vid_id = row.get("id")
            if not vid_id:
                continue
            artists = [a["name"] for a in row.get("artists") or [] if a.get("name")]
            directors = [d["entity_name"] for d in row.get("directors") or [] if d.get("entity_name")]
            image_obj = row.get("image") or {}
            poster = image_obj.get("o") or image_obj.get("l") or image_obj.get("b")
            out.append(
                MetadataCandidate(
                    provider=self.name,
                    external_id=str(vid_id),
                    title=(row.get("song_title") or "").strip(),
                    artists=artists,
                    year=row.get("year") if isinstance(row.get("year"), int) else None,
                    poster_url=poster,
                    raw_payload={**row, "directors": directors},
                )
            )
        return out

    async def get_detail(self, external_id: str, category: MediaCategory) -> MetadataRecord | None:
        if not self.enabled:
            return None
        try:
            row = await self.client.get_json(
                self.name,
                f"{_IMVDB_BASE}/video/{external_id}",
                headers={"IMVDB-APP-KEY": self.api_key},
                cache_key=f"imvdb:video:{external_id}",
            )
        except Exception:
            return None

        if not row:
            return None
        artists = [a["name"] for a in row.get("artists") or [] if a.get("name")]
        directors = [d["entity_name"] for d in row.get("directors") or [] if d.get("entity_name")]
        image_obj = row.get("image") or {}
        return MetadataRecord(
            provider=self.name,
            external_id=str(row.get("id", external_id)),
            title=(row.get("song_title") or "").strip(),
            artists=artists,
            year=row.get("year") if isinstance(row.get("year"), int) else None,
            directors=directors,
            poster_url=image_obj.get("o") or image_obj.get("l"),
            raw_payload=row,
        )
