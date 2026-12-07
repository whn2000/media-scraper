"""Multi-provider aggregation, CJK/Latin token normalization, and confidence scoring."""

from __future__ import annotations

import asyncio
import re
import unicodedata

from backend.core.config import AppConfig
from backend.core.db import Database
from backend.core.models import MediaCategory
from backend.providers.base import BaseProvider, MetadataCandidate, MetadataRecord, SearchQuery
from backend.providers.http_client import ProviderHttpClient
from backend.providers.imvdb import IMVDbProvider
from backend.providers.itunes import ITunesProvider
from backend.providers.musicbrainz import MusicBrainzProvider
from backend.providers.tmdb import TMDBProvider
from backend.providers.vgmdb import VGMdbProvider

_CJK_RE = re.compile(r"[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]+")


def normalize_tokens(text: str) -> set[str]:
    """Normalize Latin (NFKD ASCII) and CJK text into comparable tokens."""
    cleaned = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", text)
    ascii_part = unicodedata.normalize("NFKD", cleaned).encode("ascii", "ignore").decode("ascii").lower()
    tokens = set(re.findall(r"[a-z0-9]+", ascii_part))
    for chunk in _CJK_RE.findall(cleaned):
        tokens.add(chunk)
        for i in range(len(chunk) - 1):
            tokens.add(chunk[i : i + 2])
    return tokens


def _apply_aliases_to_text(text: str, aliases: dict[str, str]) -> str:
    if not aliases or not text:
        return text
    out = text
    for alias in sorted(aliases, key=len, reverse=True):
        if len(alias) < 2:
            continue
        pattern = re.compile(
            rf"(?<![A-Za-z0-9]){re.escape(alias)}(?![A-Za-z0-9])" if alias.isascii() else re.escape(alias),
            re.IGNORECASE,
        )
        if pattern.search(out):
            out = pattern.sub(aliases[alias], out)
    return out


def _normalize_artist_set(artists: list[str], aliases: dict[str, str]) -> set[str]:
    lower_map = {k.lower(): v for k, v in aliases.items()}
    tokens: set[str] = set()
    for a in artists:
        canon = aliases.get(a, lower_map.get(a.lower(), a))
        tokens |= normalize_tokens(canon)
    return tokens


def score_candidate(
    query: SearchQuery,
    candidate: MetadataCandidate,
    aliases: dict[str, str] | None = None,
) -> float:
    """Compute confidence score (0.0-0.99) combining title, artist, and year proximity."""
    alias_map = aliases or {}
    q_title = _apply_aliases_to_text(query.title or query.query, alias_map)
    qt = normalize_tokens(q_title)
    ct = normalize_tokens(_apply_aliases_to_text(candidate.title, alias_map))
    if candidate.original_title:
        ct |= normalize_tokens(_apply_aliases_to_text(candidate.original_title, alias_map))

    if not qt or not ct:
        title_sim = 0.0
    elif qt == ct:
        title_sim = 1.0
    else:
        inter = len(qt & ct)
        overlap = inter / len(qt)
        jaccard = inter / len(qt | ct)
        title_sim = 0.70 * overlap + 0.30 * jaccard

    if query.artists:
        qa = _normalize_artist_set(query.artists, alias_map)
        if candidate.artists:
            ca = _normalize_artist_set(candidate.artists, alias_map)
            if not qa or not ca:
                artist_sim = 0.5
            elif qa & ca:
                artist_sim = len(qa & ca) / len(qa)
            else:
                artist_sim = -0.35
        else:
            # e.g. TMDB search results carry artist inside title
            artist_sim = 1.0 if (qa and qa <= ct) else 0.5
    else:
        artist_sim = 0.85

    if query.year is not None and candidate.year is not None:
        diff = abs(query.year - candidate.year)
        if diff == 0:
            year_adj = 0.15
        elif diff == 1:
            year_adj = 0.08
        elif diff >= 3:
            year_adj = -0.20
        else:
            year_adj = 0.0
    else:
        year_adj = 0.05

    if query.catalog_number and candidate.catalog_number:
        if query.catalog_number.lower() == candidate.catalog_number.lower():
            year_adj += 0.15

    raw = 0.60 * title_sim + 0.25 * artist_sim + year_adj
    return round(max(0.0, min(raw, 0.99)), 4)


class MetadataAggregator:
    """Category-aware multi-provider search orchestrator and ranker."""

    def __init__(
        self,
        config: AppConfig,
        db: Database,
        client: ProviderHttpClient | None = None,
    ) -> None:
        self.config = config
        self.db = db
        self._owns_client = client is None
        self.client = client or ProviderHttpClient(
            db=db,
            proxy_url=config.proxy_url,
            cache_ttl_days=config.providers.cache_ttl_days,
        )
        self.providers: dict[str, BaseProvider] = {
            "tmdb": TMDBProvider(
                self.client,
                read_token=config.providers.tmdb_read_token,
                api_key=config.providers.tmdb_api_key,
                languages=config.providers.tmdb_languages,
            ),
            "itunes": ITunesProvider(self.client),
            "musicbrainz": MusicBrainzProvider(self.client),
            "vgmdb": VGMdbProvider(self.client),
            "imvdb": IMVDbProvider(self.client, api_key=config.providers.imvdb_api_key),
        }

    async def aclose(self) -> None:
        if self._owns_client:
            await self.client.aclose()

    def _provider_chain(self, category: MediaCategory, query: SearchQuery) -> list[str]:
        if category == MediaCategory.BD:
            return ["tmdb", "vgmdb"] if query.catalog_number else ["tmdb"]
        if category == MediaCategory.CONCERTS:
            return ["tmdb", "vgmdb", "musicbrainz"]
        chain = ["itunes", "musicbrainz"]
        if self.config.providers.imvdb_api_key:
            chain.append("imvdb")
        if _CJK_RE.search(query.query) or query.catalog_number:
            chain.append("vgmdb")
        return chain

    async def search_candidates(
        self,
        query: SearchQuery,
        *,
        provider_filter: str | None = None,
        aliases: dict[str, str] | None = None,
        limit: int = 10,
    ) -> list[MetadataCandidate]:
        """Query category-appropriate providers concurrently, score, deduplicate, and rank."""
        alias_map = self.db.get_alias_map() if aliases is None else aliases
        if provider_filter and provider_filter in self.providers:
            names = [provider_filter]
        else:
            names = self._provider_chain(query.category, query)

        results = await asyncio.gather(
            *(self.providers[name].search(query) for name in names),
            return_exceptions=True,
        )

        merged: list[MetadataCandidate] = []
        seen: set[tuple[str, str]] = set()
        for res in results:
            if isinstance(res, Exception):
                continue
            for cand in res:
                key = (cand.provider, cand.external_id)
                if key in seen:
                    continue
                seen.add(key)
                scored = cand.model_copy(update={"score": score_candidate(query, cand, alias_map)})
                merged.append(scored)

        merged.sort(key=lambda c: c.score, reverse=True)
        return merged[:limit]

    async def fetch_detail(
        self,
        provider: str,
        external_id: str,
        category: MediaCategory,
    ) -> MetadataRecord | None:
        """Fetch full detail record for a chosen provider candidate."""
        impl = self.providers.get(provider)
        if impl is None:
            return None
        return await impl.get_detail(external_id, category)
