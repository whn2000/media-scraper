"""MusicBrainz WS/2 and Cover Art Archive metadata provider."""

from __future__ import annotations

from backend.core.models import MediaCategory
from backend.providers.base import MetadataCandidate, MetadataRecord, SearchQuery
from backend.providers.http_client import ProviderHttpClient

_MB_BASE = "https://musicbrainz.org/ws/2"
_CAA_BASE = "https://coverartarchive.org/release"


def _build_mb_query(query: SearchQuery) -> str:
    if query.category == MediaCategory.MUSIC:
        if query.catalog_number:
            return f'catno:"{query.catalog_number}"'
        title = (query.title or query.album or "").strip()
        if query.artists and title:
            return f'release:"{title}" AND artist:"{query.artists[0]}"'
        if title:
            return f'release:"{title}"'
        return query.query.strip()
    if query.artists and query.title:
        return f'recording:"{query.title}" AND artist:"{query.artists[0]}"'
    return query.query.strip()


def _parse_mb_release_payload(rel: dict, fallback_id: str = "") -> dict:
    rid = str(rel.get("id") or fallback_id)
    artists = [ac["name"] for ac in rel.get("artist-credit") or [] if isinstance(ac, dict) and ac.get("name")]
    mb_artist_id = next(
        (
            str((ac.get("artist") or {}).get("id") or "")
            for ac in rel.get("artist-credit") or []
            if isinstance(ac, dict) and (ac.get("artist") or {}).get("id")
        ),
        None,
    )
    label_info = rel.get("label-info") or []
    catno = next(
        (
            str(li["catalog-number"]).strip()
            for li in label_info
            if isinstance(li, dict) and li.get("catalog-number")
        ),
        None,
    )
    label = next(
        (
            str((li.get("label") or {}).get("name") or "").strip()
            for li in label_info
            if isinstance(li, dict) and (li.get("label") or {}).get("name")
        ),
        None,
    )
    media = rel.get("media") or []
    durations: list[float] = []
    track_count = 0
    for disc in media:
        if not isinstance(disc, dict):
            continue
        tracks = disc.get("tracks") or []
        track_count += int(disc.get("track-count") or len(tracks) or 0)
        for trk in tracks:
            if isinstance(trk, dict) and isinstance(trk.get("length"), (int, float)) and trk["length"] > 0:
                durations.append(round(float(trk["length"]) / 1000.0, 2))
    if not track_count and rel.get("track-count"):
        track_count = int(rel["track-count"])
    rg = rel.get("release-group") or {}
    rel_date = rel.get("date") or rg.get("first-release-date") or None
    year = int(rel_date[:4]) if rel_date and len(rel_date) >= 4 and rel_date[:4].isdigit() else None
    raw_genres = list(rel.get("genres") or []) + list(rg.get("genres") or [])
    genres = list(
        dict.fromkeys(
            str(g.get("name") or "").strip() for g in raw_genres if isinstance(g, dict) and g.get("name")
        )
    )
    return {
        "external_id": rid,
        "title": (rel.get("title") or "").strip(),
        "artists": artists,
        "album": (rel.get("title") or "").strip() or None,
        "year": year,
        "premiered": rel_date if rel_date and len(rel_date) == 10 else None,
        "genres": genres,
        "catalog_number": catno,
        "label": label,
        "release_type": rg.get("primary-type") or None,
        "track_durations": durations,
        "track_count": track_count or len(durations),
        "mb_album_id": rid or None,
        "mb_release_group_id": str(rg.get("id") or "") or None,
        "mb_artist_id": mb_artist_id,
        "poster_url": f"{_CAA_BASE}/{rid}/front-500" if rid else None,
    }


class MusicBrainzProvider:
    """MusicBrainz WS/2 recording and release lookup with Cover Art Archive front cover support."""

    name = "musicbrainz"

    def __init__(self, client: ProviderHttpClient) -> None:
        self.client = client

    async def _search_music_releases(self, query: SearchQuery) -> list[MetadataCandidate]:
        mb_q = _build_mb_query(query)
        if not mb_q:
            return []
        try:
            data = await self.client.get_json(
                self.name,
                f"{_MB_BASE}/release/",
                params={"query": mb_q, "fmt": "json", "limit": 6},
                cache_key=f"mb:relsearch:{mb_q.lower()}",
                bypass_cache=query.bypass_cache,
            )
        except Exception:
            return []

        releases = (data or {}).get("releases") or []
        out: list[MetadataCandidate] = []
        for idx, rel in enumerate(releases):
            rid = rel.get("id")
            if not rid:
                continue
            detail = None
            if idx < 2:
                try:
                    detail = await self.client.get_json(
                        self.name,
                        f"{_MB_BASE}/release/{rid}",
                        params={
                            "fmt": "json",
                            "inc": "recordings+artist-credits+labels+release-groups+genres",
                        },
                        cache_key=f"mb:rel:{rid}",
                        bypass_cache=query.bypass_cache,
                    )
                except Exception:
                    detail = None
            parsed = _parse_mb_release_payload(detail or rel, fallback_id=rid)
            out.append(MetadataCandidate(provider=self.name, raw_payload=detail or rel, **parsed))
        return out

    async def search(self, query: SearchQuery) -> list[MetadataCandidate]:
        if query.category == MediaCategory.MUSIC:
            return await self._search_music_releases(query)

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
        if category == MediaCategory.MUSIC:
            try:
                rel = await self.client.get_json(
                    self.name,
                    f"{_MB_BASE}/release/{external_id}",
                    params={
                        "fmt": "json",
                        "inc": "recordings+artist-credits+labels+release-groups+genres",
                    },
                    cache_key=f"mb:rel:{external_id}",
                )
            except Exception:
                return None
            if not rel:
                return None
            parsed = _parse_mb_release_payload(rel, fallback_id=external_id)
            return MetadataRecord(provider=self.name, raw_payload=rel, **parsed)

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
