"""Space-saving audio tagging, Btrfs CoW hardlink break, FLAC padding guard, and cover utils."""

from __future__ import annotations

import os
import shutil
import subprocess
import uuid
from pathlib import Path

from mutagen.flac import FLAC, Picture
from mutagen.id3 import (
    ID3,
    TALB,
    TCMP,
    TCON,
    TDRC,
    TPE1,
    TPE2,
    TPUB,
    TSO2,
    TSOP,
    TXXX,
    ID3NoHeaderError,
)
from mutagen.mp4 import MP4, MP4FreeForm
from PIL import Image


class InsufficientPaddingError(RuntimeError):
    """Raised when a FLAC file lacks enough PADDING bytes for an in-place tag write."""


def assert_safe_music_target(path: Path, allowed_roots: list[Path]) -> Path:
    """Enforce that path resolves strictly inside an allowed link/music target root."""
    resolved = path.resolve(strict=False)
    norm_posix = resolved.as_posix().lower()
    if "/media/music" in norm_posix:
        raise PermissionError(f"Refusing write inside source /media/music path: {path}")
    roots = [r.resolve(strict=False) for r in allowed_roots]
    if not any(resolved != r and resolved.is_relative_to(r) for r in roots):
        raise PermissionError(f"Path outside allowed link/music roots: {path}")
    return resolved


def check_drive_headroom(drives: list[str], min_free_gb: float = 850.0) -> dict[str, int]:
    """Verify every drive meets the free-space safety floor before CoW/tag/cover writes."""
    if min_free_gb <= 0:
        return {}
    min_bytes = int(min_free_gb * (1024**3))
    free_map: dict[str, int] = {}
    for drv in drives:
        usage = shutil.disk_usage(drv)
        free = int(usage.free if hasattr(usage, "free") else usage[2])
        if free < min_bytes:
            free_gb = free / (1024**3)
            raise RuntimeError(
                f"Drive {drv} free space {free_gb:.1f} GiB is below safety floor {min_free_gb:.1f} GiB"
            )
        free_map[drv] = free
    return free_map


def break_cow_if_needed(
    path: Path,
    allowed_roots: list[Path],
    *,
    require_reflink: bool = True,
) -> bool:
    """Break PT hardlink via Btrfs reflink (or copy2 fallback) before mutating audio tags."""
    assert_safe_music_target(path, allowed_roots)
    orig_stat = os.stat(path)
    if orig_stat.st_nlink <= 1:
        return False

    tmp = path.with_name(f".{path.name}.cowtmp.{os.getpid()}.{uuid.uuid4().hex[:8]}")
    try:
        if require_reflink:
            proc = subprocess.run(
                ["cp", "--reflink=always", "--preserve=mode,timestamps", str(path), str(tmp)],
                capture_output=True,
                text=True,
                check=False,
            )
            if proc.returncode != 0:
                raise RuntimeError(f"cp --reflink=always failed ({proc.returncode}): {proc.stderr.strip()}")
        else:
            shutil.copy2(path, tmp)

        tmp_stat = os.stat(tmp)
        if tmp_stat.st_nlink != 1 or (tmp_stat.st_dev, tmp_stat.st_ino) == (
            orig_stat.st_dev,
            orig_stat.st_ino,
        ):
            raise RuntimeError(f"CoW clone did not produce an isolated inode for {path}")
        os.replace(tmp, path)
    except Exception:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
        raise
    return True


def _flac_header_and_audio_offset(path: Path) -> tuple[int, int, int, int]:
    try:
        with path.open("rb") as fh:
            head = fh.read(4)
            if head[:3] == b"ID3":
                fh.seek(6)
                sz_bytes = fh.read(4)
                if len(sz_bytes) < 4:
                    return (-1, -1, -1, -1)
                id3_size = (
                    ((sz_bytes[0] & 0x7F) << 21)
                    | ((sz_bytes[1] & 0x7F) << 14)
                    | ((sz_bytes[2] & 0x7F) << 7)
                    | (sz_bytes[3] & 0x7F)
                )
                fh.seek(10 + id3_size)
                head = fh.read(4)
            if head != b"fLaC":
                return (-1, -1, -1, -1)
            header_end = fh.tell()
            vc_bytes = 0
            pad_bytes = 0
            while True:
                blk_hdr = fh.read(4)
                if len(blk_hdr) < 4:
                    return (-1, -1, -1, -1)
                is_last = bool(blk_hdr[0] & 0x80)
                btype = blk_hdr[0] & 0x7F
                blen = int.from_bytes(blk_hdr[1:4], "big")
                if btype == 4:
                    vc_bytes += blen
                elif btype == 1:
                    pad_bytes += blen
                fh.seek(blen, os.SEEK_CUR)
                if is_last:
                    audio_offset = fh.tell()
                    return (header_end, vc_bytes, pad_bytes, audio_offset)
    except OSError:
        return (-1, -1, -1, -1)


def flac_padding_info(path: Path) -> tuple[int, int, int]:
    """Return `(vorbis_comment_bytes, padding_bytes, audio_offset)` or `(-1, -1, -1)`."""
    _, vc_bytes, pad_bytes, audio_offset = _flac_header_and_audio_offset(path)
    return (vc_bytes, pad_bytes, audio_offset)


def _probe_flac_padding_left(audio: FLAC, path: Path) -> int:
    header_end, _, _, audio_offset = _flac_header_and_audio_offset(path)
    if header_end < 0 or audio_offset < header_end:
        return -1
    available = audio_offset - header_end
    from mutagen.flac import MetadataBlock

    captured: list[int] = [-1]

    def _capture(info: object) -> int:
        captured[0] = int(getattr(info, "padding", -1))
        return 0

    MetadataBlock._writeblocks(audio.metadata_blocks, available, 0, _capture)
    return captured[0]


def _normalize_vorbis_updates(tag_updates: dict[str, list[str]]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for key, vals in tag_updates.items():
        clean = [str(v).strip() for v in vals if str(v).strip()]
        if clean:
            out[key.lower()] = clean
    return out


def save_flac_inplace_checked(
    path: Path,
    tag_updates: dict[str, list[str]],
    allowed_roots: list[Path],
    *,
    delete_keys: set[str] | None = None,
    allow_rewrite: bool = False,
    dry_run: bool = False,
    require_reflink: bool = True,
) -> str:
    """Safely update FLAC Vorbis Comments using PADDING in place unless rewrite is permitted."""
    assert_safe_music_target(path, allowed_roots)
    _, _, pre_offset = flac_padding_info(path)
    if pre_offset < 0:
        return "invalid_flac"

    norm_updates = _normalize_vorbis_updates(tag_updates)
    del_keys = {k.lower() for k in (delete_keys or set()) if k} - set(norm_updates.keys())
    audio = FLAC(path)
    if audio.tags is None:
        audio.add_tags()

    changed = False
    for key, vals in norm_updates.items():
        existing = [str(x).strip() for x in (audio.get(key) or []) if str(x).strip()]
        if existing != vals:
            changed = True
            audio[key] = vals
    for dk in del_keys:
        if dk in audio:
            changed = True
            del audio[dk]
    if not changed:
        return "unchanged"

    pad_left = _probe_flac_padding_left(audio, path)
    if pad_left < 0 and not allow_rewrite:
        return "skipped_low_padding"

    if dry_run:
        return "would_update_inplace" if pad_left >= 0 else "would_rewrite_padded"

    break_cow_if_needed(path, allowed_roots, require_reflink=require_reflink)

    fresh = FLAC(path)
    if fresh.tags is None:
        fresh.add_tags()
    for key, vals in norm_updates.items():
        fresh[key] = vals
    for dk in del_keys:
        fresh.pop(dk, None)

    if pad_left >= 0:
        fresh.save(padding=lambda info: max(0, info.padding))
        _, _, post_offset = flac_padding_info(path)
        if post_offset != pre_offset:
            raise RuntimeError(
                f"FLAC in-place save shifted audio offset ({pre_offset} -> {post_offset}) on {path}"
            )
        return "updated_inplace"

    fresh.save(padding=lambda _info: 4096)
    return "rewritten_padded"


def _set_id3_text(id3: ID3, frame_id: str, factory: type, value: str | None) -> bool:
    if value is None or not value.strip():
        return False
    clean = value.strip()
    existing = id3.get(frame_id)
    if existing is not None and [str(x) for x in getattr(existing, "text", [])] == [clean]:
        return False
    id3[frame_id] = factory(encoding=3, text=clean)
    return True


def _set_id3_txxx(id3: ID3, desc: str, value: str | None) -> bool:
    if value is None or not value.strip():
        return False
    clean = value.strip()
    key = f"TXXX:{desc}"
    existing = id3.get(key)
    if existing is not None and [str(x) for x in getattr(existing, "text", [])] == [clean]:
        return False
    id3[key] = TXXX(encoding=3, desc=desc, text=clean)
    return True


def _set_id3_txxx_list(id3: ID3, desc: str, values: list[str] | None) -> bool:
    clean = [str(v).strip() for v in (values or []) if str(v).strip()]
    if not clean:
        return False
    key = f"TXXX:{desc}"
    existing = id3.get(key)
    if existing is not None and [str(x) for x in getattr(existing, "text", [])] == clean:
        return False
    id3[key] = TXXX(encoding=3, desc=desc, text=clean)
    return True


def _set_mp4_text(mp4: MP4, atom: str, value: str | None) -> bool:
    if value is None or not value.strip():
        return False
    clean = value.strip()
    if mp4.get(atom) == [clean]:
        return False
    mp4[atom] = [clean]
    return True


def _set_mp4_freeform(mp4: MP4, name: str, value: str | None) -> bool:
    if value is None or not value.strip():
        return False
    atom = f"----:com.apple.iTunes:{name}"
    raw = value.strip().encode("utf-8")
    existing = mp4.get(atom)
    if existing and bytes(existing[0]) == raw:
        return False
    mp4[atom] = [MP4FreeForm(raw)]
    return True


def _set_mp4_freeform_list(mp4: MP4, name: str, values: list[str] | None) -> bool:
    clean = [str(v).strip().encode("utf-8") for v in (values or []) if str(v).strip()]
    if not clean:
        return False
    atom = f"----:com.apple.iTunes:{name}"
    existing = mp4.get(atom)
    if existing and [bytes(x) for x in existing] == clean:
        return False
    mp4[atom] = [MP4FreeForm(raw) for raw in clean]
    return True


def save_mp3_or_m4a_tags(
    path: Path,
    *,
    allowed_roots: list[Path],
    album: str | None = None,
    album_artist: str | None = None,
    album_artist_sort: str | None = None,
    artist: str | None = None,
    artist_sort: str | None = None,
    artists_multi: list[str] | None = None,
    date: str | None = None,
    genre: str | None = None,
    catalog_number: str | None = None,
    label: str | None = None,
    compilation: bool | None = None,
    release_type: str | None = None,
    mb_album_id: str | None = None,
    mb_release_group_id: str | None = None,
    mb_artist_id: str | None = None,
    mb_track_artist_id: str | None = None,
    delete_txxx: set[str] | None = None,
    dry_run: bool = False,
    require_reflink: bool = True,
) -> bool:
    """Safely update ID3 (MP3) or MP4/M4A atoms inside allowlisted link/music directories."""
    assert_safe_music_target(path, allowed_roots)
    ext = path.suffix.lower()
    del_txxx = {d.strip() for d in (delete_txxx or set()) if d.strip()}

    if ext == ".mp3":
        try:
            id3 = ID3(path)
        except ID3NoHeaderError:
            id3 = ID3()

        changed = False
        changed |= _set_id3_text(id3, "TALB", TALB, album)
        changed |= _set_id3_text(id3, "TPE2", TPE2, album_artist)
        changed |= _set_id3_text(id3, "TSO2", TSO2, album_artist_sort)
        changed |= _set_id3_text(id3, "TPE1", TPE1, artist)
        changed |= _set_id3_text(id3, "TSOP", TSOP, artist_sort)
        changed |= _set_id3_text(id3, "TDRC", TDRC, date)
        changed |= _set_id3_text(id3, "TCON", TCON, genre)
        changed |= _set_id3_text(id3, "TPUB", TPUB, label)
        if compilation is not None:
            changed |= _set_id3_text(id3, "TCMP", TCMP, "1" if compilation else "0")
        changed |= _set_id3_txxx(id3, "CATALOGNUMBER", catalog_number)
        changed |= _set_id3_txxx(id3, "MusicBrainz Album Type", release_type)
        changed |= _set_id3_txxx(id3, "MusicBrainz Album Id", mb_album_id)
        changed |= _set_id3_txxx(id3, "MusicBrainz Release Group Id", mb_release_group_id)
        changed |= _set_id3_txxx(id3, "MusicBrainz Album Artist Id", mb_artist_id)
        changed |= _set_id3_txxx(id3, "MusicBrainz Artist Id", mb_track_artist_id)
        changed |= _set_id3_txxx_list(id3, "ARTISTS", artists_multi)
        for desc in del_txxx:
            key = f"TXXX:{desc}"
            if key in id3:
                del id3[key]
                changed = True

        if not changed:
            return False
        if dry_run:
            return True
        break_cow_if_needed(path, allowed_roots, require_reflink=require_reflink)
        id3.save(path, v2_version=3)
        return True

    if ext in {".m4a", ".mp4"}:
        mp4 = MP4(path)
        if mp4.tags is None:
            mp4.add_tags()
        changed = False
        changed |= _set_mp4_text(mp4, "\xa9alb", album)
        changed |= _set_mp4_text(mp4, "aART", album_artist)
        changed |= _set_mp4_text(mp4, "soaa", album_artist_sort)
        changed |= _set_mp4_text(mp4, "\xa9ART", artist)
        changed |= _set_mp4_text(mp4, "soar", artist_sort)
        changed |= _set_mp4_text(mp4, "\xa9day", date)
        changed |= _set_mp4_text(mp4, "\xa9gen", genre)
        if compilation is not None and mp4.get("cpil") != compilation:
            mp4["cpil"] = compilation
            changed = True
        changed |= _set_mp4_freeform(mp4, "CATALOGNUMBER", catalog_number)
        changed |= _set_mp4_freeform(mp4, "LABEL", label)
        changed |= _set_mp4_freeform(mp4, "MusicBrainz Album Type", release_type)
        changed |= _set_mp4_freeform(mp4, "MusicBrainz Album Id", mb_album_id)
        changed |= _set_mp4_freeform(mp4, "MusicBrainz Release Group Id", mb_release_group_id)
        changed |= _set_mp4_freeform(mp4, "MusicBrainz Album Artist Id", mb_artist_id)
        changed |= _set_mp4_freeform(mp4, "MusicBrainz Artist Id", mb_track_artist_id)
        changed |= _set_mp4_freeform_list(mp4, "ARTISTS", artists_multi)
        for desc in del_txxx:
            atom = f"----:com.apple.iTunes:{desc}"
            if atom in mp4:
                del mp4[atom]
                changed = True

        if not changed:
            return False
        if dry_run:
            return True
        break_cow_if_needed(path, allowed_roots, require_reflink=require_reflink)
        mp4.save()
        return True

    return False


def _save_pil_rgb_jpeg(img: Image.Image, dst_jpg: Path, max_px: int, quality: int = 90) -> bool:
    if img.mode not in ("RGB", "L"):
        img = img.convert("RGB")
    elif img.mode == "L":
        img = img.convert("RGB")
    w, h = img.size
    if w < 10 or h < 10:
        return False
    if max(w, h) > max_px:
        img.thumbnail((max_px, max_px), Image.Resampling.LANCZOS)
    dst_jpg.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst_jpg.with_name(f".{dst_jpg.stem}.tmp.{uuid.uuid4().hex[:8]}{dst_jpg.suffix}")
    img.save(tmp, format="JPEG", quality=quality, optimize=True)
    os.replace(tmp, dst_jpg)
    return True


def validate_and_resize_cover(
    src_path: Path,
    dst_jpg: Path,
    *,
    max_px: int = 1600,
    max_bytes: int = 18_000_000,
    quality: int = 90,
) -> bool:
    """Validate an artwork image, downscale to max_px, and atomically write JPEG."""
    if not src_path.is_file():
        return False
    if src_path.stat().st_size > max_bytes or src_path.stat().st_size < 100:
        return False
    try:
        with Image.open(src_path) as im:
            im.load()
            return _save_pil_rgb_jpeg(im, dst_jpg, max_px=max_px, quality=quality)
    except Exception:
        return False


def extract_embedded_flac_cover(
    src_dir: Path,
    dst_jpg: Path,
    *,
    max_px: int = 1600,
) -> bool:
    """Extract embedded front cover image from FLAC files in src_dir to dst_jpg."""
    if not src_dir.is_dir():
        return False
    import io

    best_data: bytes | None = None
    for flac_path in sorted(src_dir.glob("*.flac")):
        try:
            audio = FLAC(flac_path)
            pics = list(audio.pictures or [])
            if not pics:
                continue
            front = next((p for p in pics if isinstance(p, Picture) and p.type == 3), pics[0])
            if front.data:
                best_data = front.data
                break
        except Exception:
            continue

    if not best_data:
        return False
    try:
        with Image.open(io.BytesIO(best_data)) as im:
            im.load()
            return _save_pil_rgb_jpeg(im, dst_jpg, max_px=max_px)
    except Exception:
        return False
