"""Bilingual synced .lrc lyrics alignment and waterfall fetcher (NetEase + LRCLIB)."""

from __future__ import annotations

import difflib
import re
import unicodedata

import httpx

from backend.providers.http_client import ProviderHttpClient
from backend.providers.netease import is_valid_netease_payload, is_valid_netease_result

_NETEASE_SEARCH_URL = "https://music.163.com/api/search/get/web"
_NETEASE_LYRIC_URL = "https://music.163.com/api/song/lyric"
_LRCLIB_GET_URL = "https://lrclib.net/api/get"
_LRCLIB_SEARCH_URL = "https://lrclib.net/api/search"
_NETEASE_HEADERS = {"Referer": "https://music.163.com/"}

_LRC_LINE_RE = re.compile(r"^((?:\[\d{2}:\d{2}(?:\.\d{1,3})?\])+)(.*)$")
_TS_RE = re.compile(r"\[(\d{2}):(\d{2})(?:\.(\d{1,3}))?\]")
_INSTRUMENTAL_RE = re.compile(
    r"(?:off\s*vocal|instrumental|inst\.?\b|karaoke|カラオケ|less\s*vocal|\(inst\)|-instrumental-)",
    re.IGNORECASE,
)
_CREDIT_LINE_RE = re.compile(
    r"^(?:作词|作曲|编曲|词|曲|演唱|制作|混音|母带|监制|和声|吉他|贝斯|鼓|弦乐|"
    r"lyrics?\s*by|composed?\s*by|arranged?\s*by|produced?\s*by)\s*[:：]",
    re.IGNORECASE,
)


def _norm_text(s: str) -> str:
    txt = unicodedata.normalize("NFKC", s or "").lower()
    return re.sub(r"\s+", " ", txt).strip()


def _sim(a: str, b: str) -> float:
    na, nb = _norm_text(a), _norm_text(b)
    if not na or not nb:
        return 0.0
    return difflib.SequenceMatcher(None, na, nb).ratio()


def is_instrumental_track(title: str) -> bool:
    """Return True if a track title indicates an instrumental/karaoke version."""
    return bool(_INSTRUMENTAL_RE.search(title or ""))


def _parse_lrc_rows(raw_lrc: str) -> list[tuple[int, str, str]]:
    rows: list[tuple[int, str, str]] = []
    for line in (raw_lrc or "").splitlines():
        m = _LRC_LINE_RE.match(line.strip())
        if not m:
            continue
        tags_str, text = m.group(1), m.group(2).strip()
        for ts_m in _TS_RE.finditer(tags_str):
            mm, ss = int(ts_m.group(1)), int(ts_m.group(2))
            frac = ts_m.group(3) or "0"
            ms_part = int(frac.ljust(3, "0")[:3])
            ms = (mm * 60 + ss) * 1000 + ms_part
            canonical_ts = f"[{mm:02d}:{ss:02d}.{ms_part // 10:02d}]"
            rows.append((ms, canonical_ts, text))
    rows.sort(key=lambda r: r[0])
    return rows


def merge_bilingual_lrc(orig_lrc: str, trans_lrc: str) -> tuple[str, bool]:
    """Interleave original and Chinese translation lyric lines using 2-pass timestamp alignment."""
    orig_rows = _parse_lrc_rows(orig_lrc)
    if not orig_rows:
        return ("", False)

    trans_rows = [r for r in _parse_lrc_rows(trans_lrc) if r[2] and not _CREDIT_LINE_RE.match(r[2])]
    used_trans: set[int] = set()
    matched_trans: dict[int, str] = {}

    if trans_rows:
        for max_diff in (80, 350):
            for oidx, (ms, _, text) in enumerate(orig_rows):
                if oidx in matched_trans or not text or _CREDIT_LINE_RE.match(text):
                    continue
                best_tidx = -1
                best_diff = max_diff
                for tidx, (tms, _, _ttext) in enumerate(trans_rows):
                    if tidx in used_trans:
                        continue
                    diff = abs(tms - ms)
                    if diff <= best_diff:
                        best_diff = diff
                        best_tidx = tidx
                if best_tidx >= 0:
                    used_trans.add(best_tidx)
                    matched_trans[oidx] = trans_rows[best_tidx][2]

    out_lines: list[str] = []
    bilingual_count = 0
    for oidx, (_, ts, text) in enumerate(orig_rows):
        out_lines.append(f"{ts}{text}" if not text else f"{ts} {text}")
        ttext = matched_trans.get(oidx, "")
        if ttext and _norm_text(ttext) != _norm_text(text) and re.search(r"[\u4e00-\u9fff]", ttext):
            out_lines.append(f"{ts} {ttext}")
            bilingual_count += 1

    return ("\n".join(out_lines) + "\n", bilingual_count >= 2)


async def _fetch_netease_lrc(
    client: ProviderHttpClient,
    artist: str,
    title: str,
    duration_sec: float,
    *,
    bypass_cache: bool = False,
) -> tuple[str, bool, str]:
    q = f"{artist} {title}".strip() if artist else title.strip()
    if not q:
        return ("", False, "")
    try:
        data = await client.get_json(
            "netease",
            _NETEASE_SEARCH_URL,
            params={"s": q, "type": "1", "limit": "6"},
            headers=_NETEASE_HEADERS,
            cache_key=f"netease:song_search:{q.lower()}",
            bypass_cache=bypass_cache,
            cache_validator=is_valid_netease_result,
        )
    except Exception:
        return ("", False, "")

    if not is_valid_netease_result(data):
        return ("", False, "")
    songs = [s for s in (data["result"].get("songs") or []) if isinstance(s, dict)]
    best_id: int | str | None = None
    best_sc = 0.0
    target_dur = float(duration_sec or 0.0)
    for s in songs:
        stitle = str(s.get("name") or "")
        sart = " ".join(str(a.get("name") or "") for a in (s.get("artists") or []))
        sdur = float(s.get("duration") or 0) / 1000.0
        if target_dur > 0 and sdur > 0 and abs(target_dur - sdur) > 5.0:
            continue
        tsim = _sim(title, stitle)
        asim = _sim(artist, sart) if artist else 0.5
        sc = 0.65 * tsim + 0.35 * asim
        if sc > best_sc:
            best_sc = sc
            best_id = s.get("id")

    if not best_id or best_sc < 0.72:
        return ("", False, "")

    try:
        ldata = await client.get_json(
            "netease",
            _NETEASE_LYRIC_URL,
            params={"id": best_id, "lv": "1", "tv": "1"},
            headers=_NETEASE_HEADERS,
            cache_key=f"netease:lyric:{best_id}",
            bypass_cache=bypass_cache,
            cache_validator=is_valid_netease_payload,
        )
    except Exception:
        return ("", False, "")

    if not is_valid_netease_payload(ldata):
        return ("", False, "")
    lrc_obj = ldata.get("lrc")
    tlyric_obj = ldata.get("tlyric")
    orig = str(lrc_obj.get("lyric") if isinstance(lrc_obj, dict) else "")
    trans = str(tlyric_obj.get("lyric") if isinstance(tlyric_obj, dict) else "")
    merged, is_bi = merge_bilingual_lrc(orig, trans)
    if not merged:
        return ("", False, "")
    return (merged, is_bi, "netease")


async def _fetch_lrclib_lrc(
    client: ProviderHttpClient,
    artist: str,
    title: str,
    album: str,
    duration_sec: float | None,
    *,
    bypass_cache: bool = False,
) -> tuple[str, bool, str]:
    if not title:
        return ("", False, "")
    target_dur = float(duration_sec or 0.0)
    params: dict[str, str] = {"track_name": title, "artist_name": artist}
    if album and "unknown" not in album.lower():
        params["album_name"] = album
    if target_dur > 0:
        params["duration"] = str(int(round(target_dur)))

    get_key = f"lrclib:get:{artist.lower()}:{title.lower()}:{params.get('duration', '')}"
    try:
        data = await client.get_json(
            "lrclib",
            _LRCLIB_GET_URL,
            params=params,
            cache_key=get_key,
            bypass_cache=bypass_cache,
        )
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 404 and client.db is not None and not bypass_cache:
            client.db.set_cache(get_key, "lrclib", _LRCLIB_GET_URL, {"_not_found": True}, ttl_days=14)
        data = None
    except Exception:
        data = None

    if isinstance(data, dict) and not data.get("_not_found") and data.get("syncedLyrics"):
        merged, _ = merge_bilingual_lrc(str(data["syncedLyrics"]), "")
        if merged:
            return (merged, False, "lrclib_get")

    try:
        sdata = await client.get_json(
            "lrclib",
            _LRCLIB_SEARCH_URL,
            params={"track_name": title, "artist_name": artist},
            cache_key=f"lrclib:search:{artist.lower()}:{title.lower()}",
            bypass_cache=bypass_cache,
        )
    except Exception:
        sdata = None

    if isinstance(sdata, list):
        for item in sdata[:5]:
            if not isinstance(item, dict) or not item.get("syncedLyrics"):
                continue
            sdur = float(item.get("duration") or 0)
            if target_dur > 0 and sdur > 0 and abs(target_dur - sdur) > 5.0:
                continue
            if _sim(title, str(item.get("trackName") or "")) >= 0.78:
                merged, _ = merge_bilingual_lrc(str(item["syncedLyrics"]), "")
                if merged:
                    return (merged, False, "lrclib_search")
    return ("", False, "")


async def fetch_track_lyrics(
    client: ProviderHttpClient,
    artist: str,
    title: str,
    album: str = "",
    duration_sec: float | None = 0.0,
    *,
    bypass_cache: bool = False,
) -> tuple[str, bool, str]:
    """Fetch synced lyrics via NetEase (bilingual) with LRCLIB fallback."""
    if is_instrumental_track(title):
        return ("", False, "")
    target_dur = float(duration_sec or 0.0)
    lrc, is_bi, src = await _fetch_netease_lrc(client, artist, title, target_dur, bypass_cache=bypass_cache)
    if lrc:
        return (lrc, is_bi, src)
    return await _fetch_lrclib_lrc(client, artist, title, album, target_dur, bypass_cache=bypass_cache)
