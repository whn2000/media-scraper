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


def _pick_countries(text: str, script_class: str | None = None) -> list[str]:
    if script_class == "japanese":
        return ["JP", "US"]
    if script_class == "chinese":
        return ["CN", "HK", "TW"]
    if script_class == "korean":
        return ["KR", "JP", "US"]
    if _KANA_RE.search(text):
        return ["JP", "US"]
    if _HANGUL_RE.search(text):
        return ["KR", "US"]
    if _HAN_RE.search(text):
        return ["JP", "HK", "TW", "US"]
    return ["US", "JP"]


def _upgrade_artwork(url: str | None, size: str = "600x600bb") -> str | None:
    if not url:
        return None
    return url.replace("100x100bb", size)


class ITunesProvider:
    """Apple iTunes Search API async provider for Music Videos, songs, and Music albums."""

    name = "itunes"

    def __init__(self, client: ProviderHttpClient) -> None:
        self.client = client

    async def _lookup_album_durations(
        self,
        collection_id: str,
        country: str,
        *,
        bypass_cache: bool = False,
    ) -> list[float]:
        try:
            data = await self.client.get_json(
                self.name,
                _ITUNES_LOOKUP_URL,
                params={"id": collection_id, "country": country, "entity": "song", "limit": 120},
                cache_key=f"itunes:album:{country}:{collection_id}",
                bypass_cache=bypass_cache,
            )
        except Exception:
            return []
        durations: list[float] = []
        for row in (data or {}).get("results", []):
            if row.get("wrapperType") == "track" and row.get("kind") == "song":
                ms = row.get("trackTimeMillis")
                if isinstance(ms, (int, float)) and ms > 0:
                    durations.append(round(float(ms) / 1000.0, 2))
        return durations

    async def _search_music_albums(self, query: SearchQuery) -> list[MetadataCandidate]:
        term = query.query.strip()
        if not term:
            return []
        countries = _pick_countries(term, query.script_class)
        candidates: list[MetadataCandidate] = []
        seen: set[str] = set()

        for country in countries:
            country_hits: list[MetadataCandidate] = []
            try:
                data = await self.client.get_json(
                    self.name,
                    _ITUNES_SEARCH_URL,
                    params={"term": term, "entity": "album", "country": country, "limit": 10},
                    cache_key=f"itunes:{country}:album:{term.lower()}",
                    bypass_cache=query.bypass_cache,
                )
            except Exception:
                continue

            for row in (data or {}).get("results", []):
                cid = str(row.get("collectionId") or "")
                if not cid or cid in seen:
                    continue
                seen.add(cid)
                rel = (row.get("releaseDate") or "")[:10] or None
                yr = int(rel[:4]) if rel and rel[:4].isdigit() else None
                artist_name = (row.get("artistName") or "").strip()
                genre = (row.get("primaryGenreName") or "").strip()
                trk_cnt = row.get("trackCount")
                t_count = int(trk_cnt) if isinstance(trk_cnt, int) else 0
                country_hits.append(
                    MetadataCandidate(
                        provider=self.name,
                        external_id=cid,
                        title=(row.get("collectionName") or "").strip(),
                        artists=[artist_name] if artist_name else [],
                        album=(row.get("collectionName") or "").strip() or None,
                        year=yr,
                        premiered=rel,
                        genres=[genre] if genre else [],
                        poster_url=_upgrade_artwork(row.get("artworkUrl100"), "1200x1200bb"),
                        track_count=t_count,
                        label=(row.get("copyright") or None),
                        release_type=row.get("collectionType") or None,
                        raw_payload={**row, "_itunes_country": country},
                    )
                )

            if country_hits:
                to_hydrate = [
                    i
                    for i, c in enumerate(country_hits)
                    if query.track_count
                    and c.track_count is not None
                    and abs(c.track_count - query.track_count) <= 1
                ][:2]
                if not to_hydrate:
                    to_hydrate = [0]
                for idx in to_hydrate:
                    durs = await self._lookup_album_durations(
                        country_hits[idx].external_id,
                        country,
                        bypass_cache=query.bypass_cache,
                    )
                    if durs:
                        country_hits[idx] = country_hits[idx].model_copy(update={"track_durations": durs})
                candidates.extend(country_hits)
                break

        return candidates

    async def search(self, query: SearchQuery) -> list[MetadataCandidate]:
        if query.category == MediaCategory.MUSIC:
            return await self._search_music_albums(query)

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
        params: dict[str, str | int] = (
            {"id": external_id, "entity": "song", "limit": 120}
            if category == MediaCategory.MUSIC
            else {"id": external_id}
        )
        cache_key = (
            f"itunes:album_detail:{external_id}"
            if category == MediaCategory.MUSIC
            else f"itunes:lookup:{external_id}"
        )
        try:
            data = await self.client.get_json(
                self.name,
                _ITUNES_LOOKUP_URL,
                params=params,
                cache_key=cache_key,
            )
        except Exception:
            return None

        rows = (data or {}).get("results", [])
        if not rows:
            return None

        if category == MediaCategory.MUSIC:
            col = next((r for r in rows if r.get("wrapperType") == "collection"), rows[0])
            durs = [
                round(float(r["trackTimeMillis"]) / 1000.0, 2)
                for r in rows
                if r.get("wrapperType") == "track"
                and r.get("kind") == "song"
                and isinstance(r.get("trackTimeMillis"), (int, float))
                and r["trackTimeMillis"] > 0
            ]
            rel = (col.get("releaseDate") or "")[:10] or None
            yr = int(rel[:4]) if rel and rel[:4].isdigit() else None
            artist_name = (col.get("artistName") or "").strip()
            genre = (col.get("primaryGenreName") or "").strip()
            trk_cnt = col.get("trackCount")
            return MetadataRecord(
                provider=self.name,
                external_id=str(col.get("collectionId", external_id)),
                title=(col.get("collectionName") or "").strip(),
                artists=[artist_name] if artist_name else [],
                album=(col.get("collectionName") or "").strip() or None,
                year=yr,
                premiered=rel,
                genres=[genre] if genre else [],
                poster_url=_upgrade_artwork(col.get("artworkUrl100"), "1200x1200bb"),
                track_durations=durs,
                track_count=int(trk_cnt) if isinstance(trk_cnt, int) else len(durs),
                label=col.get("copyright") or None,
                release_type=col.get("collectionType") or None,
                raw_payload=col,
            )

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
