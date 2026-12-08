# Spec: music-library — V1.1

## Objective

Extend `media-scraper` with a first-class **Music (`music`)** library supporting PT-seeding-safe same-drive hardlinks (`media/music` → `link/music`), loose single routing (`_Singles/<stem>/<filename>`), split multi-AlbumArtist compilation detection & repair, multi-source duration-fingerprinted album scraping (**iTunes + NetEase Cloud Music + MusicBrainz + VGMdb**), bilingual artist & genre taxonomy (`原语言 (中文翻译)` / Simplified Chinese), bilingual timestamp-aligned `.lrc` lyrics (**NetEase + LRCLIB**), space-saving safe tag writes (**Btrfs CoW reflink + FLAC in-place Padding offset verification**), and **Navidrome Subsonic REST** library scanning.

## Storage & PT-Seeding Safety Contract

- **Source Directories (Read-Only):** `<drive>/media/music` across all configured drives (`/mnt/hc620`, `/mnt/hc6202`). Source files are NEVER moved, deleted, or modified.
- **Target Directories:** `<drive>/link/music` on the exact same physical filesystem (`st_dev` match enforced).
- **Exclusions:** Ignore `bdmv`, `dvd_video`, `certificate`, `cd extra`, `video_ts`, `.git`, `@eadir`, `#recycle`, `_smartplaylists` and non-audio junk extensions (`.m3u`, `.m3u8`, `.rar`, `.zip`, `.7z`, `.mkv`, `.mp4`, `.iso`, `.sfv`, `.md5`, `.nfo`, etc.).
- **Singles Routing:** Audio files sitting directly under `media/music/` root route to `link/music/_Singles/<stem>/<filename>`.
- **Tag-Write Space-Saving Safety Mode (`music.space_saving = true` default):**
  1. Path allowlist guard: ONLY paths inside `<drive>/link/music/` may be opened for write; any reference to `/media/music` aborts immediately.
  2. Free-space guard: enforce `min_free_gb` (default `850 GiB`) headroom per drive before any tag/cover/lyric write or CoW break.
  3. Hardlink CoW isolation (`break_cow_if_needed`): if `st_nlink > 1`, clone with `cp --reflink=always --preserve=mode,timestamps` (when `require_reflink=true`), verify `st_nlink == 1` and new `(st_dev, st_ino)`, and atomically `os.replace`.
  4. FLAC Padding guard (`save_flac_inplace_checked`): probe Vorbis Comment fit in existing `PADDING` block *in memory* before touching disk. Skip `0-padding` FLACs (`skipped_low_padding`) unless `allow_rewrite=true` (reserved for `dirty`/broken-metadata albums under `max_dirty_rewrite_gb` = `30 GiB` budget). Verify `pre_offset == post_offset` whenever `allow_rewrite=false`.

## Scraping & Enrichment Contract

1. **Stage 0 — Local Assets & Path Anchors:**
   - Extract `[CATNO]` (filtering false tokens like `CD-01`, `FLAC-24`), `[YYYY-MM-DD]` / `[YYMMDD]` / `(YYYY)`, and edition hints (`Limited Edition`, `SACD`, `Vinyl`, `Hi-Res`).
   - Score and promote valid local covers (`<= 1600px` JPEG) from leaf, parent dirs (excluding `_Singles`/`flac`/`ost`), and `Scans`/`BK`/`Booklet` subdirs; detect corrupt covers (`validate_image_quick`) and fall back to embedded FLAC pictures when needed.
   - Classify script family (`japanese`, `chinese`, `korean`, `western`).
   - Inspect tracks via `mutagen` (`.flac`, `.mp3`, `.m4a`, etc.) for duration fingerprints, dirty/missing tags, and split multi-`album_artist` folders.
2. **Stage 1 — Anti-Split Artist Identity & Bilingual Taxonomy (`music_taxonomy.py`, `artist_resolver.py`):**
   - Canonicalize artist names across Simplified/Traditional Chinese, Japanese, Romaji, and English via `music_artists` DB identity records keyed by `mb_artist_id` + NFKC lookup + curated/user `aliases` (so variants like `米津玄師`, `Kenshi Yonezu`, and `米津玄师` collapse to one artist identity).
   - Chinese artists normalized to Simplified Chinese display + Latin/Pinyin sort name (`陳奕迅` → `陈奕迅`).
   - Non-Chinese artists normalized to `原语言 (中文翻译)` (`YOASOBI (夜游)`, `米津玄師 (米津玄师)`).
   - Split multi-artist credits (`feat.`, `ft.`, `with`, `×`, `/`, `、`, `,`) into discrete track artists while protecting exceptions (`AC/DC`, `m-flo`, `RADWIMPS`, `B'z`, `22/7`, etc.), writing multi-value `ARTIST` / `ARTISTS` / `ARTISTSORT` / `MUSICBRAINZ_ARTISTID` / `MUSICBRAINZ_ALBUMARTISTID` tags across FLAC, MP3 (`TXXX`), and M4A (`----:com.apple.iTunes:*`).
   - Genres standardized to clean multi-value English taxonomy (`J-Pop`, `City Pop`, `Anime / OST`, `Mandopop`, `Electronic`, `Rock`, etc.).
3. **Stage 2 — Duration-Fingerprinted Aggregator:**
   - Concurrently query `itunes` + `netease` + `musicbrainz` (and `vgmdb` when CJK or catalog number present).
   - Score candidates using catalog number (`+0.48`), track count match (`+0.24`), per-track duration delta `<= 3.5s` (`+0.30`), album/artist similarity (`+0.38`), and year proximity (`+0.07`).
4. **Stage 3 — Local Artist Portrait (`artist.jpg`) & Bilingual `.lrc` Lyrics:**
   - Sequential portrait resolution for non-compilation albums: **Deezer** -> **NetEase (`type=100`)** -> **MusicBrainz `url-rels` / Wikidata `P18` / Wikimedia Commons**, normalized to JPEG `<= 1000px` (`music.artist_art_max_px`) and cached locally under `<cache_dir>/artists/` so Navidrome picks up `artist.jpg` under `<Album>/artist.jpg` (`album/artist.*` priority) without restructuring directories.
   - Skip instrumental tracks (`off vocal`, `instrumental`, `カラオケ`, etc.) and existing `.lrc` files.
   - Fetch NetEase original `lrc` + `tlyric` translation; merge via 2-pass timestamp alignment (`<= 80ms` / `<= 350ms`), ignoring metadata/credit lines (`作词`, `作曲`, `编曲`, etc.). Fallback to `https://lrclib.net/api/{get,search}`.
5. **Stage 4 — Navidrome Subsonic Integration (`navidrome.py`):**
   - Authenticate with salted MD5 token (`t = md5(password + salt)`, `s = salt`) over `should_bypass_proxy()` so LAN/Docker Navidrome (`http://host.docker.internal:4533`) bypasses outbound proxy cleanly.
   - Trigger `/rest/startScan` after syncing `music` items and report status on `/api/health` + `/settings`.
