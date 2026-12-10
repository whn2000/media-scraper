"""Canonical MusicBrainz artist resolver and local portrait (`artist.jpg`) fetcher."""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
import shutil
import urllib.parse
import uuid
import weakref
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from backend.core.db import Database
from backend.core.models import MusicArtistRecord
from backend.output.music_tags import validate_and_resize_cover
from backend.providers.http_client import ProviderHttpClient
from backend.providers.music_taxonomy import (
    CURATED_MUSIC_ARTISTS,
    clean_artist_name,
    format_bilingual_artist,
    is_generic_placeholder_artist,
    is_va_artist,
    normalize_artist_key,
    normalize_music_artist,
    strip_bilingual_parens,
)
from backend.providers.netease import (
    _NETEASE_HEADERS,
    _NETEASE_SEARCH_URL,
    is_valid_netease_result,
)

_LOOP_SCOPED_LOCKS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, asyncio.Lock]] = (
    weakref.WeakKeyDictionary()
)


@asynccontextmanager
async def _scoped_artist_lock(scope: str, key: str):
    if not key:
        yield
        return
    loop = asyncio.get_running_loop()
    bucket = _LOOP_SCOPED_LOCKS.setdefault(loop, {})
    lock_key = f"{scope}:{key}"
    lock = bucket.setdefault(lock_key, asyncio.Lock())
    async with lock:
        yield


_MB_ARTIST_SEARCH = "https://musicbrainz.org/ws/2/artist/"
_MB_ARTIST_BASE = "https://musicbrainz.org/ws/2/artist"
_DEEZER_ARTIST_SEARCH = "https://api.deezer.com/search/artist"
_WIKIDATA_ENTITY_URL = "https://www.wikidata.org/wiki/Special:EntityData/{qid}.json"
_COMMONS_FILEPATH_URL = "https://commons.wikimedia.org/wiki/Special:FilePath/{fname}"
_NETEASE_DEFAULT_AVATAR_TOKEN = "5639395138885805"
_DEEZER_PLACEHOLDER_URL_TOKENS = ("/images/artist//", "d41d8cd98f00b204e9800998ecf8427e")
_DEEZER_PLACEHOLDER_MD5S = frozenset(
    {
        "c4a2b274f85b68c8fae53a358a845b1a",
        "39c3b43e7dbf07ff09e502223b7c5e85",
    }
)
_BLACKHOLE_MBIDS = frozenset(
    {
        "89ad4ac3-39f7-470e-963a-56509c546377",  # Various Artists
        "ed49c7b4-e1dc-472e-8299-97f99de5cd8a",  # VA / 群星 alias trap
        "125ec42a-7229-4250-afc5-e057484327fe",  # [unknown]
        "eec63d3c-3b81-4ad4-b1e4-7c147d4d2b61",  # [no artist]
        "f731ccc4-e22a-43af-a747-64213329e088",  # [anonymous]
        "9be7f096-97ec-4615-8957-8d40b5dcbc41",  # [traditional]
        "314e1c25-dde7-4e4d-b2f4-0a7b9f7c56dc",  # [dialogue]
    }
)


class ResolvedMusicArtist(BaseModel):
    """Unified music artist identity preventing cross-provider catalog splits."""

    canonical_key: str
    canonical_name: str
    display_name: str
    sort_name: str
    zh_name: str = ""
    is_chinese: bool = False
    mb_artist_id: str | None = None
    aliases: list[str] = Field(default_factory=list)


def _is_chinese_name(text: str) -> bool:
    has_han = bool(re.search(r"[\u4e00-\u9fff]", text))
    has_kana = bool(re.search(r"[\u3040-\u30ff]", text))
    return has_han and not has_kana


def _record_to_resolved(rec: MusicArtistRecord, *, bilingual: bool, zh_hint: str = "") -> ResolvedMusicArtist:
    chosen_zh = rec.zh_name or zh_hint
    display = (
        format_bilingual_artist(rec.canonical_name, chosen_zh, is_chinese=rec.is_chinese)
        if bilingual
        else rec.canonical_name
    )
    return ResolvedMusicArtist(
        canonical_key=rec.canonical_key,
        canonical_name=rec.canonical_name,
        display_name=display,
        sort_name=rec.sort_name or rec.canonical_name,
        zh_name=chosen_zh,
        is_chinese=rec.is_chinese,
        mb_artist_id=rec.mb_artist_id,
        aliases=list(rec.aliases_json),
    )


def _extract_mb_zh_and_aliases(mb_artist: dict[str, Any]) -> tuple[str, list[str]]:
    aliases_out: list[str] = []
    for base_field in ("name", "sort-name"):
        val = str(mb_artist.get(base_field) or "").strip()
        if val and not is_generic_placeholder_artist(val) and val not in aliases_out:
            aliases_out.append(val)
    zh_candidates: list[tuple[int, str]] = []
    for row in mb_artist.get("aliases") or []:
        if not isinstance(row, dict):
            continue
        aname = str(row.get("name") or "").strip()
        if not aname or is_generic_placeholder_artist(aname):
            continue
        if aname not in aliases_out:
            aliases_out.append(aname)
        loc = str(row.get("locale") or "").strip().lower()
        if not loc.startswith("zh"):
            continue
        # Reject purely numeric/ASCII memes (e.g. "145") that lack any CJK Hanzi
        if not re.search(r"[\u4e00-\u9fff]", aname):
            continue
        atype = str(row.get("type") or "").strip().lower()
        if atype == "legal name":
            rank = 2
        elif loc in {"zh_hans", "zh-hans", "zh_cn", "zh-cn", "zh_sg", "zh-sg", "zh"}:
            rank = 0
        else:
            rank = 1
        zh_candidates.append((rank, aname))
    zh_cand = min(zh_candidates, key=lambda item: item[0])[1] if zh_candidates else ""
    return (zh_cand, aliases_out)


async def resolve_music_artist(
    name: str,
    *,
    db: Database | None = None,
    http_client: ProviderHttpClient | None = None,
    user_aliases: dict[str, str] | None = None,
    mb_artist_id_hint: str | None = None,
    zh_hint: str = "",
    bilingual: bool = True,
    allow_online: bool = True,
) -> ResolvedMusicArtist:
    """Resolve an artist string or alias to a canonical MBID-backed ResolvedMusicArtist."""
    raw = clean_artist_name(name)
    if not raw or is_va_artist(raw):
        return ResolvedMusicArtist(
            canonical_key="various artists",
            canonical_name="Various Artists",
            display_name="Various Artists",
            sort_name="Various Artists",
            is_chinese=False,
        )
    if is_generic_placeholder_artist(raw):
        return ResolvedMusicArtist(
            canonical_key=normalize_artist_key(raw) or "unknown",
            canonical_name=raw,
            display_name=raw,
            sort_name=raw,
            is_chinese=_is_chinese_name(raw),
        )
    if mb_artist_id_hint and mb_artist_id_hint.strip() in _BLACKHOLE_MBIDS:
        mb_artist_id_hint = None

    mapped_name = raw
    if user_aliases:
        norm_aliases = {normalize_artist_key(k): v for k, v in user_aliases.items()}
        hit_alias = norm_aliases.get(normalize_artist_key(raw))
        if hit_alias:
            mapped_name = strip_bilingual_parens(hit_alias)

    lookup_key = normalize_artist_key(mapped_name)
    async with _scoped_artist_lock("resolve", mb_artist_id_hint or lookup_key):
        curated = CURATED_MUSIC_ARTISTS.get(lookup_key)
        if curated is not None:
            canon_base, sort_base, is_cn_base, curated_zh = curated
            eff_zh = curated_zh or zh_hint
        else:
            canon_base = mapped_name
            sort_base = mapped_name
            is_cn_base = _is_chinese_name(mapped_name)
            eff_zh = zh_hint

        # 1. Database cache lookup (by MBID hint first, then alias/canonical match)
        existing: MusicArtistRecord | None = None
        if db is not None:
            if mb_artist_id_hint:
                existing = db.get_music_artist_by_mbid(mb_artist_id_hint)
            if existing is None:
                existing = db.find_music_artist_by_alias(mapped_name)
            if existing is None and raw != mapped_name:
                existing = db.find_music_artist_by_alias(raw)
            if existing is None and curated is not None:
                for curated_alias, curated_entry in CURATED_MUSIC_ARTISTS.items():
                    if curated_entry[0] == canon_base:
                        existing = db.find_music_artist_by_alias(curated_alias)
                        if existing is not None:
                            break
            if existing is not None:
                curated_drift = bool(
                    curated is not None
                    and (
                        existing.canonical_name != canon_base
                        or existing.sort_name != sort_base
                        or existing.is_chinese != is_cn_base
                    )
                )
                # Update DB if curated canonical changed, or new MBID/zh_hint/alias arrived
                needs_upd = bool(
                    curated_drift
                    or (mb_artist_id_hint and not existing.mb_artist_id)
                    or (eff_zh and not existing.zh_name and not existing.is_chinese)
                    or (
                        normalize_artist_key(raw)
                        not in {normalize_artist_key(a) for a in existing.aliases_json}
                    )
                )
                if needs_upd:
                    upd: dict[str, Any] = {
                        "mb_artist_id": mb_artist_id_hint or existing.mb_artist_id,
                        "zh_name": existing.zh_name or eff_zh,
                        "aliases_json": list(
                            dict.fromkeys([*existing.aliases_json, raw, mapped_name, canon_base])
                        ),
                    }
                    if curated is not None:
                        upd.update(
                            {
                                "canonical_key": normalize_artist_key(canon_base),
                                "canonical_name": canon_base,
                                "sort_name": sort_base,
                                "is_chinese": is_cn_base,
                            }
                        )
                    existing = db.upsert_music_artist(
                        existing.model_copy(update=upd),
                        prefer_record_canonical=curated is not None,
                    )
                if existing.mb_artist_id or not allow_online or http_client is None:
                    return _record_to_resolved(existing, bilingual=bilingual, zh_hint=eff_zh)

        # 2. Online MusicBrainz /ws/2/artist lookup when uncached / missing MBID
        mb_id: str | None = mb_artist_id_hint or (existing.mb_artist_id if existing else None)
        mb_aliases: list[str] = []
        if curated is not None:
            mb_aliases.extend([canon_base, raw, mapped_name])
        else:
            mb_aliases.extend([raw, mapped_name])

        if allow_online and http_client is not None and not mb_id:
            try:
                q_name = strip_bilingual_parens(canon_base if curated is not None else mapped_name)
                escaped_q = q_name.replace("\\", "\\\\").replace('"', '\\"')
                data = await http_client.get_json(
                    "musicbrainz",
                    _MB_ARTIST_SEARCH,
                    params={"query": f'"{escaped_q}"', "fmt": "json", "limit": 5},
                    cache_key=f"mb:artist:q:{normalize_artist_key(q_name)}",
                )
                artists = (data or {}).get("artists") or []
                matched_mb: dict[str, Any] | None = None
                target_keys = {normalize_artist_key(q_name), lookup_key}
                for cand in artists:
                    if not isinstance(cand, dict):
                        continue
                    cand_id = str(cand.get("id") or "").strip()
                    if not cand_id or cand_id in _BLACKHOLE_MBIDS:
                        continue
                    score = int(cand.get("score") or 0)
                    cname = str(cand.get("name") or "").strip()
                    if not cname or (cname.startswith("[") and cname.endswith("]")):
                        continue
                    csort = str(cand.get("sort-name") or "")
                    calias = [
                        str(a.get("name") or "") for a in (cand.get("aliases") or []) if isinstance(a, dict)
                    ]
                    if len(calias) >= 50 and any(is_generic_placeholder_artist(x) for x in calias[:30]):
                        continue
                    cand_keys = {
                        normalize_artist_key(cname),
                        normalize_artist_key(csort),
                        *(
                            normalize_artist_key(x)
                            for x in calias
                            if x and not is_generic_placeholder_artist(x)
                        ),
                    } - {""}
                    if score >= 90 and (target_keys & cand_keys):
                        matched_mb = cand
                        break
                if matched_mb is not None and matched_mb.get("id"):
                    mb_id = str(matched_mb["id"])
                    if mb_id in _BLACKHOLE_MBIDS:
                        mb_id = None
                        matched_mb = None
                if matched_mb is not None and mb_id:
                    mb_zh, extracted_aliases = _extract_mb_zh_and_aliases(matched_mb)
                    if curated is None:
                        mb_cname = clean_artist_name(str(matched_mb.get("name") or ""))
                        canon_base = mb_cname or canon_base
                        sort_base = str(matched_mb.get("sort-name") or sort_base).strip() or sort_base
                        mb_country = str(matched_mb.get("country") or "").upper()
                        if mb_country:
                            is_cn_base = mb_country in {"CN", "TW", "HK", "MO", "SG"} and _is_chinese_name(
                                canon_base
                            )
                        else:
                            is_cn_base = _is_chinese_name(canon_base)
                    if not eff_zh and mb_zh:
                        eff_zh = mb_zh
                    for al in extracted_aliases:
                        if al not in mb_aliases and not is_generic_placeholder_artist(al):
                            mb_aliases.append(al)
            except Exception:
                pass

        if db is not None:
            persisted = db.upsert_music_artist(
                MusicArtistRecord(
                    canonical_key=normalize_artist_key(canon_base),
                    mb_artist_id=mb_id,
                    canonical_name=canon_base,
                    sort_name=sort_base,
                    zh_name=eff_zh,
                    is_chinese=is_cn_base,
                    aliases_json=[a for a in mb_aliases if a],
                ),
                prefer_record_canonical=curated is not None,
            )
            return _record_to_resolved(persisted, bilingual=bilingual, zh_hint=eff_zh)

    disp, srt, is_cn = normalize_music_artist(
        canon_base, bilingual=bilingual, zh_hint=eff_zh, aliases=user_aliases
    )
    return ResolvedMusicArtist(
        canonical_key=normalize_artist_key(canon_base),
        canonical_name=canon_base,
        display_name=disp,
        sort_name=sort_base if curated is not None else srt,
        zh_name=eff_zh,
        is_chinese=is_cn,
        mb_artist_id=mb_id,
        aliases=list(dict.fromkeys(a for a in mb_aliases if a)),
    )


def _artist_cache_file(artist: ResolvedMusicArtist, cache_dir: Path) -> Path:
    stem_seed = artist.mb_artist_id or artist.canonical_key
    digest = hashlib.sha256(stem_seed.encode("utf-8")).hexdigest()[:20]
    safe = re.sub(r"[^a-zA-Z0-9_-]+", "_", artist.mb_artist_id or artist.canonical_name)[:40].strip("_")
    name = f"{safe}_{digest}.jpg" if safe else f"{digest}.jpg"
    return cache_dir / name


def _expand_artist_match_keys(name: str) -> set[str]:
    k = normalize_artist_key(name)
    if not k:
        return set()
    keys = {k}
    if ", " in k:
        parts = [p.strip() for p in k.split(",")]
        if len(parts) == 2 and all(parts) and not any(ch in parts[1] for ch in "&/"):
            keys.add(f"{parts[1]} {parts[0]}")
    return keys


def _artist_matches(
    artist: ResolvedMusicArtist, candidate_name: str, extra_aliases: list[str] | None = None
) -> bool:
    pool: set[str] = set()
    for src_name in (artist.canonical_name, artist.sort_name, artist.zh_name, *artist.aliases):
        pool |= _expand_artist_match_keys(src_name)
    c_pool: set[str] = set()
    for cand in (candidate_name, *(extra_aliases or [])):
        c_pool |= _expand_artist_match_keys(cand)
    if pool & c_pool:
        return True
    ck = normalize_artist_key(candidate_name)
    return any(
        len(pk) >= 5 and len(ck) >= 5 and (ck.startswith(pk + " ") or pk.startswith(ck + " ")) for pk in pool
    )


def _is_file_md5_placeholder(path: Path) -> bool:
    try:
        return hashlib.md5(path.read_bytes()).hexdigest() in _DEEZER_PLACEHOLDER_MD5S
    except OSError:
        return False


async def _find_deezer_portrait_url(
    artist: ResolvedMusicArtist,
    http_client: ProviderHttpClient,
) -> str | None:
    term = strip_bilingual_parens(artist.canonical_name) or artist.sort_name
    try:
        data = await http_client.get_json(
            "deezer",
            _DEEZER_ARTIST_SEARCH,
            params={"q": term, "limit": 5},
            cache_key=f"deezer:artist:{normalize_artist_key(term)}",
        )
    except Exception:
        return None
    for row in (data or {}).get("data") or []:
        if not isinstance(row, dict):
            continue
        rname = str(row.get("name") or "")
        if not _artist_matches(artist, rname):
            continue
        for k in ("picture_xl", "picture_big", "picture_medium"):
            url = str(row.get(k) or "").strip()
            if url and not any(tok in url for tok in _DEEZER_PLACEHOLDER_URL_TOKENS):
                return url
    return None


async def _find_netease_portrait_url(
    artist: ResolvedMusicArtist,
    http_client: ProviderHttpClient,
) -> str | None:
    terms = list(
        dict.fromkeys(
            t for t in (strip_bilingual_parens(artist.canonical_name), artist.zh_name) if t and t.strip()
        )
    )
    for term in terms:
        try:
            data = await http_client.get_json(
                "netease",
                _NETEASE_SEARCH_URL,
                params={"s": term, "type": "100", "limit": "5"},
                headers=_NETEASE_HEADERS,
                cache_key=f"netease:artist:{normalize_artist_key(term)}",
                cache_validator=is_valid_netease_result,
            )
        except Exception:
            continue
        if not is_valid_netease_result(data):
            continue
        for row in data["result"].get("artists") or []:
            if not isinstance(row, dict):
                continue
            rname = str(row.get("name") or "")
            ralias = [str(x) for x in (row.get("alias") or []) if x]
            if not _artist_matches(artist, rname, ralias):
                continue
            for k in ("picUrl", "img1v1Url"):
                url = str(row.get(k) or "").strip()
                if url and _NETEASE_DEFAULT_AVATAR_TOKEN not in url:
                    return url.replace("http://", "https://")
    return None


async def _find_wikidata_portrait_url(
    artist: ResolvedMusicArtist,
    http_client: ProviderHttpClient,
    max_px: int,
) -> str | None:
    if not artist.mb_artist_id:
        return None
    try:
        mb = await http_client.get_json(
            "musicbrainz",
            f"{_MB_ARTIST_BASE}/{artist.mb_artist_id}",
            params={"inc": "url-rels", "fmt": "json"},
            cache_key=f"mb:artist_rels:{artist.mb_artist_id}",
        )
    except Exception:
        return None
    qid: str | None = None
    for rel in (mb or {}).get("relations") or []:
        if not isinstance(rel, dict) or rel.get("type") != "wikidata":
            continue
        res = str((rel.get("url") or {}).get("resource") or "").strip()
        if "/Q" in res or res.rsplit("/", 1)[-1].startswith("Q"):
            qid = res.rsplit("/", 1)[-1]
            break
    if not qid:
        return None

    try:
        wd = await http_client.get_json(
            "wikidata",
            _WIKIDATA_ENTITY_URL.format(qid=qid),
            cache_key=f"wikidata:entity:{qid}",
        )
    except Exception:
        return None
    entity = ((wd or {}).get("entities") or {}).get(qid) or {}
    p18 = (entity.get("claims") or {}).get("P18") or []
    if not p18:
        return None
    fname = str(((p18[0].get("mainsnak") or {}).get("datavalue") or {}).get("value") or "").strip()
    if not fname:
        return None
    encoded = urllib.parse.quote(fname.replace(" ", "_"))
    return f"{_COMMONS_FILEPATH_URL.format(fname=encoded)}?width={max_px}"


def _atomic_copy(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(f".{dst.stem}.tmp.{uuid.uuid4().hex[:8]}{dst.suffix}")
    shutil.copy2(src, tmp)
    os.replace(tmp, dst)


async def fetch_artist_portrait(
    artist: ResolvedMusicArtist,
    target_path: Path,
    *,
    db: Database | None = None,
    http_client: ProviderHttpClient | None = None,
    cache_dir: Path,
    max_px: int = 1000,
    dry_run: bool = False,
) -> tuple[str, Path | None]:
    """Resolve and cache an artist portrait (`artist.jpg`) with zero split across albums."""
    if not artist.canonical_name or artist.canonical_key == "various artists":
        return ("none", None)

    if (
        target_path.is_file()
        and target_path.stat().st_size > 2048
        and not _is_file_md5_placeholder(target_path)
    ):
        return ("exists", target_path)

    artist_ident = artist.mb_artist_id or artist.canonical_key
    miss_key = f"artist_portrait:miss:{artist_ident}"

    async with _scoped_artist_lock("portrait", artist_ident if not dry_run else ""):
        cached_path: Path | None = None
        if db is not None:
            rec = (
                db.get_music_artist_by_mbid(artist.mb_artist_id)
                if artist.mb_artist_id
                else db.find_music_artist_by_alias(artist.canonical_name)
            )
            if rec and rec.image_cache_path:
                cand = Path(rec.image_cache_path)
                if cand.is_file() and cand.stat().st_size > 2048 and not _is_file_md5_placeholder(cand):
                    cached_path = cand
        if cached_path is None:
            cand = _artist_cache_file(artist, cache_dir)
            if cand.is_file() and cand.stat().st_size > 2048 and not _is_file_md5_placeholder(cand):
                cached_path = cand

        if cached_path is not None:
            if dry_run:
                return ("would_copy_artist_art", target_path)
            _atomic_copy(cached_path, target_path)
            return ("cache", target_path)

        if dry_run:
            return ("would_fetch_artist_art", target_path)
        if db is not None and db.get_cache(miss_key) is not None:
            return ("none", None)
        if http_client is None:
            return ("none", None)

        cache_dst = _artist_cache_file(artist, cache_dir)
        cache_dst.parent.mkdir(parents=True, exist_ok=True)
        fetch_steps = (
            ("deezer", lambda: _find_deezer_portrait_url(artist, http_client)),
            ("netease", lambda: _find_netease_portrait_url(artist, http_client)),
            ("wikimedia", lambda: _find_wikidata_portrait_url(artist, http_client, max_px)),
        )
        for src_name, locator in fetch_steps:
            url = await locator()
            if not url:
                continue
            try:
                raw = await http_client.get_bytes("artwork", url, timeout=8.0, max_attempts=2)
                if len(raw) < 200 or len(raw) > 15_000_000:
                    continue
                tmp_dl = cache_dir / f".dl_{os.getpid()}_{uuid.uuid4().hex[:10]}.img"
                tmp_rz = cache_dir / f".rz_{os.getpid()}_{uuid.uuid4().hex[:10]}.jpg"
                try:
                    tmp_dl.write_bytes(raw)
                    if validate_and_resize_cover(tmp_dl, tmp_rz, max_px=max_px):
                        if src_name == "deezer" and _is_file_md5_placeholder(tmp_rz):
                            continue
                        os.replace(tmp_rz, cache_dst)
                        _atomic_copy(cache_dst, target_path)
                        if db is not None:
                            db.upsert_music_artist(
                                MusicArtistRecord(
                                    canonical_key=artist.canonical_key,
                                    mb_artist_id=artist.mb_artist_id,
                                    canonical_name=artist.canonical_name,
                                    sort_name=artist.sort_name,
                                    zh_name=artist.zh_name,
                                    is_chinese=artist.is_chinese,
                                    aliases_json=artist.aliases,
                                    image_url=url,
                                    image_source=src_name,
                                    image_cache_path=str(cache_dst),
                                )
                            )
                        return (src_name, target_path)
                finally:
                    if tmp_dl.exists():
                        tmp_dl.unlink(missing_ok=True)
                    if tmp_rz.exists():
                        tmp_rz.unlink(missing_ok=True)
            except Exception:
                continue

        if db is not None:
            db.set_cache(miss_key, "artist_portrait", artist.canonical_name, {"miss": True}, ttl_days=14)
        return ("none", None)
