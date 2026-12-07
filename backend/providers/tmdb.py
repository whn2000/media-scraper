"""TMDB v3 API provider for BD原盘 and 演唱会."""

from __future__ import annotations

from typing import Any

from backend.core.models import MediaCategory
from backend.providers.base import MetadataCandidate, MetadataRecord, SearchQuery
from backend.providers.http_client import ProviderHttpClient

_TMDB_API_BASE = "https://api.themoviedb.org/3"
_TMDB_IMG_BASE = "https://image.tmdb.org/t/p/original"


def _full_img(path: str | None) -> str | None:
    if not path:
        return None
    if path.startswith("http"):
        return path
    return f"{_TMDB_IMG_BASE}{path}"


def _year_from_date(raw: str | None) -> int | None:
    if raw and len(raw) >= 4 and raw[:4].isdigit():
        return int(raw[:4])
    return None


class TMDBProvider:
    """The Movie Database (TMDB) v3 async search and movie detail provider."""

    name = "tmdb"

    def __init__(
        self,
        client: ProviderHttpClient,
        *,
        read_token: str = "",
        api_key: str = "",
        languages: list[str] | None = None,
    ) -> None:
        self.client = client
        self.read_token = read_token.strip()
        self.api_key = api_key.strip()
        self.languages = languages or ["zh-CN", "zh-HK", "en-US", "ja-JP"]

    @property
    def enabled(self) -> bool:
        return bool(self.read_token or self.api_key)

    def _auth_params_headers(self) -> tuple[dict[str, Any], dict[str, str]]:
        params: dict[str, Any] = {}
        headers: dict[str, str] = {}
        if self.read_token:
            headers["Authorization"] = f"Bearer {self.read_token}"
        elif self.api_key:
            params["api_key"] = self.api_key
        return params, headers

    async def search(self, query: SearchQuery) -> list[MetadataCandidate]:
        if not self.enabled or not query.query.strip():
            return []

        lang = (query.languages or self.languages)[0]
        params, headers = self._auth_params_headers()
        search_text = query.title.strip() or query.query.strip()
        params.update({"query": search_text, "language": lang, "include_adult": "false"})
        if query.year:
            params["year"] = str(query.year)

        cache_key = f"tmdb:search:{lang}:{search_text.lower()}:{query.year or ''}"
        try:
            data = await self.client.get_json(
                self.name,
                f"{_TMDB_API_BASE}/search/movie",
                params=params,
                headers=headers,
                cache_key=cache_key,
                bypass_cache=query.bypass_cache,
            )
        except Exception:
            return []

        out: list[MetadataCandidate] = []
        for row in (data or {}).get("results", [])[:10]:
            rel_date = row.get("release_date") or None
            out.append(
                MetadataCandidate(
                    provider=self.name,
                    external_id=str(row["id"]),
                    title=row.get("title") or row.get("original_title") or "",
                    original_title=row.get("original_title"),
                    year=_year_from_date(rel_date),
                    premiered=rel_date,
                    overview=row.get("overview") or None,
                    poster_url=_full_img(row.get("poster_path")),
                    backdrop_url=_full_img(row.get("backdrop_path")),
                    raw_payload=row,
                )
            )
        return out

    async def get_detail(self, external_id: str, category: MediaCategory) -> MetadataRecord | None:
        if not self.enabled:
            return None

        primary_lang = self.languages[0] if self.languages else "zh-CN"
        params, headers = self._auth_params_headers()
        params.update({"language": primary_lang, "append_to_response": "external_ids,credits"})
        try:
            data = await self.client.get_json(
                self.name,
                f"{_TMDB_API_BASE}/movie/{external_id}",
                params=params,
                headers=headers,
                cache_key=f"tmdb:detail:{external_id}:{primary_lang}",
            )
        except Exception:
            return None

        if not data:
            return None

        overview = (data.get("overview") or "").strip()
        title = (data.get("title") or data.get("original_title") or "").strip()
        if not overview and len(self.languages) > 1:
            for fb_lang in self.languages[1:]:
                fb_params, fb_headers = self._auth_params_headers()
                fb_params["language"] = fb_lang
                try:
                    fb = await self.client.get_json(
                        self.name,
                        f"{_TMDB_API_BASE}/movie/{external_id}",
                        params=fb_params,
                        headers=fb_headers,
                        cache_key=f"tmdb:detail:{external_id}:{fb_lang}",
                    )
                except Exception:
                    continue
                if fb and (fb.get("overview") or "").strip():
                    overview = fb["overview"].strip()
                    if not title and fb.get("title"):
                        title = fb["title"].strip()
                    break

        rel_date = data.get("release_date") or None
        genres = [g["name"] for g in data.get("genres") or [] if g.get("name")]
        cast = [c["name"] for c in (data.get("credits") or {}).get("cast", [])[:5] if c.get("name")]
        imdb_id = (data.get("external_ids") or {}).get("imdb_id")
        return MetadataRecord(
            provider=self.name,
            external_id=str(data["id"]),
            title=title,
            original_title=data.get("original_title"),
            artists=cast if category == MediaCategory.CONCERTS else [],
            year=_year_from_date(rel_date),
            premiered=rel_date,
            genres=genres,
            tmdb_id=str(data["id"]),
            imdb_id=imdb_id,
            poster_url=_full_img(data.get("poster_path")),
            backdrop_url=_full_img(data.get("backdrop_path")),
            overview=overview or None,
            raw_payload=data,
        )
