"""Integration tests for NAS legacy inode-based migration importer."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from backend.core import AppConfig, Database, ItemStatus, MediaCategory
from backend.output.nfo import NfoData, write_nfo_if_changed
from backend.pipeline import PipelineOrchestrator, import_nas_legacy
from backend.providers.http_client import ProviderHttpClient


@pytest.mark.asyncio
async def test_import_nas_legacy_recovers_inodes_nfos_and_cache(
    tmp_config: AppConfig, test_db: Database, tmp_path: Path
) -> None:
    da = Path(tmp_config.drives[0])
    db_drv = Path(tmp_config.drives[1])

    # 1. Existing BD Remux + Multi-disc BDMV linked into link/bd
    src_remux = da / "bd" / "A.Chinese.Ghost.Story.1987.mkv"
    src_remux.write_bytes(b"remux")
    dst_remux_dir = da / "link" / "bd" / "倩女幽魂 (1987) [tmdbid-30421]"
    dst_remux_dir.mkdir(parents=True)
    os.link(src_remux, dst_remux_dir / src_remux.name)

    src_d2 = da / "bd" / "Kaguya" / "Disc 2" / "COSMIC"
    (src_d2 / "BDMV").mkdir(parents=True)
    (src_d2 / "BDMV" / "index.bdmv").write_bytes(b"INDX2")
    dst_d2 = da / "link" / "bd" / "超辉夜姬！ - Disc 2 (2026) [tmdbid-1575337]"
    (dst_d2 / "BDMV").mkdir(parents=True)
    os.link(src_d2 / "BDMV" / "index.bdmv", dst_d2 / "BDMV" / "index.bdmv")
    write_nfo_if_changed(
        NfoData(kind="movie", title="超辉夜姬！（Disc 2）", year=2026, tmdb_id="1575337"),
        dst_d2 / "movie.nfo",
    )

    # 2. Existing Concert (non-TMDB locked)
    src_live = da / "media" / "live" / "OffKai_Gen5_Kaf_2026-7-26.mp4"
    src_live.write_bytes(b"offkai")
    dst_live_dir = da / "link" / "concerts" / "OffKai Gen5 KAF (2026)"
    dst_live_dir.mkdir(parents=True)
    os.link(src_live, dst_live_dir / "OffKai Gen5 KAF (2026).mp4")
    write_nfo_if_changed(
        NfoData(
            kind="movie",
            title="OffKai Gen5 KAF",
            year=2026,
            premiered="2026-07-26",
            genres=["演唱会"],
            tags=["KAMITSUBAKI"],
            artists=["花譜"],
            lockdata=True,
        ),
        dst_live_dir / "movie.nfo",
    )

    # 3. Existing MV + NFO + local poster hardlink
    src_mv = db_drv / "mv" / "Mockingbird.mkv"
    src_mv.write_bytes(b"mockingbird")
    dst_mv_dir = db_drv / "link" / "mv" / "Eminem - Mockingbird (2004)"
    dst_mv_dir.mkdir(parents=True)
    os.link(src_mv, dst_mv_dir / "Eminem - Mockingbird (2004).mkv")
    write_nfo_if_changed(
        NfoData(
            kind="musicvideo",
            title="Mockingbird",
            artists=["Eminem"],
            year=2004,
            genres=["Hip-Hop/Rap"],
            tags=["MV"],
            lockdata=True,
        ),
        dst_mv_dir / "Eminem - Mockingbird (2004).nfo",
    )

    # 4. Legacy mv_metadata_cache.json
    cache_file = tmp_path / "mv_metadata_cache.json"
    cache_file.write_text(
        json.dumps(
            {
                "Eminem Mockingbird": {
                    "entity": "song",
                    "trackName": "Mockingbird",
                    "artistName": "Eminem",
                    "primaryGenreName": "Hip-Hop/Rap",
                },
                "Missing Query": None,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    # Dry run does not mutate DB
    dry_report = import_nas_legacy(tmp_config, test_db, cache_json_path=cache_file, dry_run=True)
    assert dry_report.matched_items == 4
    assert dry_report.cache_entries == 1
    assert test_db.list_media_items()[1] == 0

    # Real import recovers all 4 items, overrides, manifest links, and cache
    report = import_nas_legacy(tmp_config, test_db, cache_json_path=cache_file, dry_run=False)
    assert report.matched_items == 4
    assert report.cache_entries == 1
    assert report.unmatched_targets == 0

    assert test_db.get_cache("itunes:legacy:eminem mockingbird") is not None
    items, total = test_db.list_media_items(status=ItemStatus.SYNCED)
    assert total == 4
    assert len(test_db.list_overrides()) == 4
    assert len(test_db.list_all_manifest_paths()) >= 4

    con_ov = [o for o in test_db.list_overrides() if o.category == MediaCategory.CONCERTS][0]
    assert con_ov.title == "OffKai Gen5 KAF"
    assert con_ov.artists_json == ["花譜"]
    assert con_ov.lockdata is True

    # Running sync right after import is a clean no-op
    async with ProviderHttpClient(db=test_db) as client:
        orch = PipelineOrchestrator(tmp_config, test_db, http_client=client)
        sync_res = await orch.sync(dry_run=False, refresh_jellyfin=False)
        assert sync_res.links_created == 0
        assert sync_res.nfo_written == 0
        assert sync_res.bad_nlink == 0
        await orch.aclose()
