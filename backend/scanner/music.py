"""Music album/single discovery, path anchor extraction, cover scoring, and mutagen metadata reader."""

from __future__ import annotations

import os
import re
import warnings
from pathlib import Path
from typing import Any

from mutagen import File as MutagenFile
from mutagen.flac import FLAC
from PIL import Image, ImageFile
from pydantic import BaseModel, Field

from backend.core.models import DiscRole, MediaCategory
from backend.scanner.models import DiscoveredUnit

ImageFile.LOAD_TRUNCATED_IMAGES = False

AUDIO_EXTS = {
    ".flac",
    ".wav",
    ".mp3",
    ".m4a",
    ".aac",
    ".ogg",
    ".opus",
    ".ape",
    ".dsf",
    ".dff",
    ".aiff",
    ".aif",
    ".tak",
    ".tta",
    ".wv",
}
TAG_EDIT_EXTS = {".flac", ".mp3", ".m4a"}
MUSIC_IMG_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"}
COVER_NAME_RE = re.compile(r"^(cover|folder|front)\.(jpe?g|png|webp|bmp|tiff?)$", re.I)

MUSIC_SKIP_DIRS = {
    "bdmv",
    "dvd_video",
    "certificate",
    "cd extra",
    "cd-extra",
    "connected cd",
    "video_ts",
    ".git",
    "@eadir",
    "#recycle",
    "_smartplaylists",
    "seedbox",
}
MUSIC_SKIP_EXTS = {
    ".m3u",
    ".m3u8",
    ".tmp",
    ".rar",
    ".zip",
    ".7z",
    ".mkv",
    ".mp4",
    ".avi",
    ".m2ts",
    ".iso",
    ".vob",
    ".bdmv",
    ".clpi",
    ".mpls",
    ".ifo",
    ".bup",
    ".sfv",
    ".md5",
    ".nfo",
    ".url",
    ".db",
    ".ds_store",
}
SHARED_BUCKETS = {"_singles", "_unique_from_link", "flac", "ost", "music"}

_CATNO_RE = re.compile(r"\b([A-Z]{2,6}(?:-[A-Z]{1,2})?-\d{2,6}(?:~\d{1,2})?)\b")
_CATNO_FALSE_PREFIXES = {
    "CD",
    "MP",
    "DVD",
    "SACD",
    "LP",
    "EP",
    "FLAC",
    "WAV",
    "WEB",
    "HI",
    "BIT",
    "KHZ",
    "UTF",
    "ISO",
    "AAC",
    "ALAC",
    "PCM",
    "DSD",
    "DSF",
    "APE",
    "SHM",
    "HQCD",
    "BLU",
    "UHQ",
    "BSCD",
    "TR",
    "DISC",
    "VOL",
    "NO",
    "PART",
    "TRACK",
    "VER",
    "MIX",
    "EDIT",
    "TYPE",
    "BDRIP",
    "DVDRIP",
    "HDTV",
    "H264",
}
_DATE_6_RE = re.compile(r"\[(\d{2})(\d{2})(\d{2})\]")
_DATE_8_RE = re.compile(r"[\[\(](19\d{2}|20\d{2})[.\-/](\d{2})[.\-/](\d{2})[\]\)]")
_YEAR_RE = re.compile(r"[\[\(](19\d{2}|20\d{2})[\]\)]")
_JP_CAT_PREFIX_RE = re.compile(
    r"^(?:SRCL|KSCL|VICL|AVCD|UPCH|PCCA|LACA|KICA|ESCL|BVCL|SMCL|VVCL|WPCL|TFCC|TOCT|"
    r"SECL|DFCL|GNCA|ZMCZ|PCCB|COCC|COCX|TYCT|UMCK|POCH|PHCL|TKCA|CRCP|FFCM|ANZX|AZZS|"
    r"GFCA|OVCP|XSCL|MDG)"
)
_VERSION_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"初回限定盤|初回盤|limited\s*edition", re.I), "Limited Edition"),
    (re.compile(r"期間生産限定盤", re.I), "Limited Pressing"),
    (re.compile(r"super\s*deluxe", re.I), "Super Deluxe"),
    (re.compile(r"deluxe", re.I), "Deluxe"),
    (re.compile(r"remaster(?:ed)?", re.I), "Remastered"),
    (re.compile(r"\bsacd\b", re.I), "SACD"),
    (re.compile(r"\bvinyl\b", re.I), "Vinyl"),
    (re.compile(r"24\s*bit|hi-?res|96\s*khz|192\s*khz", re.I), "Hi-Res"),
]


class MusicTrackInfo(BaseModel):
    """Per-track embedded tags and audio fingerprint metadata."""

    rel_path: str
    filename: str
    ext: str
    artist: str = ""
    album_artist: str = ""
    album: str = ""
    title: str = ""
    track_number: int | None = None
    disc_number: int | None = None
    date: str = ""
    genre: str = ""
    duration_sec: float = 0.0
    file_size: int = 0
    has_embedded_cover: bool = False


class MusicAlbumMeta(BaseModel):
    """Aggregated local album metadata stored inside DiscoveredUnit.music_meta."""

    leaf_dirs: list[str] = Field(default_factory=list)
    tracks: list[MusicTrackInfo] = Field(default_factory=list)
    track_durations: list[float] = Field(default_factory=list)
    album_name: str = ""
    artist_name: str = ""
    album_artists: list[str] = Field(default_factory=list)
    catalog_number: str | None = None
    release_date: str | None = None
    year: int | None = None
    version_hint: str | None = None
    script_class: str = "western"
    was_dirty: bool = False
    split_album_artist: bool = False
    corrupt_cover_err: str | None = None
    cover_origin: str = ""
    genres: list[str] = Field(default_factory=list)
    total_size_bytes: int = 0


def extract_music_anchors(rel_dirs: list[str]) -> dict[str, Any]:
    """Extract catalog number, release date, year, and edition hint from relative paths."""
    combined = " / ".join(rel_dirs)
    catalog_number: str | None = None
    for m in _CATNO_RE.finditer(combined.upper()):
        cand = m.group(1)
        if cand.split("-")[0] in _CATNO_FALSE_PREFIXES:
            continue
        catalog_number = cand
        break

    release_date: str | None = None
    m8 = _DATE_8_RE.search(combined)
    if m8:
        y, mo, d = int(m8.group(1)), int(m8.group(2)), int(m8.group(3))
        if 1 <= mo <= 12 and 1 <= d <= 31:
            release_date = f"{y:04d}-{mo:02d}-{d:02d}"
    if not release_date:
        m6 = _DATE_6_RE.search(combined)
        if m6:
            yy, mo, d = int(m6.group(1)), int(m6.group(2)), int(m6.group(3))
            if 1 <= mo <= 12 and 1 <= d <= 31:
                yyyy = 2000 + yy if yy <= 29 else 1900 + yy
                release_date = f"{yyyy:04d}-{mo:02d}-{d:02d}"

    year: int | None = None
    if release_date:
        year = int(release_date[:4])
    else:
        my = _YEAR_RE.search(combined)
        if my:
            year = int(my.group(1))

    version_hint: str | None = None
    for pat, label in _VERSION_PATTERNS:
        if pat.search(combined):
            version_hint = label
            break

    return {
        "catalog_number": catalog_number,
        "release_date": release_date,
        "year": year,
        "version_hint": version_hint,
    }


def classify_music_script(text: str, catalog_number: str = "") -> str:
    """Classify likely regional catalog script (japanese, korean, chinese, western)."""
    if re.search(r"[\u3040-\u30ff]", text):
        return "japanese"
    if re.search(r"[\uac00-\ud7af\u1100-\u11ff]", text):
        return "korean"
    if catalog_number and _JP_CAT_PREFIX_RE.match(catalog_number.upper()):
        return "japanese"
    if re.search(r"[\u4e00-\u9fff]", text):
        if re.search(r"初回|限定盤|サウンドトラック|オリジナル|アニメ|テーマ|劇場版|特典|盤", text):
            return "japanese"
        return "chinese"
    return "western"


def validate_image_quick(
    path: Path,
    *,
    full_decode: bool = True,
    max_bytes: int = 25_000_000,
    max_pixels: int = 50_000_000,
) -> tuple[bool, str | None, tuple[int, int]]:
    """Verify an image file (header-only by default, or full pixel decode) and return (w, h)."""
    try:
        st_size = path.stat().st_size
        if st_size < 100 or st_size > max_bytes:
            return (False, "size_out_of_range", (0, 0))
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", Image.DecompressionBombWarning)
            with Image.open(path) as im:
                w, h = im.size
                if w <= 0 or h <= 0 or w * h > max_pixels:
                    return (False, "pixel_limit_exceeded", (0, 0))
                if full_decode:
                    im.load()
                return (True, None, (w, h))
    except Exception as exc:
        return (False, str(exc), (0, 0))


def score_music_cover(filename: str, width: int, height: int, subdir_rel: str) -> float:
    """Score candidate album artwork by filename role, aspect ratio, and resolution."""
    fn = filename.lower()
    sub = subdir_rel.lower()
    score = 0.0
    if re.search(r"(^|[^a-z])(cover|front|jacket|folder)([^a-z]|$)", fn):
        score += 50.0
    elif re.search(r"(booklet|bk|scan|000|001|01|page1)", fn):
        score += 20.0
    if re.search(r"(back|obi|disc|cd|tray|sticker|barcode|matrix|ring|inlay|spine)", fn):
        score -= 45.0
    if re.search(r"(scans?|bk|booklet|covers?|artwork|jacket)", sub):
        score += 10.0

    ratio = width / float(height) if height else 99.0
    if 0.85 <= ratio <= 1.18:
        score += 35.0
    elif 0.72 <= ratio <= 1.38:
        score += 15.0
    elif ratio > 1.8 or ratio < 0.55:
        score -= 40.0

    min_dim = min(width, height)
    if min_dim >= 600:
        score += 15.0
    elif min_dim >= 350:
        score += 5.0
    else:
        score -= 30.0
    return score


def find_music_local_cover(
    music_root: Path,
    leaf_rel_dirs: list[str],
) -> tuple[Path | None, str, str | None]:
    """Find best local cover across leaf dir, parent album dirs, and Scans/BK subdirs."""
    candidates: list[tuple[float, Path, str]] = []
    seen_dirs: set[Path] = set()
    corrupt_err: str | None = None

    for rel_leaf in leaf_rel_dirs:
        abs_leaf = music_root / rel_leaf if rel_leaf else music_root
        if not abs_leaf.is_dir():
            continue

        seen_dirs.add(abs_leaf)
        leaf_entries = sorted(abs_leaf.iterdir())
        leaf_subdirs: list[Path] = []
        for child in leaf_entries:
            if child.is_file() and child.suffix.lower() in MUSIC_IMG_EXTS:
                ok, err, (w, h) = validate_image_quick(child, full_decode=False)
                if not ok:
                    if COVER_NAME_RE.match(child.name) and corrupt_err is None:
                        corrupt_err = err or "corrupt_image"
                    continue
                ratio = w / float(h) if h else 99.0
                if COVER_NAME_RE.match(child.name) and min(w, h) >= 350 and 0.72 <= ratio <= 1.38:
                    ok_full, err_full, _ = validate_image_quick(child, full_decode=True)
                    if ok_full:
                        return (child, "local_leaf", corrupt_err)
                    if corrupt_err is None:
                        corrupt_err = err_full or "corrupt_image"
                    continue
                boost = 40.0 if COVER_NAME_RE.match(child.name) else 0.0
                candidates.append((score_music_cover(child.name, w, h, "") + boost, child, "local_leaf"))
            elif child.is_dir() and child.name.lower() not in MUSIC_SKIP_DIRS:
                leaf_subdirs.append(child)

        for child in leaf_subdirs:
            for dp, dn, fn_list in os.walk(child):
                dn[:] = [d for d in sorted(dn) if d.lower() not in MUSIC_SKIP_DIRS]
                sub_rel = os.path.relpath(dp, abs_leaf)
                for fn in sorted(fn_list):
                    p = Path(dp) / fn
                    if p.suffix.lower() not in MUSIC_IMG_EXTS:
                        continue
                    ok, _, (w, h) = validate_image_quick(p, full_decode=False)
                    if ok:
                        sc = score_music_cover(fn, w, h, sub_rel) + 12.0
                        candidates.append((sc, p, "local_subdir"))

        top_rel = rel_leaf.split("/")[0] if rel_leaf else ""
        if top_rel and top_rel.lower() not in SHARED_BUCKETS:
            top_abs = music_root / top_rel
            cur = abs_leaf.parent
            while len(cur.parts) >= len(top_abs.parts) and cur.is_relative_to(top_abs):
                if cur not in seen_dirs and cur.is_dir():
                    seen_dirs.add(cur)
                    for child in sorted(cur.iterdir()):
                        if child.is_file() and child.suffix.lower() in MUSIC_IMG_EXTS:
                            ok, _, (w, h) = validate_image_quick(child, full_decode=False)
                            if ok:
                                sc = score_music_cover(child.name, w, h, "") + 15.0
                                candidates.append((sc, child, "local_parent"))
                if cur == top_abs or cur.parent == cur:
                    break
                cur = cur.parent

    if not candidates:
        return (None, "", corrupt_err)
    candidates.sort(key=lambda item: item[0], reverse=True)
    for _, cand_path, cand_origin in candidates:
        ok_full, err_full, _ = validate_image_quick(cand_path, full_decode=True)
        if ok_full:
            return (cand_path, cand_origin, corrupt_err)
        if COVER_NAME_RE.match(cand_path.name) and corrupt_err is None:
            corrupt_err = err_full or "corrupt_image"
    return (None, "", corrupt_err)


def _first_tag(tags: Any, *keys: str) -> str:
    if not tags:
        return ""
    for key in keys:
        if key not in tags:
            continue
        raw = tags[key]
        if isinstance(raw, list | tuple):
            vals = [str(v).strip() for v in raw if str(v).strip()]
            if vals:
                return vals[0]
        elif hasattr(raw, "text") and raw.text:
            vals = [str(v).strip() for v in raw.text if str(v).strip()]
            if vals:
                return vals[0]
        elif str(raw).strip():
            return str(raw).strip()
    return ""


def _parse_leading_int(raw: str) -> int | None:
    m = re.match(r"^\s*(\d+)", raw or "")
    return int(m.group(1)) if m else None


def inspect_track_file(path: Path, music_root: Path) -> MusicTrackInfo:
    """Read audio tags, duration, and embedded cover presence via mutagen."""
    ext = path.suffix.lower()
    rel_path = path.relative_to(music_root).as_posix()
    fsize = int(path.stat().st_size) if path.is_file() else 0

    artist = ""
    album_artist = ""
    album = ""
    title = ""
    track_num: int | None = None
    disc_num: int | None = None
    date_str = ""
    genre = ""
    duration = 0.0
    has_pic = False

    if ext == ".flac":
        try:
            fl = FLAC(path)
            if fl.info is not None:
                duration = round(float(getattr(fl.info, "length", 0.0) or 0.0), 3)
            if fl.tags is not None:
                artist = _first_tag(fl.tags, "artist")
                album_artist = _first_tag(fl.tags, "albumartist", "album artist")
                album = _first_tag(fl.tags, "album")
                title = _first_tag(fl.tags, "title")
                track_num = _parse_leading_int(_first_tag(fl.tags, "tracknumber"))
                disc_num = _parse_leading_int(_first_tag(fl.tags, "discnumber"))
                date_str = _first_tag(fl.tags, "date", "originaldate", "year")
                genre = _first_tag(fl.tags, "genre")
            has_pic = bool(fl.pictures)
        except Exception:
            pass
    else:
        try:
            mf_easy = MutagenFile(path, easy=True)
            if mf_easy is not None:
                if getattr(mf_easy, "info", None) is not None:
                    duration = round(float(getattr(mf_easy.info, "length", 0.0) or 0.0), 3)
                artist = _first_tag(mf_easy.tags, "artist")
                album_artist = _first_tag(mf_easy.tags, "albumartist", "album artist")
                album = _first_tag(mf_easy.tags, "album")
                title = _first_tag(mf_easy.tags, "title")
                track_num = _parse_leading_int(_first_tag(mf_easy.tags, "tracknumber"))
                disc_num = _parse_leading_int(_first_tag(mf_easy.tags, "discnumber"))
                date_str = _first_tag(mf_easy.tags, "date", "originaldate", "year")
                genre = _first_tag(mf_easy.tags, "genre")
        except Exception:
            pass

    return MusicTrackInfo(
        rel_path=rel_path,
        filename=path.name,
        ext=ext,
        artist=artist,
        album_artist=album_artist,
        album=album,
        title=title,
        track_number=track_num,
        disc_number=disc_num,
        date=date_str,
        genre=genre,
        duration_sec=duration,
        file_size=fsize,
        has_embedded_cover=has_pic,
    )


def _stat_inode(path: Path) -> str | None:
    try:
        st = os.stat(path)
        return f"{st.st_dev}:{st.st_ino}"
    except OSError:
        return None


def _build_album_meta(
    leaf_rels: list[str],
    track_files: list[Path],
    music_root: Path,
) -> tuple[MusicAlbumMeta, Path | None]:
    tracks = [inspect_track_file(tf, music_root) for tf in sorted(track_files)]
    durations = [t.duration_sec for t in tracks if t.duration_sec > 0]
    total_bytes = sum(t.file_size for t in tracks)

    anchors = extract_music_anchors(leaf_rels)
    albums = [t.album for t in tracks if t.album]
    album_artists_raw = [t.album_artist for t in tracks if t.album_artist]
    track_artists = [t.artist for t in tracks if t.artist]
    dates = [t.date for t in tracks if t.date]
    genres = sorted({g for t in tracks if t.genre for g in [t.genre]})

    distinct_aa = sorted({a for a in album_artists_raw})
    split_aa = len(distinct_aa) > 1
    primary_album = albums[0] if albums else ""
    primary_artist = distinct_aa[0] if distinct_aa else (track_artists[0] if track_artists else "")

    year = anchors["year"]
    if year is None and dates:
        m_y = re.search(r"(19\d{2}|20\d{2})", dates[0])
        if m_y:
            year = int(m_y.group(1))
    rel_date = anchors["release_date"] or (dates[0][:10] if dates and len(dates[0]) >= 10 else None)

    low_alb = primary_album.lower()
    low_art = primary_artist.lower()
    was_dirty = (
        not primary_album or not primary_artist or "unknown" in low_alb or "unknown" in low_art or split_aa
    )

    cover_path, cover_origin, corrupt_err = find_music_local_cover(music_root, leaf_rels)
    script_text = " ".join([primary_artist, primary_album, *leaf_rels])
    script_cls = classify_music_script(script_text, anchors["catalog_number"] or "")

    meta = MusicAlbumMeta(
        leaf_dirs=leaf_rels,
        tracks=tracks,
        track_durations=durations,
        album_name=primary_album,
        artist_name=primary_artist,
        album_artists=distinct_aa,
        catalog_number=anchors["catalog_number"],
        release_date=rel_date,
        year=year,
        version_hint=anchors["version_hint"],
        script_class=script_cls,
        was_dirty=was_dirty,
        split_album_artist=split_aa,
        corrupt_cover_err=corrupt_err,
        cover_origin=cover_origin,
        genres=genres,
        total_size_bytes=total_bytes,
    )
    return (meta, cover_path)


def _try_reuse_cached_music_unit(
    db: Any | None,
    source_key: str,
    audio_files: list[Path],
) -> tuple[dict[str, Any], Path | None, int, str | None] | None:
    if db is None or not audio_files:
        return None
    existing = db.get_media_item_by_source_key(source_key)
    if existing is None:
        return None
    first_inode = _stat_inode(audio_files[0])
    try:
        total_bytes = sum(int(f.stat().st_size) for f in audio_files)
    except OSError:
        return None
    if existing.source_inode != first_inode or existing.file_size != total_bytes:
        return None
    unit_snap = (existing.parsed_json or {}).get("_unit")
    if not isinstance(unit_snap, dict):
        return None
    cached_meta = unit_snap.get("music_meta")
    if not isinstance(cached_meta, dict) or len(cached_meta.get("tracks") or []) != len(audio_files):
        return None
    poster_raw = unit_snap.get("poster_src")
    poster_p = Path(str(poster_raw)) if poster_raw else None
    if poster_p is not None and not poster_p.is_file():
        return None
    return (cached_meta, poster_p, total_bytes, first_inode)


def discover_music_drive(
    drive_root: Path,
    music_root: Path,
    *,
    db: Any | None = None,
    max_units: int | None = None,
) -> list[DiscoveredUnit]:
    """Discover music albums and loose root singles under <drive>/media/music cleanly."""
    if not music_root.is_dir():
        return []

    units: list[DiscoveredUnit] = []
    for entry in sorted(music_root.iterdir()):
        if max_units is not None and len(units) >= max_units:
            break
        if entry.is_symlink():
            continue
        if entry.is_file():
            if entry.suffix.lower() not in AUDIO_EXTS:
                continue
            rel_f = entry.relative_to(drive_root).as_posix()
            skey = f"music:{drive_root}:{rel_f}"
            cached = _try_reuse_cached_music_unit(db, skey, [entry])
            if cached is not None:
                music_meta_dict, cover_path, total_bytes, first_inode = cached
            else:
                meta, cover_path = _build_album_meta(["_Singles/" + entry.stem], [entry], music_root)
                music_meta_dict = meta.model_dump(mode="json")
                total_bytes = meta.total_size_bytes
                first_inode = _stat_inode(entry)
            units.append(
                DiscoveredUnit(
                    source_key=skey,
                    drive_root=drive_root,
                    category=MediaCategory.MUSIC,
                    disc_role=DiscRole.SINGLE_TRACK,
                    source_path=entry,
                    parent_dir_name="_Singles",
                    display_name=entry.stem,
                    poster_src=cover_path,
                    file_size=total_bytes,
                    source_inode=first_inode,
                    music_meta=music_meta_dict,
                )
            )
            continue

        if not entry.is_dir() or entry.name.lower() in MUSIC_SKIP_DIRS:
            continue

        for dirpath, dirnames, filenames in os.walk(entry):
            if max_units is not None and len(units) >= max_units:
                break
            dirnames[:] = [d for d in sorted(dirnames) if d.lower() not in MUSIC_SKIP_DIRS]
            cur = Path(dirpath)
            audio_files = sorted(cur / fn for fn in filenames if Path(fn).suffix.lower() in AUDIO_EXTS)
            if not audio_files:
                continue

            rel_drive = cur.relative_to(drive_root).as_posix()
            rel_music = cur.relative_to(music_root).as_posix()
            skey = f"music:{drive_root}:{rel_drive}"
            cached = _try_reuse_cached_music_unit(db, skey, audio_files)
            if cached is not None:
                music_meta_dict, cover_path, total_bytes, first_inode = cached
            else:
                meta, cover_path = _build_album_meta([rel_music], audio_files, music_root)
                music_meta_dict = meta.model_dump(mode="json")
                total_bytes = meta.total_size_bytes
                first_inode = _stat_inode(audio_files[0])
            units.append(
                DiscoveredUnit(
                    source_key=skey,
                    drive_root=drive_root,
                    category=MediaCategory.MUSIC,
                    disc_role=DiscRole.ALBUM,
                    source_path=cur,
                    parent_dir_name="" if cur == entry else cur.parent.name,
                    display_name=cur.name,
                    poster_src=cover_path,
                    file_size=total_bytes,
                    source_inode=first_inode,
                    music_meta=music_meta_dict,
                )
            )

    return units
