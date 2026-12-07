"""VGMdb metadata provider for JPOP, ACG, and Kamitsubaki releases."""

from __future__ import annotations

import urllib.parse

from backend.core.models import MediaCategory
from backend.providers.base import MetadataCandidate, MetadataRecord, SearchQuery
from backend.providers.http_client import ProviderHttpClient

_VGMDB_BASE = "https://vgmdb.info"


def _year_from_rel(raw: str | None) -> int | None:
    if raw and len(raw) >= 4 and raw[:4].isdigit():
        return int(raw[:4])
    return None


class VGMdbProvider:
    """VGMdb album/video search and detail provider via vgmdb.info JSON API."""

    name = "vgmdb"

    def __init__(self, client: ProviderHttpClient) -> None:
        self.client = client

    async def search(self, query: SearchQuery) -> list[MetadataCandidate]:
        term = (query.catalog_number or query.title or query.query).strip()
        if not term:
            return []

        encoded = urllib.parse.quote(term)
        url = f"{_VGMDB_BASE}/search/albums/{encoded}"
        try:
            data = await self.client.get_json(
                self.name,
                url,
                params={"format": "json"},
                cache_key=f"vgmdb:search:{term.lower()}",
                bypass_cache=query.bypass_cache,
            )
        except Exception:
            return []

        albums = ((data or {}).get("results") or {}).get("albums") or []
        out: list[MetadataCandidate] = []
        for row in albums[:8]:
            link = str(row.get("link") or "")
            ext_id = link.split("/")[-1] if "/" in link else link
            if not ext_id:
                continue
            titles = row.get("titles") or {}
            title = (titles.get("ja") or titles.get("en") or titles.get("ja-latn") or "").strip()
            rel = row.get("release_date") or None
            out.append(
                MetadataCandidate(
                    provider=self.name,
                    external_id=ext_id,
                    title=title,
                    original_title=titles.get("ja"),
                    year=_year_from_rel(rel),
                    premiered=rel if rel and len(rel) == 10 else None,
                    catalog_number=row.get("catalog") or None,
                    raw_payload=row,
                )
            )
        return out

    async def get_detail(self, external_id: str, category: MediaCategory) -> MetadataRecord | None:
        try:
            data = await self.client.get_json(
                self.name,
                f"{_VGMDB_BASE}/album/{external_id}",
                params={"format": "json"},
                cache_key=f"vgmdb:album:{external_id}",
            )
        except Exception:
            return None

        if not data:
            return None
        titles = data.get("names") or {}
        title = (titles.get("ja") or titles.get("en") or data.get("name") or "").strip()
        performers = [
            p.get("names", {}).get("ja") or p.get("names", {}).get("en") for p in data.get("performers") or []
        ]
        artists = [a for a in performers if a]
        rel = data.get("release_date") or None
        return MetadataRecord(
            provider=self.name,
            external_id=external_id,
            title=title,
            original_title=titles.get("ja"),
            artists=artists,
            year=_year_from_rel(rel),
            premiered=rel if rel and len(rel) == 10 else None,
            genres=[data["category"]] if data.get("category") else [],
            catalog_number=data.get("catalog") or None,
            poster_url=data.get("picture_full") or data.get("picture_small"),
            raw_payload=data,
        )
