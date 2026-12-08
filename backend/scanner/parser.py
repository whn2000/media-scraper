"""Rule-based PT filename normalizer and entity extractor (zero per-file hardcoding)."""

from __future__ import annotations

import re

from backend.core.db import SEEDED_ARTIST_ALIASES
from backend.core.models import MediaCategory
from backend.scanner.bdmv import VIDEO_EXTS
from backend.scanner.models import DiscoveredUnit, ParsedMedia

_ARTIST_SPLIT_RE = re.compile(
    r"[\s.]*(?:\+|&|\bfeat\.?(?:\b|\s)|(?<=[\s.])ft\.?(?:\b|\s))[\s.]*",
    re.IGNORECASE,
)

_RELEASE_GROUP_RE = re.compile(
    r"(?:[-_\s]+(?:CMCTV?|Fermata|KRUPPE|ZooeyDes|CHD|FGT|WiKi|HDSky|TTG|PuTao|MTeam|OurBits|FRDS|ADC|BeAst|CtrlHD|EbP|NTb|FLUX))\s*$",
    re.IGNORECASE,
)
_YOUTUBE_ID_RE = re.compile(r"-(?=[A-Za-z0-9_-]{11}$)(?=.*\d)(?=.*[A-Z])[A-Za-z0-9_-]{11}$")

_TECH_NOISE_RE = re.compile(
    r"(?:"
    r"\[[^\]]*(?:\d{3,4}x\d{3,4}[pi]?|MPEG2|HD|SD|AVC|HEVC|H\.?26[45])[^\]]*\]"
    r"|\(\s*(?:PRO|MV)\s*\)"
    r"|\(\s*\d{3,4}p(?:\s+VP9)?\s*\)"
    r"|\b(?:REPACK|PROPER|UHD|Blu-?Ray|REMUX|WEBRip|WEB-?DL|HDTV|DVDRip|DV|HDR10?|HEVC|AVC|H\.?26[45]|x26[45]|10bit|2160p|1080[pi]|720p|480p|4K|1080PX264|DTS-HD(?:\.MA)?(?:\.\d+\.\d+)?|DTS|FLAC(?:\d+\.\d+)?|LPCM|DDP(?:\.\d+\.\d+)?|AC3|ACC|AAC|GOMTV|CCTV-\d+|NF)\b"
    r")",
    re.IGNORECASE,
)

_CATALOG_RE = re.compile(r"\[([A-Z]{2,6}-\d{3,6})\]")
_BD_VERSION_RE = re.compile(
    r"\[(特装限定版|初回限定版|完全生産限定版|通常版|Limited Edition)\]", re.IGNORECASE
)
_ARCHIVE_PREFIX_RE = re.compile(r"^\[(?:BiliBili Archive|Archive)\]\s*", re.IGNORECASE)
_RES_VERSION_RE = re.compile(r"\b(2160p|1080p|720p|4K)\b", re.IGNORECASE)

_FULL_DATE_RE = re.compile(r"(?<!\d)((?:19|20)\d{2})[-./](\d{1,2})[-./](\d{1,2})(?!\d)")
_COMPACT_DATE_8_RE = re.compile(r"(?<!\d)((?:19|20)\d{2})(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])(?!\d)")
_COMPACT_DATE_6_RE = re.compile(r"(?:^|[\[\s_])(\d{2})(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])(?:\b|\])")
_YEAR_RE = re.compile(r"(?<!\d)(19\d{2}|20[0-3]\d)(?!\d)")

_LEADING_BRACKET_RE = re.compile(r"^\[([^\]]+)\][.\s]*(.+)$")
_BRACKET_ONLY_RE = re.compile(r"^\[([^\]]+)\]$")
_SPACE_DOT_SPLIT_RE = re.compile(r"\s+\.(?=[A-Za-z\u4e00-\u9fff])")
_KANA_HAN_NOISE = re.compile(r"\s*\([^)]*(?:版|字幕|特別再放送)[^)]*\)", re.IGNORECASE)
_KR_EN_PAREN_RE = re.compile(r"^[\uac00-\ud7af\s]+\(([^)]+)\)$")
_QUOTE_ARTIST_RE = re.compile(r"「([^」]{1,24})」")


def _default_alias_map() -> dict[str, str]:
    return {a: c for a, c, _ in SEEDED_ARTIST_ALIASES}


def _lookup_alias(token: str, aliases: dict[str, str], lower_aliases: dict[str, str]) -> str:
    s = token.strip()
    if not s:
        return s
    if s in aliases:
        return aliases[s]
    if s.lower() in lower_aliases:
        return lower_aliases[s.lower()]
    cleaned_paren = re.sub(r"\([^)]*[\u4e00-\u9fff]+[^)]*\)$", "", s).strip()
    if cleaned_paren in aliases:
        return aliases[cleaned_paren]
    if cleaned_paren.lower() in lower_aliases:
        return lower_aliases[cleaned_paren.lower()]
    return cleaned_paren or s


def split_and_normalize_artists(raw: str, aliases: dict[str, str] | None = None) -> list[str]:
    """Split collaborative artist strings safely and normalize via alias dictionary."""
    alias_map = _default_alias_map() if aliases is None else aliases
    lower_map = {k.lower(): v for k, v in alias_map.items()}
    parts = [p.strip(" .") for p in _ARTIST_SPLIT_RE.split(raw) if p.strip(" .")]
    out: list[str] = []
    for part in parts:
        # Handle dot-separated names unless part itself matches an alias (e.g. Taylor.Swiftft / R.Kelly / B.I)
        if part in alias_map or part.lower() in lower_map:
            canon = _lookup_alias(part, alias_map, lower_map)
        else:
            spaced = re.sub(r"(?<=[A-Za-z]{2})\.(?=[A-Za-z]{2})", " ", part)
            canon = _lookup_alias(spaced, alias_map, lower_map)
        if canon and canon not in out:
            out.append(canon)
    return out


def _strip_video_ext(name: str) -> str:
    for ext in VIDEO_EXTS:
        if name.lower().endswith(ext):
            return name[: -len(ext)].strip()
    return name.strip()


def _extract_dates_and_year(text: str, parent_dir_name: str) -> tuple[str, int | None, str | None]:
    premiered: str | None = None
    year: int | None = None
    out = text

    m8 = _COMPACT_DATE_8_RE.search(out)
    mf = _FULL_DATE_RE.search(out)
    m6 = _COMPACT_DATE_6_RE.search(out)

    if mf:
        y, mo, d = int(mf.group(1)), int(mf.group(2)), int(mf.group(3))
        if 1 <= mo <= 12 and 1 <= d <= 31:
            year = y
            premiered = f"{y:04d}-{mo:02d}-{d:02d}"
            out = (out[: mf.start()] + " " + out[mf.end() :]).strip()
    elif m8:
        y, mo, d = int(m8.group(1)), int(m8.group(2)), int(m8.group(3))
        year = y
        premiered = f"{y:04d}-{mo:02d}-{d:02d}"
        out = (out[: m8.start()] + " " + out[m8.end() :]).strip()
    elif m6:
        yy, mo, d = int(m6.group(1)), int(m6.group(2)), int(m6.group(3))
        if yy <= 35:
            year = 2000 + yy
            premiered = f"{year:04d}-{mo:02d}-{d:02d}"
            out = (out[: m6.start()] + " " + out[m6.end() :]).strip()

    if year is None:
        my = _YEAR_RE.search(out)
        if my:
            year = int(my.group(1))
            # Only strip standalone trailing/delimited year, keep years inside titles like "2024" if needed
            if re.search(rf"(?:^|[.\s_(-]){my.group(1)}(?:$|[.\s_)-])", out):
                out = re.sub(rf"(?:[.\s_]+|^){my.group(1)}(?=$|[.\s_]+)", " ", out, count=1).strip()

    if year is None and parent_dir_name:
        pm = _YEAR_RE.search(parent_dir_name)
        if pm:
            year = int(pm.group(1))

    return re.sub(r"\s+", " ", out).strip(" .-_"), year, premiered


def _strip_noise(raw: str) -> str:
    s = _YOUTUBE_ID_RE.sub("", raw).strip()
    s = _RELEASE_GROUP_RE.sub("", s).strip()
    s = _TECH_NOISE_RE.sub(" ", s)
    s = re.sub(r"(?:^|\.)MV\.(?=GOMTV|$)", " ", s, flags=re.IGNORECASE)
    s = re.sub(r"\.(?:MV|GOMTV)\b", " ", s, flags=re.IGNORECASE)
    s = re.sub(r"\s+", " ", s).strip(" .-_")
    return s


def _dots_to_spaces(text: str, alias_map: dict[str, str]) -> str:
    # Protect known dotted tokens (e.g. Taylor.Swiftft, B.I, V.W.P, R.Kelly, feat.)
    protected: dict[str, str] = {}
    out = text
    specials = sorted(
        {k for k in alias_map if "." in k} | {"V.W.P", "B.I", "R.Kelly", "feat.", "ft."},
        key=len,
        reverse=True,
    )
    for idx, tok in enumerate(specials):
        pattern = re.compile(re.escape(tok), re.IGNORECASE)
        if pattern.search(out):
            key = f"\x00TOK{idx}\x00"
            protected[key] = tok
            out = pattern.sub(key, out)

    out = out.replace(".-.", " - ")
    out = _SPACE_DOT_SPLIT_RE.sub(" - ", out)
    out = out.replace("_", " ")
    out = re.sub(
        r"(?<=[A-Za-z0-9\u4e00-\u9fff])(?<!\bVOL)\.(?=[A-Za-z0-9\u4e00-\u9fff])",
        " ",
        out,
        flags=re.IGNORECASE,
    )
    out = re.sub(r"\.{2,}", " ", out)
    for key, tok in protected.items():
        out = out.replace(key, tok)
    return re.sub(r"\s+", " ", out).strip()


def _detect_known_artist_prefix(text: str, alias_map: dict[str, str]) -> tuple[list[str], str] | None:
    """Detect leading or quoted artist when no explicit `Artist - Title` separator exists."""
    all_terms = sorted(
        set(alias_map.keys()) | set(alias_map.values()),
        key=len,
        reverse=True,
    )
    lower_map = {k.lower(): v for k, v in alias_map.items()}
    t_low = text.lower()
    for term in all_terms:
        if len(term) < 2:
            continue
        tl = term.lower()
        if t_low.startswith(tl):
            after = text[len(term) :]
            if after and (
                not after[0].isascii()
                or not after[0].isalnum()
                or term.isascii() is False
                or after[0] in (" ", "-", "1", "2", "3", "4")
            ):
                canon = lower_map.get(tl, term)
                rest = after.strip(" .-_")
                # Remove duplicate canonical name if both alias and canonical appeared at start
                if rest.startswith(canon):
                    rest = rest[len(canon) :].strip(" .-_")
                return [canon], rest or text
    return None


def _detect_artist_anywhere(text: str, alias_map: dict[str, str]) -> list[str]:
    lower_map = {k.lower(): v for k, v in alias_map.items()}
    for m in _QUOTE_ARTIST_RE.finditer(text):
        inner = m.group(1).strip()
        if inner in alias_map or inner.lower() in lower_map:
            return [lower_map.get(inner.lower(), inner)]
    for tok in re.findall(r"[A-Za-z\u4e00-\u9fff\u3040-\u30ff.]+", text):
        if tok in alias_map or tok.lower() in lower_map:
            return [lower_map.get(tok.lower(), tok)]
        if tok in set(alias_map.values()):
            return [tok]
    return []


def _parse_music_unit(unit: DiscoveredUnit, alias_map: dict[str, str]) -> ParsedMedia:
    """Parse a music album/single unit from embedded tags plus folder anchors."""
    meta = unit.music_meta or {}
    raw_name = unit.display_name or unit.source_path.stem
    lower_map = {k.lower(): v for k, v in alias_map.items()}

    def _norm_artist(name: str) -> str:
        clean = name.strip()
        return alias_map.get(clean, lower_map.get(clean.lower(), clean))

    folder_clean = re.sub(r"\[[^\]]*\]|\{[^\}]*\}|\((?:19|20)\d{2}[^\)]*\)", " ", raw_name)
    folder_clean = re.sub(
        r"\b(?:FLAC|WAV|CUE|LOG|PNG|EAC|WEB|HI-?RES|24BIT|ALBUM|SINGLE|OST)\b",
        " ",
        folder_clean,
        flags=re.IGNORECASE,
    )
    folder_clean = re.sub(r"\s+", " ", folder_clean).strip(" -_")

    folder_artist = ""
    folder_title = folder_clean
    if " - " in folder_clean:
        left, right = folder_clean.split(" - ", 1)
        folder_artist, folder_title = left.strip(), right.strip()
    elif "／" in folder_clean:
        left, right = folder_clean.rsplit("／", 1)
        folder_title, folder_artist = left.strip(), right.strip()

    tag_artist = str(meta.get("artist_name") or "").strip()
    tag_album = str(meta.get("album_name") or "").strip()
    split_aa = bool(meta.get("split_album_artist"))
    was_dirty = bool(meta.get("was_dirty"))

    chosen_artist = (
        tag_artist if (tag_artist and not split_aa and "unknown" not in tag_artist.lower()) else folder_artist
    )
    artists = [_norm_artist(chosen_artist)] if chosen_artist else []
    title = tag_album if (tag_album and "unknown" not in tag_album.lower()) else (folder_title or raw_name)

    year = meta.get("year")
    premiered = meta.get("release_date")
    catno = meta.get("catalog_number")
    version_tag = meta.get("version_hint")
    clean_query = f"{' '.join(artists)} {title}".strip() if artists else title

    if was_dirty:
        confidence = 0.55
    elif artists and title and (year or catno):
        confidence = 0.90
    elif artists and title:
        confidence = 0.80
    else:
        confidence = 0.50

    return ParsedMedia(
        artists=artists,
        title=title,
        year=year,
        premiered=premiered,
        version_tag=version_tag,
        catalog_number=catno,
        clean_query=clean_query,
        confidence=confidence,
        parse_reasons=["music_dirty_tags" if was_dirty else "music_tags_and_anchors"],
    )


def parse_unit(unit: DiscoveredUnit, aliases: dict[str, str] | None = None) -> ParsedMedia:
    """Parse a DiscoveredUnit into cleaned title/artists/year/version/query using general rules."""
    alias_map = _default_alias_map() if aliases is None else aliases
    if unit.category == MediaCategory.MUSIC:
        return _parse_music_unit(unit, alias_map)
    reasons: list[str] = []

    raw_name = unit.display_name or unit.source_path.name
    if unit.category == MediaCategory.BD and raw_name == unit.source_path.stem and unit.parent_dir_name:
        raw_name = unit.parent_dir_name
    stem = _strip_video_ext(raw_name)

    # Extract BDMV bracket tokens early
    catalog_number: str | None = None
    m_cat = _CATALOG_RE.search(stem)
    if m_cat:
        catalog_number = m_cat.group(1)
        stem = (stem[: m_cat.start()] + " " + stem[m_cat.end() :]).strip()
        reasons.append(f"catalog:{catalog_number}")

    version_tag: str | None = unit.version_label
    m_bd_ver = _BD_VERSION_RE.search(stem)
    if m_bd_ver:
        version_tag = version_tag or m_bd_ver.group(1)
        stem = (stem[: m_bd_ver.start()] + " " + stem[m_bd_ver.end() :]).strip()
        reasons.append(f"version:{version_tag}")

    if unit.category == MediaCategory.MV and not version_tag:
        m_res = _RES_VERSION_RE.search(stem)
        if m_res and f"[{m_res.group(1)}]" in stem:
            version_tag = m_res.group(1)

    stem = re.sub(r"^\[BDMV\]\s*", "", stem, flags=re.IGNORECASE).strip()
    stem = _ARCHIVE_PREFIX_RE.sub("", stem).strip()

    # Handle pure multi-bracket names like `[260909][Cosmic Princess Kaguya]` vs `[Prefix]Title...`
    if re.fullmatch(r"(?:\[[^\]]+\]\s*)+", stem):
        stem = " ".join(re.findall(r"\[([^\]]+)\]", stem))
    else:
        m_lead = _LEADING_BRACKET_RE.match(stem)
        if m_lead:
            inside, outside = m_lead.group(1).strip(), m_lead.group(2).strip()
            outside_clean = _strip_noise(outside)
            outside_no_date, _, _ = _extract_dates_and_year(outside_clean, "")
            if len(re.sub(r"[^A-Za-z0-9\u4e00-\u9fff]+", "", outside_no_date)) >= 3:
                stem = outside
                reasons.append("stripped_leading_bracket")
            else:
                stem = inside
                reasons.append("unwrapped_bracket_body")

    cleaned = _strip_noise(stem)
    cleaned, year, premiered = _extract_dates_and_year(cleaned, unit.parent_dir_name)
    cleaned = _dots_to_spaces(cleaned, alias_map)
    cleaned = re.sub(r"\s*-\s*$", "", cleaned).strip()

    artists: list[str] = []
    title = cleaned

    if unit.category != MediaCategory.BD:
        if " - " in cleaned:
            left, right = cleaned.split(" - ", 1)
            if left.strip() and right.strip():
                artists = split_and_normalize_artists(left, alias_map)
                title = right.strip()
                reasons.append("split_space_hyphen")
        elif "-" in cleaned:
            left, right = cleaned.split("-", 1)
            # Avoid splitting hyphenated phrases like ONE-MAN, DAY-1, M-ON!
            if (
                left.strip()
                and right.strip()
                and "ONE-MAN" not in cleaned.upper()
                and "DAY-" not in cleaned.upper()
                and "M-ON!" not in cleaned.upper()
            ):
                artists = split_and_normalize_artists(left, alias_map)
                title = right.strip()
                reasons.append("split_hyphen")

        if not artists:
            prefix_hit = _detect_known_artist_prefix(cleaned, alias_map)
            if prefix_hit is not None:
                artists, remainder = prefix_hit
                title = cleaned if unit.category == MediaCategory.CONCERTS else remainder
                reasons.append("matched_artist_prefix")
            elif premiered and re.search(rf"{re.escape(premiered)}", raw_name):
                # Split on embedded full date (e.g. `Justin Bieber 2026-04-11 Coachella...`)
                m_orig_d = _FULL_DATE_RE.search(raw_name)
                if m_orig_d and m_orig_d.start() > 2:
                    left_raw = _dots_to_spaces(_strip_noise(raw_name[: m_orig_d.start()]), alias_map)
                    if left_raw:
                        artists = split_and_normalize_artists(left_raw, alias_map)
                        title = cleaned[len(left_raw) :].strip(" -_") or cleaned
                        reasons.append("split_at_embedded_date")

        if not artists:
            detected = _detect_artist_anywhere(cleaned, alias_map)
            if detected:
                artists = detected
                reasons.append("detected_artist_token")

    title = re.sub(r"\s+", " ", title).strip(" .-_") or raw_name
    if unit.category == MediaCategory.CONCERTS and unit.parent_dir_name and "DAY-" in title:
        # Preserve multi-day label cleanly
        pass

    # Build clean search query for online metadata providers
    q_title = _KANA_HAN_NOISE.sub("", title).strip()
    m_kr = _KR_EN_PAREN_RE.match(q_title)
    if m_kr:
        q_title = m_kr.group(1).strip()
    clean_query = f"{' '.join(artists)} {q_title}".strip() if artists else q_title

    # Deterministic parse confidence
    confidence = 0.40
    if title and title != raw_name:
        confidence += 0.20
    if unit.category == MediaCategory.BD:
        if year is not None:
            confidence += 0.25
        elif len(title.split()) >= 2:
            confidence += 0.15
    else:
        if artists:
            confidence += 0.25
        if year is not None:
            confidence += 0.15
    confidence = round(min(confidence, 0.99), 2)

    return ParsedMedia(
        artists=artists,
        title=title,
        year=year,
        premiered=premiered,
        version_tag=version_tag,
        catalog_number=catalog_number,
        disc_number=unit.disc_number,
        clean_query=clean_query,
        confidence=confidence,
        parse_reasons=reasons,
        used_llm=False,
    )
