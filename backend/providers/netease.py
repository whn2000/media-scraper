"""NetEase Cloud Music album search & detail adapter with track duration fingerprints."""

from __future__ import annotations

import datetime
from typing import Any

from backend.core.models import MediaCategory
from backend.providers.base import MetadataCandidate, MetadataRecord, SearchQuery
from backend.providers.http_client import ProviderHttpClient
from backend.providers.music_taxonomy import map_music_genre

_NETEASE_SEARCH_URL = "https://music.163.com/api/search/get/web"
_NETEASE_ALBUM_URL = "https://music.163.com/api/album/{aid}"
_NETEASE_HEADERS = {"Referer": "https://music.163.com/"}


def _contains_cjk_han(text: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in text)


def _extract_zh_alias(artist_obj: dict[str, Any]) -> str | None:
    for item in list(artist_obj.get("alias") or []) + list(artist_obj.get("transNames") or []):
        s = str(item or "").strip()
        if s and _contains_cjk_han(s):
            return s
    return None


def is_valid_netease_payload(data: Any) -> bool:
    """Return True if a NetEase API JSON response is a non-abroad dict."""
    return isinstance(data, dict) and not data.get("abroad")


def is_valid_netease_result(data: Any) -> bool:
    """Return True if a NetEase search JSON response has a dict `result` (not abroad hex)."""
    return is_valid_netease_payload(data) and isinstance(data.get("result"), dict)


class NetEaseProvider:
    """Async adapter for NetEase Cloud Music album metadata, durations, and covers."""

    name = "netease"

    def __init__(self, client: ProviderHttpClient) -> None:
        self.client = client

    async def search(self, query: SearchQuery) -> list[MetadataCandidate]:
        term = query.query.strip()
        if not term:
            return []

        try:
            data = await self.client.get_json(
                self.name,
                _NETEASE_SEARCH_URL,
                params={"s": term, "type": "10", "limit": "6"},
                headers=_NETEASE_HEADERS,
                cache_key=f"netease:album_search:{term.lower()}",
                bypass_cache=query.bypass_cache,
                cache_validator=is_valid_netease_result,
            )
        except Exception:
            return []

        if not is_valid_netease_result(data):
            return []
        albums = data["result"].get("albums") or []
        out: list[MetadataCandidate] = []
        local_cnt = query.track_count or len(query.track_durations)

        for idx, alb in enumerate(albums):
            if not isinstance(alb, dict):
                continue
            aid = alb.get("id")
            if not aid:
                continue
            aid_str = str(aid)
            c_alb = str(alb.get("name") or "").strip()
            artist_obj = alb.get("artist") or {}
            c_art = str(artist_obj.get("name") or "").strip()
            c_cnt = int(alb.get("size") or 0)
            pub_ms = int(alb.get("publishTime") or 0)
            c_date = None
            c_year = None
            if pub_ms > 0:
                dt = datetime.datetime.fromtimestamp(pub_ms / 1000.0, tz=datetime.UTC)
                c_date = dt.strftime("%Y-%m-%d")
                c_year = dt.year

            label = str(alb.get("company") or "").strip() or None
            durations: list[float] = []
            # Fetch detail durations for top matches or matching track counts
            if idx < 2 or (local_cnt > 0 and abs(c_cnt - local_cnt) <= 1):
                detail = await self._fetch_album_payload(aid_str, bypass_cache=query.bypass_cache)
                if detail:
                    songs = detail.get("songs") or []
                    durations = [
                        round(float(s.get("duration") or 0) / 1000.0, 3) for s in songs if s.get("duration")
                    ]
                    label = str(detail.get("company") or "").strip() or label

            sub_type = str(alb.get("subType") or "").lower()
            rel_type = (
                "single" if "single" in sub_type or c_cnt == 1 else ("ep" if "ep" in sub_type else "album")
            )

            out.append(
                MetadataCandidate(
                    provider=self.name,
                    external_id=aid_str,
                    title=c_alb,
                    artists=[c_art] if c_art else [],
                    album=c_alb,
                    year=c_year,
                    premiered=c_date,
                    genres=map_music_genre(str(alb.get("type") or "")),
                    poster_url=(alb.get("picUrl") or None),
                    track_durations=durations,
                    track_count=c_cnt or len(durations),
                    label=label,
                    release_type=rel_type,
                    artist_zh_hint=_extract_zh_alias(artist_obj),
                    raw_payload=alb,
                )
            )
        return out

    async def _fetch_album_payload(
        self,
        album_id: str,
        *,
        bypass_cache: bool = False,
    ) -> dict[str, Any] | None:
        try:
            data = await self.client.get_json(
                self.name,
                _NETEASE_ALBUM_URL.format(aid=album_id),
                headers=_NETEASE_HEADERS,
                cache_key=f"netease:album:{album_id}",
                bypass_cache=bypass_cache,
                cache_validator=is_valid_netease_payload,
            )
        except Exception:
            return None
        if not is_valid_netease_payload(data):
            return None
        alb = data.get("album")
        return alb if isinstance(alb, dict) else None

    async def get_detail(self, external_id: str, category: MediaCategory) -> MetadataRecord | None:
        alb = await self._fetch_album_payload(external_id)
        if not alb:
            return None
        artist_obj = alb.get("artist") or {}
        c_art = str(artist_obj.get("name") or "").strip()
        c_alb = str(alb.get("name") or "").strip()
        pub_ms = int(alb.get("publishTime") or 0)
        c_date = None
        c_year = None
        if pub_ms > 0:
            dt = datetime.datetime.fromtimestamp(pub_ms / 1000.0, tz=datetime.UTC)
            c_date = dt.strftime("%Y-%m-%d")
            c_year = dt.year
        songs = alb.get("songs") or []
        durations = [round(float(s.get("duration") or 0) / 1000.0, 3) for s in songs if s.get("duration")]
        return MetadataRecord(
            provider=self.name,
            external_id=str(alb.get("id", external_id)),
            title=c_alb,
            artists=[c_art] if c_art else [],
            album=c_alb,
            year=c_year,
            premiered=c_date,
            poster_url=alb.get("picUrl") or None,
            track_durations=durations,
            track_count=int(alb.get("size") or len(durations)),
            label=str(alb.get("company") or "").strip() or None,
            artist_zh_hint=_extract_zh_alias(artist_obj),
            raw_payload=alb,
        )
