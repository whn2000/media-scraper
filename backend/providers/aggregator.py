"""Multi-provider aggregation, CJK/Latin token normalization, and confidence scoring."""

from __future__ import annotations

import asyncio
import re
import unicodedata
from difflib import SequenceMatcher

from backend.core.config import AppConfig
from backend.core.db import Database
from backend.core.models import MediaCategory
from backend.providers.base import BaseProvider, MetadataCandidate, MetadataRecord, SearchQuery
from backend.providers.http_client import ProviderHttpClient
from backend.providers.imvdb import IMVDbProvider
from backend.providers.itunes import ITunesProvider
from backend.providers.music_taxonomy import normalize_music_artist, strip_bilingual_parens
from backend.providers.musicbrainz import MusicBrainzProvider
from backend.providers.netease import NetEaseProvider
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


def _norm_catno(text: str | None) -> str:
    return re.sub(r"[\s\-_/]+", "", (text or "").strip().lower())


def _music_text_sim(a: str, b: str) -> float:
    a_clean = strip_bilingual_parens(a).strip().lower()
    b_clean = strip_bilingual_parens(b).strip().lower()
    if not a_clean or not b_clean:
        return 0.0
    if a_clean == b_clean:
        return 1.0
    ta = normalize_tokens(a_clean)
    tb = normalize_tokens(b_clean)
    tok_sim = 0.0
    if ta and tb:
        inter = len(ta & tb)
        tok_sim = 0.70 * (inter / len(ta)) + 0.30 * (inter / len(ta | tb))
    seq_sim = SequenceMatcher(None, a_clean, b_clean).ratio()
    return max(tok_sim, seq_sim)


def _duration_match_ratio(local_durs: list[float], remote_durs: list[float], tol_sec: float = 3.5) -> float:
    if not local_durs or not remote_durs:
        return 0.0
    used = [False] * len(remote_durs)
    matched = 0
    for ld in local_durs:
        best_idx = -1
        best_diff = tol_sec + 1.0
        for j, rd in enumerate(remote_durs):
            if used[j]:
                continue
            diff = abs(ld - rd)
            if diff <= tol_sec and diff < best_diff:
                best_diff = diff
                best_idx = j
        if best_idx >= 0:
            used[best_idx] = True
            matched += 1
    return matched / len(local_durs)


def score_music_candidate(
    query: SearchQuery,
    candidate: MetadataCandidate,
    aliases: dict[str, str] | None = None,
) -> float:
    """Confidence score (0.0-0.99) for music albums combining duration fingerprint, catno, and text."""
    alias_map = aliases or {}
    q_title = _apply_aliases_to_text(query.title or query.query, alias_map)
    c_titles = [_apply_aliases_to_text(candidate.title, alias_map)]
    if candidate.album and candidate.album != candidate.title:
        c_titles.append(_apply_aliases_to_text(candidate.album, alias_map))
    if candidate.original_title:
        c_titles.append(_apply_aliases_to_text(candidate.original_title, alias_map))
    alb_sim = max((_music_text_sim(q_title, ct) for ct in c_titles if ct), default=0.0)
    score = 0.26 * alb_sim

    if query.artists:
        q_norm = [normalize_music_artist(strip_bilingual_parens(a))[0] for a in query.artists]
        qa = _normalize_artist_set(q_norm + query.artists, alias_map)
        if candidate.artists:
            c_norm = [normalize_music_artist(strip_bilingual_parens(a))[0] for a in candidate.artists]
            if candidate.artist_zh_hint:
                c_norm.append(candidate.artist_zh_hint)
            ca = _normalize_artist_set(c_norm + candidate.artists, alias_map)
            if qa & ca:
                score += 0.16 * min(1.0, len(qa & ca) / max(1, len(qa)))
            else:
                seq = max(
                    (_music_text_sim(qa_s, ca_s) for qa_s in q_norm for ca_s in c_norm),
                    default=0.0,
                )
                score += 0.16 * seq if seq >= 0.7 else -0.20
        else:
            score += 0.06
    else:
        score += 0.08

    if query.track_count and candidate.track_count:
        diff = abs(query.track_count - candidate.track_count)
        if diff == 0:
            score += 0.22
        elif diff == 1:
            score += 0.06
        else:
            score -= min(0.24, 0.12 + 0.02 * diff)

    if query.track_durations and candidate.track_durations:
        dur_ratio = _duration_match_ratio(query.track_durations, candidate.track_durations)
        if dur_ratio > 0:
            score += 0.30 * dur_ratio
        else:
            score -= 0.08

    q_cat = _norm_catno(query.catalog_number)
    c_cat = _norm_catno(candidate.catalog_number)
    if q_cat and c_cat and q_cat == c_cat:
        score += 0.25

    if query.year is not None and candidate.year is not None:
        ydiff = abs(query.year - candidate.year)
        if ydiff == 0:
            score += 0.07
        elif ydiff == 1:
            score += 0.04
        elif ydiff >= 10:
            score -= 0.08
        elif ydiff >= 3:
            score -= 0.04

    return round(max(0.0, min(score, 0.99)), 4)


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
            "netease": NetEaseProvider(self.client),
            "vgmdb": VGMdbProvider(self.client),
            "imvdb": IMVDbProvider(self.client, api_key=config.providers.imvdb_api_key),
        }

    async def aclose(self) -> None:
        if self._owns_client:
            await self.client.aclose()

    def _provider_chain(self, category: MediaCategory, query: SearchQuery) -> list[str]:
        if category == MediaCategory.MUSIC:
            chain = ["itunes", "netease", "musicbrainz"]
            if (
                _CJK_RE.search(query.query)
                or query.catalog_number
                or query.script_class in {"japanese", "chinese"}
            ):
                chain.append("vgmdb")
            return chain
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
                scorer = score_music_candidate if query.category == MediaCategory.MUSIC else score_candidate
                scored = cand.model_copy(update={"score": scorer(query, cand, alias_map)})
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
