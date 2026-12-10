"""Space-saving Music library enrichment: safe audio tagging, covers, and bilingual .lrc lyrics."""

from __future__ import annotations

import asyncio
import os
import re
import uuid
from pathlib import Path

from pydantic import BaseModel, Field

from backend.core.config import AppConfig
from backend.core.db import Database
from backend.output.layout import PlannedOutput
from backend.output.music_tags import (
    extract_embedded_flac_cover,
    save_flac_inplace_checked,
    save_mp3_or_m4a_tags,
    validate_and_resize_cover,
)
from backend.output.nfo import NfoData
from backend.providers.artist_resolver import (
    ResolvedMusicArtist,
    fetch_artist_portrait,
    resolve_music_artist,
)
from backend.providers.base import MetadataCandidate, MetadataRecord
from backend.providers.http_client import ProviderHttpClient
from backend.providers.lyrics import fetch_track_lyrics, is_instrumental_track
from backend.providers.music_taxonomy import (
    map_music_genre,
    normalize_artist_key,
    split_multi_artists,
    strip_bilingual_parens,
)
from backend.scanner.models import DiscoveredUnit

_TRACK_PREFIX_RE = re.compile(r"^(?:\d{1,3}[\s._-]+)+")


class MusicSyncOutcome(BaseModel):
    """Per-album/single enrichment metrics collected during Music sync."""

    tags_updated: int = 0
    tags_rewritten: int = 0
    tags_skipped_low_padding: int = 0
    lyrics_written: int = 0
    cover_action: str = "none"
    cover_path: Path | None = None
    artist_art_action: str = "none"
    artist_art_path: Path | None = None
    lyric_paths: list[Path] = Field(default_factory=list)
    dirty_bytes_used: int = 0


def _existing_cover(target_dir: Path) -> Path | None:
    for ext in (".jpg", ".jpeg", ".png"):
        cand = target_dir / f"cover{ext}"
        if cand.is_file() and cand.stat().st_size > 2048:
            return cand
    return None


async def _resolve_music_cover(
    unit: DiscoveredUnit,
    planned: PlannedOutput,
    *,
    custom_poster_path: Path | None,
    online_poster_url: str | None,
    config: AppConfig,
    http_client: ProviderHttpClient,
    cache_dir: Path,
    force_artwork: bool,
    dry_run: bool,
) -> tuple[str, Path | None]:
    existing = _existing_cover(planned.target_dir)
    if existing is not None and not force_artwork:
        return ("exists", existing)
    if dry_run:
        return ("would_resolve", planned.target_dir / "cover.jpg")

    dst_jpg = planned.target_dir / "cover.jpg"
    max_px = config.music.max_cover_px
    max_bytes = config.music.max_cover_bytes

    if custom_poster_path and custom_poster_path.is_file():
        if await asyncio.to_thread(
            validate_and_resize_cover,
            custom_poster_path,
            dst_jpg,
            max_px=max_px,
            max_bytes=max_bytes,
        ):
            return ("custom", dst_jpg)

    if unit.poster_src and unit.poster_src.is_file():
        if await asyncio.to_thread(
            validate_and_resize_cover,
            unit.poster_src,
            dst_jpg,
            max_px=max_px,
            max_bytes=max_bytes,
        ):
            return ("local", dst_jpg)

    if await asyncio.to_thread(extract_embedded_flac_cover, planned.target_dir, dst_jpg, max_px=max_px):
        return ("embedded", dst_jpg)

    if online_poster_url:
        try:
            raw = await http_client.get_bytes("artwork", online_poster_url, timeout=8.0, max_attempts=2)
            if 100 <= len(raw) <= max_bytes:
                cache_dir.mkdir(parents=True, exist_ok=True)
                tmp_dl = cache_dir / f".dl_{os.getpid()}_{uuid.uuid4().hex[:10]}.img"
                try:
                    tmp_dl.write_bytes(raw)
                    if await asyncio.to_thread(
                        validate_and_resize_cover,
                        tmp_dl,
                        dst_jpg,
                        max_px=max_px,
                        max_bytes=max_bytes,
                    ):
                        return ("online", dst_jpg)
                finally:
                    if tmp_dl.exists():
                        tmp_dl.unlink(missing_ok=True)
        except Exception:
            pass

    return ("none", existing)


def _normalize_genres(raw_genres: list[str]) -> list[str]:
    out: list[str] = []
    for raw in raw_genres:
        for mapped in map_music_genre(raw):
            if mapped and mapped not in out:
                out.append(mapped)
    return out


async def sync_music_enrichment(
    unit: DiscoveredUnit,
    planned: PlannedOutput,
    target_root: Path,
    *,
    nfo_data: NfoData,
    selected: MetadataCandidate | None,
    detail: MetadataRecord | None,
    custom_poster_path: Path | None,
    online_poster_url: str | None,
    config: AppConfig,
    http_client: ProviderHttpClient,
    cache_dir: Path,
    db: Database | None = None,
    user_aliases: dict[str, str] | None = None,
    dirty_bytes_remaining: int = 0,
    force_artwork: bool = False,
    dry_run: bool = False,
) -> MusicSyncOutcome:
    """Resolve cover art, canonicalize artists + portrait, write tags, and fetch bilingual .lrc."""
    outcome = MusicSyncOutcome()
    music_meta = dict(unit.music_meta or {})
    src = detail or selected

    zh_hint = (selected.artist_zh_hint if selected else None) or ""
    split_aa = bool(music_meta.get("split_album_artist"))
    raw_artist = (
        (nfo_data.artists[0] if nfo_data.artists else "")
        or (src.artists[0] if src and src.artists else "")
        or str(music_meta.get("artist_name") or "")
    )
    allow_online_artist = config.music.resolve_artist_mbid and not dry_run
    mb_artist_id_hint = src.mb_artist_id if src else None
    cover_coro = _resolve_music_cover(
        unit,
        planned,
        custom_poster_path=custom_poster_path,
        online_poster_url=online_poster_url,
        config=config,
        http_client=http_client,
        cache_dir=cache_dir,
        force_artwork=force_artwork,
        dry_run=dry_run,
    )
    raw_aa_parts = (
        split_multi_artists(raw_artist)
        if config.music.split_multi_artists and raw_artist
        else ([raw_artist] if raw_artist else [])
    )
    if split_aa and not (nfo_data.artists or (src and src.artists)):
        cover_action, cover_path = await cover_coro
        resolved_aa_parts = [
            ResolvedMusicArtist(
                canonical_key="various artists",
                canonical_name="Various Artists",
                display_name="Various Artists",
                sort_name="Various Artists",
            )
        ]
    elif len(raw_aa_parts) > 1:
        cover_res, resolved_aa_parts_res = await asyncio.gather(
            cover_coro,
            asyncio.gather(
                *(
                    resolve_music_artist(
                        part,
                        db=db,
                        http_client=http_client,
                        user_aliases=user_aliases,
                        bilingual=config.music.bilingual_artists,
                        allow_online=allow_online_artist,
                    )
                    for part in raw_aa_parts
                )
            ),
        )
        cover_action, cover_path = cover_res
        resolved_aa_parts = list(resolved_aa_parts_res)
    else:
        aa_in = raw_aa_parts[0] if raw_aa_parts else raw_artist
        (cover_action, cover_path), single_aa = await asyncio.gather(
            cover_coro,
            resolve_music_artist(
                aa_in,
                db=db,
                http_client=http_client,
                user_aliases=user_aliases,
                mb_artist_id_hint=mb_artist_id_hint,
                zh_hint=zh_hint,
                bilingual=config.music.bilingual_artists,
                allow_online=allow_online_artist,
            ),
        )
        resolved_aa_parts = [single_aa]
    outcome.cover_action = cover_action
    outcome.cover_path = cover_path

    resolved_aa = resolved_aa_parts[0]
    aa_displays: list[str] = []
    aa_sorts: list[str] = []
    aa_mbids_aligned: list[str | None] = []
    for rp in resolved_aa_parts:
        if rp.display_name and rp.display_name not in aa_displays:
            aa_displays.append(rp.display_name)
            aa_mbids_aligned.append(rp.mb_artist_id)
        if rp.sort_name and rp.sort_name not in aa_sorts:
            aa_sorts.append(rp.sort_name)
    aa_display = ", ".join(aa_displays) if aa_displays else resolved_aa.display_name
    aa_sort = ", ".join(aa_sorts) if aa_sorts else resolved_aa.sort_name
    eff_aa_mbids = [m for m in aa_mbids_aligned if m] if aa_mbids_aligned and all(aa_mbids_aligned) else []
    clean_artist = strip_bilingual_parens(raw_artist) or aa_sort or resolved_aa.canonical_name
    album_title = (
        nfo_data.album or nfo_data.title or str(music_meta.get("album_name") or "") or unit.display_name or ""
    )
    date_str = str(nfo_data.premiered or nfo_data.year or "")
    raw_genres = list(nfo_data.genres or []) or list(music_meta.get("genres") or [])
    mapped_genres = _normalize_genres(raw_genres)
    genre_str = "; ".join(mapped_genres) if mapped_genres else None

    catalog_number = (src.catalog_number if src else None) or music_meta.get("catalog_number")
    label = src.label if src else None
    release_type = src.release_type if src else None
    mb_album_id = src.mb_album_id if src else None
    mb_release_group_id = src.mb_release_group_id if src else None
    mb_artist_id = eff_aa_mbids[0] if len(eff_aa_mbids) == 1 else None

    tracks_meta = list(music_meta.get("tracks") or [])
    distinct_track_albums = {
        str(t.get("album") or "").strip()
        for t in tracks_meta
        if isinstance(t, dict) and str(t.get("album") or "").strip()
    }
    is_multi_album = len(distinct_track_albums) >= 2
    track_lookup: dict[str, dict] = {}
    for t in tracks_meta:
        if not isinstance(t, dict):
            continue
        name = (
            t.get("filename")
            or (Path(str(t["path"])).name if t.get("path") else "")
            or (Path(str(t["rel_path"])).name if t.get("rel_path") else "")
        )
        if name:
            track_lookup[str(name)] = t

    was_dirty = bool(music_meta.get("was_dirty"))
    unit_bytes = int(music_meta.get("total_size_bytes") or unit.file_size or 0)
    allow_rewrite = (not config.music.space_saving) or (
        config.music.force_dirty_rewrite and was_dirty and unit_bytes <= dirty_bytes_remaining
    )
    dirty_used = False
    aa_alias_keys = (
        {
            resolved_aa.canonical_key,
            normalize_artist_key(resolved_aa.canonical_name),
            normalize_artist_key(resolved_aa.sort_name),
            *(normalize_artist_key(a) for a in resolved_aa.aliases),
        }
        - {""}
        if len(resolved_aa_parts) == 1
        else set()
    )
    track_artist_cache: dict[str, ResolvedMusicArtist] = {
        rp.canonical_key: rp for rp in resolved_aa_parts if rp.canonical_key
    }

    async def _run_portrait() -> None:
        if (
            config.music.fetch_artist_art
            and not split_aa
            and len(resolved_aa_parts) == 1
            and resolved_aa.canonical_key != "various artists"
        ):
            a_act, a_path = await fetch_artist_portrait(
                resolved_aa,
                planned.target_dir / "artist.jpg",
                db=db,
                http_client=http_client,
                cache_dir=cache_dir.parent / "artist_cache",
                max_px=config.music.artist_art_max_px,
                dry_run=dry_run,
            )
            outcome.artist_art_action = a_act
            outcome.artist_art_path = a_path

    async def _run_tags_and_lyrics() -> None:
        nonlocal dirty_used
        pending_lyrics: list[tuple[Path, str, str, float | None]] = []

        for link_spec in planned.links:
            tpath = link_spec.target_path
            tmeta = track_lookup.get(tpath.name, {})
            raw_t_artist = str(tmeta.get("artist") or raw_artist)
            raw_parts = (
                split_multi_artists(raw_t_artist) if config.music.split_multi_artists else [raw_t_artist]
            )

            trk_displays: list[str] = []
            trk_sorts: list[str] = []
            trk_mbids_aligned: list[str | None] = []
            for part in raw_parts:
                pkey = normalize_artist_key(part)
                if pkey and pkey in aa_alias_keys and resolved_aa.canonical_key != "various artists":
                    resolved_part = resolved_aa
                else:
                    if pkey not in track_artist_cache:
                        t_zh = zh_hint if pkey == normalize_artist_key(raw_artist) else ""
                        track_artist_cache[pkey] = await resolve_music_artist(
                            part,
                            db=db,
                            http_client=http_client,
                            user_aliases=user_aliases,
                            zh_hint=t_zh,
                            bilingual=config.music.bilingual_artists,
                            allow_online=allow_online_artist,
                        )
                    resolved_part = track_artist_cache[pkey]
                if resolved_part.display_name and resolved_part.display_name not in trk_displays:
                    trk_displays.append(resolved_part.display_name)
                    trk_mbids_aligned.append(resolved_part.mb_artist_id)
                if resolved_part.sort_name and resolved_part.sort_name not in trk_sorts:
                    trk_sorts.append(resolved_part.sort_name)

            if not trk_displays and aa_displays:
                trk_displays = list(aa_displays)
                trk_sorts = list(aa_sorts)
                trk_mbids_aligned = list(aa_mbids_aligned)

            eff_trk_mbids = (
                [m for m in trk_mbids_aligned if m] if trk_mbids_aligned and all(trk_mbids_aligned) else []
            )
            eff_album = (
                (str(tmeta.get("album") or "").strip() or album_title) if is_multi_album else album_title
            )
            eff_date = (str(tmeta.get("date") or "").strip() or date_str) if is_multi_album else date_str
            eff_cat = None if is_multi_album else catalog_number
            eff_label = None if is_multi_album else label
            eff_rel_type = None if is_multi_album else release_type
            eff_mb_album = None if is_multi_album else mb_album_id
            eff_mb_rg = None if is_multi_album else mb_release_group_id

            del_vorbis_keys: set[str] = {"ALBUM ARTIST", "ALBUM_ARTIST"}
            if len(aa_displays) <= 1:
                del_vorbis_keys.add("ALBUMARTISTS")
            del_txxx_keys: set[str] = set()
            if not eff_trk_mbids:
                del_vorbis_keys.add("MUSICBRAINZ_ARTISTID")
                del_txxx_keys.add("MusicBrainz Artist Id")
            if not eff_aa_mbids:
                del_vorbis_keys.add("MUSICBRAINZ_ALBUMARTISTID")
                del_txxx_keys.add("MusicBrainz Album Artist Id")
            if is_multi_album:
                del_vorbis_keys.update({"MUSICBRAINZ_ALBUMID", "MUSICBRAINZ_RELEASEGROUPID"})
                del_txxx_keys.update({"MusicBrainz Album Id", "MusicBrainz Release Group Id"})

            if config.music.write_tags and (not dry_run or tpath.is_file()):
                ext = tpath.suffix.lower()
                if ext == ".flac":
                    vorbis: dict[str, list[str]] = {
                        "ALBUM": [eff_album] if eff_album else [],
                        "ALBUMARTIST": aa_displays,
                        "ALBUMARTISTSORT": aa_sorts,
                        "ARTIST": trk_displays,
                        "ARTISTS": trk_displays,
                        "ARTISTSORT": trk_sorts,
                        "DATE": [eff_date] if eff_date else [],
                        "GENRE": mapped_genres,
                        "CATALOGNUMBER": [eff_cat] if eff_cat else [],
                        "LABEL": [eff_label] if eff_label else [],
                        "RELEASETYPE": [eff_rel_type] if eff_rel_type else [],
                        "COMPILATION": ["1" if split_aa else "0"],
                        "MUSICBRAINZ_ALBUMID": [eff_mb_album] if eff_mb_album else [],
                        "MUSICBRAINZ_RELEASEGROUPID": ([eff_mb_rg] if eff_mb_rg else []),
                        "MUSICBRAINZ_ALBUMARTISTID": eff_aa_mbids,
                        "MUSICBRAINZ_ARTISTID": eff_trk_mbids,
                    }
                    if len(aa_displays) > 1:
                        vorbis["ALBUMARTISTS"] = aa_displays
                    status = await asyncio.to_thread(
                        save_flac_inplace_checked,
                        tpath,
                        vorbis,
                        [target_root],
                        delete_keys=del_vorbis_keys or None,
                        allow_rewrite=allow_rewrite,
                        dry_run=dry_run,
                        require_reflink=config.music.require_reflink,
                    )
                    if status in ("updated_inplace", "would_update_inplace"):
                        outcome.tags_updated += 1
                    elif status in ("rewritten_padded", "would_rewrite_padded"):
                        outcome.tags_updated += 1
                        outcome.tags_rewritten += 1
                        dirty_used = True
                    elif status == "skipped_low_padding":
                        outcome.tags_skipped_low_padding += 1
                elif ext in {".mp3", ".m4a", ".mp4"}:
                    changed = await asyncio.to_thread(
                        save_mp3_or_m4a_tags,
                        tpath,
                        allowed_roots=[target_root],
                        album=eff_album or None,
                        album_artist=aa_display or None,
                        album_artist_sort=aa_sort or None,
                        artist=trk_displays[0] if trk_displays else None,
                        artist_sort=trk_sorts[0] if trk_sorts else None,
                        artists_multi=trk_displays or None,
                        date=eff_date or None,
                        genre=genre_str,
                        catalog_number=eff_cat,
                        label=eff_label,
                        compilation=split_aa,
                        release_type=eff_rel_type,
                        mb_album_id=eff_mb_album,
                        mb_release_group_id=eff_mb_rg,
                        mb_artist_id=mb_artist_id,
                        mb_track_artist_id=(eff_trk_mbids[0] if len(eff_trk_mbids) == 1 else None),
                        delete_txxx=del_txxx_keys or None,
                        dry_run=dry_run,
                        require_reflink=config.music.require_reflink,
                    )
                    if changed:
                        outcome.tags_updated += 1

            if config.music.fetch_lyrics and not dry_run:
                lrc_path = tpath.with_suffix(".lrc")
                if lrc_path.is_file() and lrc_path.stat().st_size > 10:
                    outcome.lyric_paths.append(lrc_path)
                    continue
                track_title = str(tmeta.get("title") or _TRACK_PREFIX_RE.sub("", tpath.stem)).strip()
                if not track_title or is_instrumental_track(track_title):
                    continue
                lyric_artist = strip_bilingual_parens(raw_t_artist) or clean_artist
                track_dur = tmeta.get("duration_sec")
                dur_val = float(track_dur) if isinstance(track_dur, (int, float)) else None
                pending_lyrics.append((lrc_path, lyric_artist, track_title, dur_val))

        if pending_lyrics:
            track_sem = asyncio.Semaphore(4)

            async def _fetch_one_lyric(
                lrc_path: Path, lyric_artist: str, track_title: str, dur: float | None
            ) -> tuple[Path, bool] | None:
                async with track_sem:
                    lrc_text, _, _ = await fetch_track_lyrics(
                        http_client,
                        lyric_artist,
                        track_title,
                        album_title,
                        dur,
                    )
                if lrc_text and lrc_text.strip():
                    tmp_lrc = lrc_path.with_name(f".{lrc_path.stem}.tmp.{uuid.uuid4().hex[:8]}.lrc")
                    tmp_lrc.write_text(lrc_text, encoding="utf-8")
                    os.replace(tmp_lrc, lrc_path)
                    return (lrc_path, True)
                return None

            results = await asyncio.gather(*(_fetch_one_lyric(*job) for job in pending_lyrics))
            for item_res in results:
                if item_res is not None:
                    lrc_p, written = item_res
                    if written:
                        outcome.lyrics_written += 1
                    outcome.lyric_paths.append(lrc_p)

    await asyncio.gather(_run_portrait(), _run_tags_and_lyrics())

    if dirty_used:
        outcome.dirty_bytes_used = unit_bytes

    return outcome
