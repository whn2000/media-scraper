"""Bilingual music artist canonicalization and genre standardization helpers."""

from __future__ import annotations

import re
import unicodedata

# Curated mapping: lowercase NFKC input -> (canonical_base, sort_name, is_chinese_artist, zh_translation)
CURATED_MUSIC_ARTISTS: dict[str, tuple[str, str, bool, str]] = {
    "陈奕迅": ("陈奕迅", "Eason Chan", True, ""),
    "陳奕迅": ("陈奕迅", "Eason Chan", True, ""),
    "eason chan": ("陈奕迅", "Eason Chan", True, ""),
    "周杰伦": ("周杰伦", "Jay Chou", True, ""),
    "周杰倫": ("周杰伦", "Jay Chou", True, ""),
    "jay chou": ("周杰伦", "Jay Chou", True, ""),
    "邓丽君": ("邓丽君", "Teresa Teng", True, ""),
    "鄧麗君": ("邓丽君", "Teresa Teng", True, ""),
    "王菲": ("王菲", "Faye Wong", True, ""),
    "faye wong": ("王菲", "Faye Wong", True, ""),
    "林忆莲": ("林忆莲", "Sandy Lam", True, ""),
    "林憶蓮": ("林忆莲", "Sandy Lam", True, ""),
    "张学友": ("张学友", "Jacky Cheung", True, ""),
    "張學友": ("张学友", "Jacky Cheung", True, ""),
    "张国荣": ("张国荣", "Leslie Cheung", True, ""),
    "張國榮": ("张国荣", "Leslie Cheung", True, ""),
    "陈慧娴": ("陈慧娴", "Priscilla Chan", True, ""),
    "陳慧嫻": ("陈慧娴", "Priscilla Chan", True, ""),
    "林俊杰": ("林俊杰", "JJ Lin", True, ""),
    "林俊傑": ("林俊杰", "JJ Lin", True, ""),
    "孙燕姿": ("孙燕姿", "Stefanie Sun", True, ""),
    "孫燕姿": ("孙燕姿", "Stefanie Sun", True, ""),
    "邓紫棋": ("邓紫棋", "G.E.M.", True, ""),
    "鄧紫棋": ("邓紫棋", "G.E.M.", True, ""),
    "草东没有派对": ("草东没有派对", "No Party For Cao Dong", True, ""),
    "草東沒有派對": ("草东没有派对", "No Party For Cao Dong", True, ""),
    "蛋堡": ("蛋堡", "Soft Lipa", True, ""),
    "周深": ("周深", "Zhou Shen", True, ""),
    "陶喆": ("陶喆", "David Tao", True, ""),
    "方大同": ("方大同", "Khalil Fong", True, ""),
    "王力宏": ("王力宏", "Leehom Wang", True, ""),
    "蔡依林": ("蔡依林", "Jolin Tsai", True, ""),
    "五月天": ("五月天", "Mayday", True, ""),
    "beyond": ("Beyond", "Beyond", True, ""),
    "毛不易": ("毛不易", "Mao Buyi", True, ""),
    "kaf": ("花譜", "KAF", False, "花谱"),
    "花譜": ("花譜", "KAF", False, "花谱"),
    "花谱": ("花譜", "KAF", False, "花谱"),
    "isekaijoucho": ("ヰ世界情緒", "Isekaijoucho", False, "异世界情绪"),
    "ヰ世界情緒": ("ヰ世界情緒", "Isekaijoucho", False, "异世界情绪"),
    "异世界情绪": ("ヰ世界情緒", "Isekaijoucho", False, "异世界情绪"),
    "v.w.p": ("V.W.P", "V.W.P", False, "花神魔女"),
    "yoasobi": ("YOASOBI", "YOASOBI", False, "夜游"),
    "几田りら": ("幾田りら", "Ikuta, Lilas", False, "几田莉拉"),
    "幾田りら": ("幾田りら", "Ikuta, Lilas", False, "几田莉拉"),
    "lilas ikuta": ("幾田りら", "Ikuta, Lilas", False, "几田莉拉"),
    "yorushika": ("ヨルシカ", "Yorushika", False, "夜鹿"),
    "ヨルシカ": ("ヨルシカ", "Yorushika", False, "夜鹿"),
    "夜鹿": ("ヨルシカ", "Yorushika", False, "夜鹿"),
    "kenshi yonezu": ("米津玄師", "Yonezu, Kenshi", False, "米津玄师"),
    "yonezu, kenshi": ("米津玄師", "Yonezu, Kenshi", False, "米津玄师"),
    "米津玄師": ("米津玄師", "Yonezu, Kenshi", False, "米津玄师"),
    "米津玄师": ("米津玄師", "Yonezu, Kenshi", False, "米津玄师"),
    "sawanohiroyuki[nzk]": ("SawanoHiroyuki[nZk]", "Sawano, Hiroyuki", False, "泽野弘之"),
    "泽野弘之": ("澤野弘之", "Sawano, Hiroyuki", False, "泽野弘之"),
    "澤野弘之": ("澤野弘之", "Sawano, Hiroyuki", False, "泽野弘之"),
    "hiroshi sawano": ("澤野弘之", "Sawano, Hiroyuki", False, "泽野弘之"),
    "hiroyuki sawano": ("澤野弘之", "Sawano, Hiroyuki", False, "泽野弘之"),
    "宇多田ヒカル": ("宇多田ヒカル", "Utada, Hikaru", False, "宇多田光"),
    "宇多田光": ("宇多田ヒカル", "Utada, Hikaru", False, "宇多田光"),
    "hikaru utada": ("宇多田ヒカル", "Utada, Hikaru", False, "宇多田光"),
    "藤井風": ("藤井風", "Fujii, Kaze", False, "藤井风"),
    "藤井风": ("藤井風", "Fujii, Kaze", False, "藤井风"),
    "fujii kaze": ("藤井風", "Fujii, Kaze", False, "藤井风"),
    "久石譲": ("久石譲", "Hisaishi, Joe", False, "久石让"),
    "久石让": ("久石譲", "Hisaishi, Joe", False, "久石让"),
    "joe hisaishi": ("久石譲", "Hisaishi, Joe", False, "久石让"),
    "梶浦由記": ("梶浦由記", "Kajiura, Yuki", False, "梶浦由记"),
    "梶浦由记": ("梶浦由記", "Kajiura, Yuki", False, "梶浦由记"),
    "yuki kajiura": ("梶浦由記", "Kajiura, Yuki", False, "梶浦由记"),
    "菅野よう子": ("菅野よう子", "Kanno, Yoko", False, "菅野洋子"),
    "菅野洋子": ("菅野よう子", "Kanno, Yoko", False, "菅野洋子"),
    "yoko kanno": ("菅野よう子", "Kanno, Yoko", False, "菅野洋子"),
    "radwimps": ("RADWIMPS", "RADWIMPS", False, ""),
    "king gnu": ("King Gnu", "King Gnu", False, "常田大希乐团"),
    "official髭男dism": ("Official髭男dism", "Official HIGE DANdism", False, ""),
    "vaundy": ("Vaundy", "Vaundy", False, ""),
    "zard": ("ZARD", "ZARD", False, ""),
    "lisa": ("LiSA", "LiSA", False, ""),
    "deco*27": ("DECO*27", "DECO*27", False, ""),
    "mili": ("Mili", "Mili", False, ""),
    "ado": ("Ado", "Ado", False, ""),
    "nakajima miyuki": ("中島みゆき", "Nakajima, Miyuki", False, "中岛美雪"),
    "中島みゆき": ("中島みゆき", "Nakajima, Miyuki", False, "中岛美雪"),
    "中岛美雪": ("中島みゆき", "Nakajima, Miyuki", False, "中岛美雪"),
    "taylor swift": ("Taylor Swift", "Taylor Swift", False, "泰勒·斯威夫特"),
    "pink floyd": ("Pink Floyd", "Pink Floyd", False, "平克·弗洛伊德"),
}

_PROTECTED_ARTIST_NAMES: set[str] = {
    "simon & garfunkel",
    "b'z",
    "v.w.p",
    "sawanohiroyuki[nzk]",
    "ac/dc",
    "chico with honeyworks",
    "kinki kids",
    "bump of chicken",
    "official髭男dism",
    "king gnu",
    "earth, wind & fire",
    "hall & oates",
    "peter, paul and mary",
    "crosby, stills & nash",
    "above & beyond",
    "florence + the machine",
    "twenty one pilots",
}

_PAREN_FEAT_RE = re.compile(
    r"\s*[\(\[【]\s*(?:feat\.?|ft\.?|featuring|with)\s+([^\)\]】]+)[\)\]】]",
    re.IGNORECASE,
)
_MULTI_SPLIT_RE = re.compile(
    r"\s+(?:feat\.?|ft\.?|featuring|vs\.?)\s+|\s*[、;；×]\s*|\s+/\s+|\s+／\s+|\s*／\s*",
    re.IGNORECASE,
)

_GENRE_RULES: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"anime|anisong|soundtrack|ost|game\s*music|vgm", re.I), "Anime / OST"),
    (re.compile(r"j-?pop|japanese\s*pop", re.I), "J-Pop"),
    (re.compile(r"canto-?pop|hong\s*kong", re.I), "Cantopop"),
    (re.compile(r"mando-?pop|c-?pop|chinese", re.I), "Mandopop"),
    (re.compile(r"k-?pop|korean", re.I), "K-Pop"),
    (re.compile(r"city\s*pop", re.I), "City Pop"),
    (re.compile(r"vocaloid|utaite", re.I), "Vocaloid"),
    (re.compile(r"rock|metal|punk|alt", re.I), "Rock"),
    (re.compile(r"electro|house|techno|trance|edm|synth", re.I), "Electronic"),
    (re.compile(r"jazz|blues", re.I), "Jazz"),
    (re.compile(r"classical|orchestr", re.I), "Classical"),
    (re.compile(r"hip-?hop|rap", re.I), "Hip-Hop"),
    (re.compile(r"folk|acoustic|singer", re.I), "Folk"),
    (re.compile(r"\bpop\b", re.I), "Pop"),
]


def strip_bilingual_parens(name: str) -> str:
    """Strip appended translation parentheses such as `YOASOBI (夜游)` -> `YOASOBI`."""
    m = re.match(r"^(.+?)\s*\([^\)]*[\u4e00-\u9fff][^\)]*\)$", name.strip())
    if m:
        return m.group(1).strip()
    return name.strip()


def normalize_artist_key(name: str) -> str:
    """Return NFKC-normalized lowercase artist lookup key without bilingual suffix."""
    stripped = strip_bilingual_parens(name or "")
    nfkc = unicodedata.normalize("NFKC", stripped).replace("\u2019", "'").replace("\u2018", "'")
    nfkc = nfkc.replace("\u201c", '"').replace("\u201d", '"')
    return re.sub(r"\s+", " ", nfkc).strip().lower()


def split_multi_artists(raw: str) -> list[str]:
    """Split feat/collab artist strings while protecting hyphen/ampersand/slash group names."""
    clean = (raw or "").strip()
    if not clean:
        return []
    if normalize_artist_key(clean) in _PROTECTED_ARTIST_NAMES:
        return [clean]

    expanded = _PAREN_FEAT_RE.sub(lambda m: f"\x00{m.group(1)}", clean)
    raw_parts: list[str] = []
    for chunk in expanded.split("\x00"):
        for piece in _MULTI_SPLIT_RE.split(chunk):
            item = piece.strip(" ,;")
            if item:
                raw_parts.append(item)

    out: list[str] = []
    seen: set[str] = set()
    for part in raw_parts:
        k = normalize_artist_key(part)
        if k and k not in seen:
            seen.add(k)
            out.append(part)
    return out or [clean]


def format_bilingual_artist(original: str, zh_name: str = "", *, is_chinese: bool = False) -> str:
    """Format non-Chinese artist names as `原语言 (中文翻译)` while keeping Chinese names clean."""
    clean_orig = strip_bilingual_parens(original)
    clean_zh = zh_name.strip()
    if is_chinese or not clean_zh:
        return clean_orig
    if clean_orig == clean_zh:
        return clean_orig
    return f"{clean_orig} ({clean_zh})"


def normalize_music_artist(
    name: str,
    *,
    bilingual: bool = True,
    zh_hint: str = "",
    aliases: dict[str, str] | None = None,
) -> tuple[str, str, bool]:
    """Return `(display_name, sort_name, is_chinese)` for an input artist name."""
    raw = strip_bilingual_parens(name)
    if not raw:
        return ("", "", False)
    key = normalize_artist_key(raw)
    if aliases:
        norm_aliases = {normalize_artist_key(k): v for k, v in aliases.items()}
        mapped = norm_aliases.get(key)
        if mapped:
            raw = strip_bilingual_parens(mapped)
            key = normalize_artist_key(raw)

    hit = CURATED_MUSIC_ARTISTS.get(key)
    if hit is not None:
        canon, sort_name, is_cn, curated_zh = hit
        if bilingual and not is_cn:
            chosen_zh = curated_zh or zh_hint
            return (format_bilingual_artist(canon, chosen_zh, is_chinese=False), sort_name, False)
        return (canon, sort_name, is_cn)

    has_han = bool(re.search(r"[\u4e00-\u9fff]", raw))
    has_kana = bool(re.search(r"[\u3040-\u30ff]", raw))
    is_cn = has_han and not has_kana
    display = format_bilingual_artist(raw, zh_hint, is_chinese=is_cn) if bilingual else raw
    return (display, raw, is_cn)


def map_music_genre(raw_genre: str) -> list[str]:
    """Map raw provider genre labels into clean standardized multi-value taxonomy."""
    clean = (raw_genre or "").strip()
    if not clean:
        return []
    matched: list[str] = []
    pop_subgenres = {"J-Pop", "K-Pop", "Cantopop", "Mandopop", "City Pop"}
    for pat, label in _GENRE_RULES:
        if label == "Pop" and any(sub in matched for sub in pop_subgenres):
            continue
        if pat.search(clean) and label not in matched:
            matched.append(label)
    return matched or [clean]
