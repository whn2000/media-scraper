"""End-to-end scan, match, dry-run, sync, review, and Jellyfin refresh orchestrator."""

from __future__ import annotations

import asyncio
import os
from collections.abc import Awaitable, Callable
from pathlib import Path

from pydantic import BaseModel, Field

from backend.core.config import AppConfig
from backend.core.db import Database
from backend.core.hardlink import (
    CrossDeviceLinkError,
    UnsafePathError,
    cleanup_orphans,
    link_tree,
    safe_hardlink,
    verify_hardlinks,
)
from backend.core.models import (
    ItemStatus,
    LinkKind,
    LinkManifestRecord,
    ManualOverrideRecord,
    MediaCategory,
    MediaItemRecord,
    OverrideAction,
)
from backend.output.artwork import resolve_artwork
from backend.output.frame_grabber import grab_frame
from backend.output.jellyfin import JellyfinClient
from backend.output.layout import PlannedOutput, plan_layout
from backend.output.music_tags import check_drive_headroom
from backend.output.navidrome import NavidromeClient
from backend.output.nfo import NfoData, render_nfo_xml, write_nfo_if_changed
from backend.pipeline.music_sync import sync_music_enrichment
from backend.pipeline.rules import (
    ApprovePayload,
    BatchApproveResult,
    candidate_to_nfo,
    override_to_nfo,
    reconstruct_unit,
    serialize_unit_snapshot,
)
from backend.providers.aggregator import MetadataAggregator
from backend.providers.base import MetadataCandidate, MetadataRecord, SearchQuery
from backend.providers.http_client import ProviderHttpClient
from backend.scanner.classifier import classify_units
from backend.scanner.discovery import discover_all
from backend.scanner.llm_parser import parse_with_llm_fallback
from backend.scanner.models import ClassificationResult, DiscoveredUnit, ParsedMedia
from backend.scanner.parser import parse_unit

LogCallback = Callable[[str, str], Awaitable[None]]


class ScanSummary(BaseModel):
    """Statistics produced by a scan & match run."""

    discovered: int = 0
    auto_approved: int = 0
    synced_items: int = 0
    needs_review: int = 0
    ignored: int = 0
    sync_errors: int = 0


class SyncPlanItem(BaseModel):
    """Per-item target diff generated during dry-run or real sync."""

    item_id: int
    category: MediaCategory
    target_dir: str
    links_to_create: int = 0
    nfo_changed: bool = False
    artwork_action: str = "none"


class SyncSummary(BaseModel):
    """Aggregate statistics returned by sync()."""

    dry_run: bool = False
    synced_items: int = 0
    errors: int = 0
    links_created: int = 0
    links_existing: int = 0
    nfo_written: int = 0
    artwork_resolved: int = 0
    orphans_removed: int = 0
    bad_nlink: int = 0
    tags_updated: int = 0
    tags_skipped_low_padding: int = 0
    lyrics_written: int = 0
    artist_art_written: int = 0
    navidrome_refreshed: bool = False
    jellyfin_refreshed: list[str] = Field(default_factory=list)
    plans: list[SyncPlanItem] = Field(default_factory=list)


async def _noop_log(level: str, message: str) -> None:
    return None


def _existing_poster(planned: PlannedOutput) -> Path | None:
    for ext in (".jpg", ".jpeg", ".png"):
        cand = planned.poster_stem.with_suffix(ext)
        if cand.is_file() and cand.stat().st_size > 2048:
            return cand
    return None


class PipelineOrchestrator:
    """Single-entry orchestration engine coordinating scan, match, review, and sync."""

    def __init__(
        self,
        config: AppConfig,
        db: Database,
        *,
        http_client: ProviderHttpClient | None = None,
        aggregator: MetadataAggregator | None = None,
        jellyfin: JellyfinClient | None = None,
        navidrome: NavidromeClient | None = None,
    ) -> None:
        self.config = config
        self.db = db
        self._owns_client = http_client is None and aggregator is None
        self.http_client = http_client or ProviderHttpClient(
            db=db,
            proxy_url=config.proxy_url,
            cache_ttl_days=config.providers.cache_ttl_days,
        )
        self.aggregator = aggregator or MetadataAggregator(config, db, client=self.http_client)
        self._owns_jf = jellyfin is None
        self.jellyfin = jellyfin or JellyfinClient(
            base_url=config.jellyfin.url,
            api_key=config.jellyfin.api_key,
            proxy_url=config.proxy_url,
        )
        self._owns_navidrome = navidrome is None
        self.navidrome = navidrome or NavidromeClient(
            base_url=config.navidrome.url,
            username=config.navidrome.username,
            password=config.navidrome.password,
            proxy_url=config.proxy_url,
        )

    async def aclose(self) -> None:
        if self._owns_client:
            await self.http_client.aclose()
        if self._owns_jf:
            await self.jellyfin.aclose()
        if self._owns_navidrome:
            await self.navidrome.aclose()

    async def scan(
        self,
        *,
        categories: list[MediaCategory] | None = None,
        run_probe: bool = True,
        auto_sync: bool = False,
        log_cb: LogCallback | None = None,
    ) -> ScanSummary:
        """Discover source media, parse filenames, fetch candidate metadata, and route review status."""
        log = log_cb or _noop_log
        summary = ScanSummary()
        aliases = self.db.get_alias_map()
        await log("INFO", "Scanning configured drives for media units...")

        units = await asyncio.to_thread(
            discover_all, self.config, categories=categories, db=self.db, run_probe=run_probe
        )
        summary.discovered = len(units)
        await log("INFO", f"Discovered {len(units)} media unit(s).")

        parsed_pairs: list[tuple[DiscoveredUnit, ParsedMedia]] = []
        for unit in units:
            parsed = parse_unit(unit, aliases=aliases)
            if unit.category != MediaCategory.MUSIC:
                parsed = await parse_with_llm_fallback(unit, parsed, self.config, self.db)
            parsed_pairs.append((unit, parsed))

        classified = classify_units(parsed_pairs, self.config)
        active_items: list[
            tuple[ClassificationResult, MediaItemRecord | None, ManualOverrideRecord | None]
        ] = []
        skipped_synced = 0
        for item_cls in classified:
            unit = item_cls.unit
            existing = self.db.get_media_item_by_source_key(unit.source_key)
            override = self.db.get_override(unit.source_key)
            if override is not None and override.action == OverrideAction.IGNORE:
                active_items.append((item_cls, existing, override))
            elif (
                existing is not None
                and existing.status == ItemStatus.SYNCED
                and existing.target_dir
                and Path(existing.target_dir).is_dir()
            ):
                skipped_synced += 1
            else:
                active_items.append((item_cls, existing, override))

        if skipped_synced > 0:
            await log(
                "INFO",
                f"Skipped {skipped_synced} already-synced item(s); "
                f"scanning {len(active_items)} remaining item(s).",
            )

        dirty_budget = [int(self.config.music.max_dirty_rewrite_gb * (1024**3))]
        synced_categories: set[MediaCategory] = set()
        music_synced_since_nv = 0
        processed = 0

        async def _stream_sync_item(saved_item: MediaItemRecord, effective_cat: MediaCategory) -> None:
            nonlocal music_synced_since_nv
            if not auto_sync or saved_item.id is None:
                return
            try:
                res = await self.sync(
                    item_ids=[saved_item.id],
                    dry_run=False,
                    refresh_jellyfin=False,
                    refresh_navidrome=False,
                    _dirty_budget=dirty_budget,
                    log_cb=log,
                )
            except (CrossDeviceLinkError, UnsafePathError, PermissionError):
                raise
            except Exception as exc:
                if "below safety floor" in str(exc):
                    raise
                summary.sync_errors += 1
                await log(
                    "WARNING",
                    f"Streaming sync failed for item #{saved_item.id}: {type(exc).__name__}: {exc}",
                )
                return

            summary.synced_items += res.synced_items
            summary.sync_errors += res.errors
            if res.synced_items > 0:
                synced_categories.add(effective_cat)
                if effective_cat == MediaCategory.MUSIC:
                    music_synced_since_nv += res.synced_items
                    if (
                        music_synced_since_nv >= 50
                        and self.config.navidrome.refresh_after_sync
                        and self.navidrome.configured
                    ):
                        music_synced_since_nv = 0
                        try:
                            await self.navidrome.start_scan()
                        except Exception:
                            pass

        async def _scan_one(
            item_cls: ClassificationResult,
            existing: MediaItemRecord | None,
            override: ManualOverrideRecord | None,
        ) -> None:
            nonlocal processed
            unit = item_cls.unit
            parsed = item_cls.parsed
            try:
                parsed_payload = parsed.model_dump(mode="json")
                parsed_payload["_unit"] = serialize_unit_snapshot(unit)

                if override is not None and override.action == OverrideAction.IGNORE:
                    summary.ignored += 1
                    self.db.upsert_media_item(
                        MediaItemRecord(
                            source_key=unit.source_key,
                            drive_root=str(unit.drive_root),
                            source_path=str(unit.source_path),
                            category=override.category,
                            disc_role=unit.disc_role,
                            status=ItemStatus.IGNORED,
                            source_inode=unit.source_inode,
                            file_size=unit.file_size,
                            duration_sec=unit.probe.duration_sec if unit.probe else None,
                            parsed_json=parsed_payload,
                            review_reason="ignored",
                            target_dir=existing.target_dir if existing else None,
                            target_files_json=existing.target_files_json if existing else None,
                        )
                    )
                elif override is not None:
                    # Preserve SYNCED status if target dir still exists so re-scans remain idempotent
                    keep_synced = bool(
                        existing
                        and existing.status == ItemStatus.SYNCED
                        and existing.target_dir
                        and Path(existing.target_dir).is_dir()
                    )
                    status = ItemStatus.SYNCED if keep_synced else ItemStatus.APPROVED
                    if not keep_synced:
                        summary.auto_approved += 1
                    saved_ov = self.db.upsert_media_item(
                        MediaItemRecord(
                            source_key=unit.source_key,
                            drive_root=str(unit.drive_root),
                            source_path=str(unit.source_path),
                            category=override.category,
                            disc_role=unit.disc_role,
                            status=status,
                            source_inode=unit.source_inode,
                            file_size=unit.file_size,
                            duration_sec=unit.probe.duration_sec if unit.probe else None,
                            parsed_json=parsed_payload,
                            matched_provider=override.external_provider
                            or ("tmdb" if override.tmdb_id else "manual"),
                            matched_external_id=override.external_id or override.tmdb_id,
                            matched_json=existing.matched_json if existing else None,
                            confidence=1.0,
                            review_reason=None,
                            target_dir=existing.target_dir if existing else None,
                            target_files_json=existing.target_files_json if existing else None,
                        )
                    )
                    if auto_sync and not keep_synced:
                        await _stream_sync_item(saved_ov, override.category)
                else:
                    if unit.category == MediaCategory.MUSIC:
                        parsed = await parse_with_llm_fallback(unit, parsed, self.config, self.db)
                        parsed_payload = parsed.model_dump(mode="json")
                        parsed_payload["_unit"] = serialize_unit_snapshot(unit)

                    # Online provider search
                    mm = unit.music_meta or {}
                    query = SearchQuery(
                        category=unit.category,
                        query=parsed.clean_query,
                        title=parsed.title,
                        artists=parsed.artists,
                        year=parsed.year,
                        catalog_number=parsed.catalog_number,
                        languages=self.config.providers.tmdb_languages,
                        track_durations=list(mm.get("track_durations") or [])
                        if unit.category == MediaCategory.MUSIC
                        else [],
                        track_count=(
                            len(mm.get("tracks") or []) if unit.category == MediaCategory.MUSIC else 0
                        ),
                        script_class=str(mm.get("script_class") or "")
                        if unit.category == MediaCategory.MUSIC
                        else "",
                    )
                    candidates = await self.aggregator.search_candidates(query, aliases=aliases, limit=10)
                    best = candidates[0] if candidates else None
                    best_score = best.score if best else 0.0

                    review_reason = item_cls.review_reason
                    if review_reason is None and (
                        best is None or best_score < self.config.thresholds.auto_approve_score
                    ):
                        review_reason = "no_metadata_match" if best is None else "low_confidence"

                    detail_dict: dict | None = None
                    if review_reason is None and best is not None:
                        detail = await self.aggregator.fetch_detail(
                            best.provider, best.external_id, unit.category
                        )
                        if detail is not None:
                            detail_dict = detail.model_dump(mode="json")

                    matched_payload = {
                        "candidates": [c.model_dump(mode="json") for c in candidates],
                        "selected": best.model_dump(mode="json") if best else None,
                        "detail": detail_dict,
                    }

                    keep_synced = False
                    if review_reason is None:
                        keep_synced = bool(
                            existing
                            and existing.status == ItemStatus.SYNCED
                            and existing.matched_external_id == (best.external_id if best else None)
                            and existing.target_dir
                            and Path(existing.target_dir).is_dir()
                        )
                        status = ItemStatus.SYNCED if keep_synced else ItemStatus.APPROVED
                        summary.auto_approved += 1
                    else:
                        status = ItemStatus.NEEDS_REVIEW
                        summary.needs_review += 1

                    saved_item = self.db.upsert_media_item(
                        MediaItemRecord(
                            source_key=unit.source_key,
                            drive_root=str(unit.drive_root),
                            source_path=str(unit.source_path),
                            category=unit.category,
                            disc_role=unit.disc_role,
                            status=status,
                            source_inode=unit.source_inode,
                            file_size=unit.file_size,
                            duration_sec=unit.probe.duration_sec if unit.probe else None,
                            parsed_json=parsed_payload,
                            matched_provider=best.provider if best else None,
                            matched_external_id=best.external_id if best else None,
                            matched_json=matched_payload,
                            confidence=best_score,
                            review_reason=review_reason,
                            target_dir=existing.target_dir if existing else None,
                            target_files_json=existing.target_files_json if existing else None,
                        )
                    )
                    if auto_sync and review_reason is None and not keep_synced:
                        await _stream_sync_item(saved_item, unit.category)
            except (CrossDeviceLinkError, UnsafePathError, PermissionError):
                raise
            except Exception as exc:
                if "below safety floor" in str(exc):
                    raise
                summary.sync_errors += 1
                await log("WARNING", f"Scan failed for {unit.source_key}: {type(exc).__name__}: {exc}")

            processed += 1
            cur_done = processed
            if cur_done % 25 == 0:
                await log(
                    "INFO",
                    f"Scan progress: {cur_done}/{len(active_items)} processed "
                    f"(approved={summary.auto_approved}, synced={summary.synced_items}, "
                    f"review={summary.needs_review})",
                )

        non_music_active = [row for row in active_items if row[0].unit.category != MediaCategory.MUSIC]
        music_active = [row for row in active_items if row[0].unit.category == MediaCategory.MUSIC]
        for item_cls, existing, override in non_music_active:
            await _scan_one(item_cls, existing, override)

        scan_conc = max(1, self.config.music.sync_concurrency)
        if len(music_active) <= 1 or scan_conc <= 1:
            for item_cls, existing, override in music_active:
                await _scan_one(item_cls, existing, override)
        else:
            queue: asyncio.Queue[
                tuple[ClassificationResult, MediaItemRecord | None, ManualOverrideRecord | None]
            ] = asyncio.Queue()
            for row in music_active:
                queue.put_nowait(row)
            worker_count = min(scan_conc, len(music_active))

            async def _scan_worker() -> None:
                while True:
                    try:
                        w_cls, w_ex, w_ov = queue.get_nowait()
                    except asyncio.QueueEmpty:
                        return
                    try:
                        await _scan_one(w_cls, w_ex, w_ov)
                    finally:
                        queue.task_done()

            workers = [asyncio.create_task(_scan_worker()) for _ in range(worker_count)]
            try:
                await asyncio.gather(*workers)
            except BaseException:
                for w in workers:
                    w.cancel()
                await asyncio.gather(*workers, return_exceptions=True)
                raise

        if auto_sync and synced_categories:
            if self.config.jellyfin.refresh_after_sync and self.jellyfin.configured:
                for cat in sorted(synced_categories, key=lambda c: c.value):
                    if cat == MediaCategory.MUSIC:
                        continue
                    lib_name = self.config.get_library(cat).jellyfin_library_name
                    try:
                        await self.jellyfin.refresh_library(lib_name)
                    except Exception:
                        pass
            if (
                music_synced_since_nv > 0
                and MediaCategory.MUSIC in synced_categories
                and self.config.navidrome.refresh_after_sync
                and self.navidrome.configured
            ):
                try:
                    await self.navidrome.start_scan()
                except Exception:
                    pass

        await log(
            "INFO",
            f"Scan finished: discovered={summary.discovered}, approved={summary.auto_approved}, "
            f"synced={summary.synced_items}, needs_review={summary.needs_review}, "
            f"ignored={summary.ignored}, sync_errors={summary.sync_errors}",
        )
        return summary

    def _build_nfo_and_urls(
        self,
        item: MediaItemRecord,
        override: ManualOverrideRecord | None,
    ) -> tuple[
        NfoData, str | None, str | None, str | None, int | None, Path | None, Path | None, float | None
    ]:
        parsed_raw = dict(item.parsed_json or {})
        parsed_raw.pop("_unit", None)
        parsed = (
            ParsedMedia.model_validate(parsed_raw)
            if parsed_raw
            else ParsedMedia(title=Path(item.source_path).stem, clean_query=Path(item.source_path).stem)
        )

        matched = item.matched_json or {}
        best_raw = matched.get("selected")
        detail_raw = matched.get("detail")
        best = MetadataCandidate.model_validate(best_raw) if isinstance(best_raw, dict) else None
        detail = MetadataRecord.model_validate(detail_raw) if isinstance(detail_raw, dict) else None

        if override is not None:
            nfo = override_to_nfo(override, item.category)
            ver = override.version_tag or parsed.version_tag
            disc_num = override.disc_number or parsed.disc_number
            custom_poster = Path(override.poster_path) if override.poster_path else None
            custom_fanart = Path(override.fanart_path) if override.fanart_path else None
            poster_url = (detail.poster_url if detail else None) or (best.poster_url if best else None)
            backdrop_url = (detail.backdrop_url if detail else None) or (best.backdrop_url if best else None)
            return (
                nfo,
                poster_url,
                backdrop_url,
                ver,
                disc_num,
                custom_poster,
                custom_fanart,
                override.frame_timestamp_sec,
            )

        nfo = candidate_to_nfo(item.category, parsed, best, detail)
        poster_url = (detail.poster_url if detail else None) or (best.poster_url if best else None)
        backdrop_url = (detail.backdrop_url if detail else None) or (best.backdrop_url if best else None)
        return (
            nfo,
            poster_url,
            backdrop_url,
            parsed.version_tag,
            parsed.disc_number,
            None,
            None,
            None,
        )

    async def sync(
        self,
        *,
        item_ids: list[int] | None = None,
        categories: list[MediaCategory] | None = None,
        dry_run: bool = False,
        only_unsynced: bool = False,
        cleanup_orphans_flag: bool | None = None,
        refresh_jellyfin: bool = True,
        refresh_navidrome: bool = True,
        force_artwork: bool = False,
        _dirty_budget: list[int] | None = None,
        log_cb: LogCallback | None = None,
    ) -> SyncSummary:
        """Execute hardlinks, NFO writes, artwork resolution, audit, and Jellyfin refresh."""
        log = log_cb or _noop_log
        summary = SyncSummary(dry_run=dry_run)
        selected_cats = set(categories) if categories else None

        if item_ids is not None:
            items = [i for iid in item_ids if (i := self.db.get_media_item(iid)) is not None]
        else:
            allowed_statuses = (
                {ItemStatus.APPROVED} if only_unsynced else {ItemStatus.APPROVED, ItemStatus.SYNCED}
            )
            rows, _ = self.db.list_media_items(page_size=10000)
            items = [
                r
                for r in rows
                if r.status in allowed_statuses and (selected_cats is None or r.category in selected_cats)
            ]

        used_mv_dirs: dict[Path, set[str]] = {}
        active_targets: set[Path] = set()
        modified_categories: set[MediaCategory] = set()
        poster_cache_dir = self.config.data_dir / "poster_cache"
        dirty_bytes_remaining = (
            _dirty_budget[0]
            if _dirty_budget is not None
            else int(self.config.music.max_dirty_rewrite_gb * (1024**3))
        )
        alias_map = self.db.get_alias_map()
        music_synced_since_nv = 0

        if (
            not dry_run
            and self.config.music.space_saving
            and self.config.music.min_free_gb > 0
            and any(
                (
                    self.db.get_override(i.source_key).category
                    if self.db.get_override(i.source_key)
                    else i.category
                )
                == MediaCategory.MUSIC
                for i in items
            )
        ):
            music_drives = sorted(
                {
                    str(i.drive_root)
                    for i in items
                    if (
                        self.db.get_override(i.source_key).category
                        if self.db.get_override(i.source_key)
                        else i.category
                    )
                    == MediaCategory.MUSIC
                }
            )
            check_drive_headroom(music_drives, min_free_gb=self.config.music.min_free_gb)

        async def _process_one(
            item: MediaItemRecord,
            override: ManualOverrideRecord | None,
            effective_cat: MediaCategory,
        ) -> None:
            nonlocal dirty_bytes_remaining, music_synced_since_nv
            assert item.id is not None
            try:
                unit = reconstruct_unit(item).model_copy(update={"category": effective_cat})
                lib_cfg = self.config.get_library(effective_cat)
                target_root = Path(unit.drive_root) / lib_cfg.target_rel

                nfo_data, poster_url, backdrop_url, ver_tag, disc_num, custom_p, custom_f, frame_ts = (
                    self._build_nfo_and_urls(item, override)
                )
                used_dirs = (
                    used_mv_dirs.setdefault(target_root, set()) if effective_cat == MediaCategory.MV else None
                )

                planned = plan_layout(
                    unit,
                    nfo_data,
                    target_root,
                    version_tag=ver_tag,
                    disc_number=disc_num,
                    used_dirs=used_dirs,
                )

                links_to_create = 0
                target_files: list[Path] = []
                manifest_entries: list[LinkManifestRecord] = []

                for link_spec in planned.links:
                    if link_spec.is_tree:
                        rep = link_tree(
                            link_spec.source_path, link_spec.target_path, target_root, dry_run=dry_run
                        )
                        links_to_create += rep.linked + rep.would_link
                        summary.links_created += rep.linked
                        summary.links_existing += rep.exists
                        target_files.extend(rep.target_files)
                        if not dry_run:
                            for tf in rep.target_files:
                                st = os.stat(tf)
                                manifest_entries.append(
                                    LinkManifestRecord(
                                        item_id=item.id,
                                        drive_root=str(unit.drive_root),
                                        source_path=str(link_spec.source_path),
                                        target_path=str(tf),
                                        kind=link_spec.kind,
                                        st_dev=st.st_dev,
                                        st_ino=st.st_ino,
                                    )
                                )
                    else:
                        res = safe_hardlink(
                            link_spec.source_path,
                            link_spec.target_path,
                            target_root,
                            dry_run=dry_run,
                            preserve_existing_cow=(effective_cat == MediaCategory.MUSIC),
                        )
                        if res in ("linked", "would_link"):
                            links_to_create += 1
                        if res == "linked":
                            summary.links_created += 1
                        elif res == "exists":
                            summary.links_existing += 1
                        target_files.append(link_spec.target_path)
                        if not dry_run and effective_cat != MediaCategory.MUSIC:
                            st = os.stat(link_spec.target_path)
                            manifest_entries.append(
                                LinkManifestRecord(
                                    item_id=item.id,
                                    drive_root=str(unit.drive_root),
                                    source_path=str(link_spec.source_path),
                                    target_path=str(link_spec.target_path),
                                    kind=link_spec.kind,
                                    st_dev=st.st_dev,
                                    st_ino=st.st_ino,
                                )
                            )

                nfo_changed = False
                art_action = "none"
                if effective_cat == MediaCategory.MUSIC:
                    matched = item.matched_json or {}
                    best_raw = matched.get("selected")
                    detail_raw = matched.get("detail")
                    best_cand = (
                        MetadataCandidate.model_validate(best_raw) if isinstance(best_raw, dict) else None
                    )
                    detail_rec = (
                        MetadataRecord.model_validate(detail_raw) if isinstance(detail_raw, dict) else None
                    )

                    reserved_dirty = 0
                    unit_bytes = int((unit.music_meta or {}).get("total_size_bytes") or unit.file_size or 0)
                    if (
                        self.config.music.space_saving
                        and self.config.music.force_dirty_rewrite
                        and bool((unit.music_meta or {}).get("was_dirty"))
                        and unit_bytes > 0
                        and unit_bytes <= dirty_bytes_remaining
                    ):
                        reserved_dirty = unit_bytes
                        dirty_bytes_remaining -= reserved_dirty
                        if _dirty_budget is not None:
                            _dirty_budget[0] = dirty_bytes_remaining

                    used_dirty = 0
                    try:
                        music_res = await sync_music_enrichment(
                            unit,
                            planned,
                            target_root,
                            nfo_data=nfo_data,
                            selected=best_cand,
                            detail=detail_rec,
                            custom_poster_path=custom_p,
                            online_poster_url=poster_url,
                            config=self.config,
                            http_client=self.http_client,
                            cache_dir=poster_cache_dir,
                            db=self.db,
                            user_aliases=alias_map,
                            dirty_bytes_remaining=reserved_dirty,
                            force_artwork=force_artwork,
                            dry_run=dry_run,
                        )
                        used_dirty = music_res.dirty_bytes_used
                    finally:
                        refund = max(0, reserved_dirty - used_dirty)
                        if refund:
                            dirty_bytes_remaining += refund
                            if _dirty_budget is not None:
                                _dirty_budget[0] = dirty_bytes_remaining

                    art_action = music_res.cover_action
                    summary.tags_updated += music_res.tags_updated
                    summary.tags_skipped_low_padding += music_res.tags_skipped_low_padding
                    summary.lyrics_written += music_res.lyrics_written

                    if not dry_run:
                        for link_spec in planned.links:
                            st = os.stat(link_spec.target_path)
                            manifest_entries.append(
                                LinkManifestRecord(
                                    item_id=item.id,
                                    drive_root=str(unit.drive_root),
                                    source_path=str(link_spec.source_path),
                                    target_path=str(link_spec.target_path),
                                    kind=link_spec.kind,
                                    st_dev=st.st_dev,
                                    st_ino=st.st_ino,
                                )
                            )
                    if music_res.cover_path is not None:
                        target_files.append(music_res.cover_path)
                        if not dry_run:
                            if music_res.cover_action not in ("none", "exists", "would_resolve"):
                                summary.artwork_resolved += 1
                            manifest_entries.append(
                                LinkManifestRecord(
                                    item_id=item.id,
                                    drive_root=str(unit.drive_root),
                                    target_path=str(music_res.cover_path),
                                    kind=LinkKind.POSTER,
                                )
                            )
                    for lrc_p in music_res.lyric_paths:
                        target_files.append(lrc_p)
                        if not dry_run:
                            manifest_entries.append(
                                LinkManifestRecord(
                                    item_id=item.id,
                                    drive_root=str(unit.drive_root),
                                    target_path=str(lrc_p),
                                    kind=LinkKind.LYRICS,
                                )
                            )
                    if music_res.artist_art_path is not None:
                        target_files.append(music_res.artist_art_path)
                        if not dry_run:
                            if music_res.artist_art_action not in (
                                "none",
                                "exists",
                                "would_copy_artist_art",
                                "would_fetch_artist_art",
                            ):
                                summary.artist_art_written += 1
                            manifest_entries.append(
                                LinkManifestRecord(
                                    item_id=item.id,
                                    drive_root=str(unit.drive_root),
                                    target_path=str(music_res.artist_art_path),
                                    kind=LinkKind.ARTIST_ART,
                                )
                            )

                    active_targets.update(target_files)
                    if (
                        links_to_create > 0
                        or music_res.tags_updated > 0
                        or music_res.lyrics_written > 0
                        or music_res.artist_art_action not in ("none", "exists")
                        or music_res.cover_action not in ("none", "exists")
                    ):
                        modified_categories.add(effective_cat)
                else:
                    if planned.nfo_path and planned.nfo_data:
                        nfo_changed = write_nfo_if_changed(
                            planned.nfo_data, planned.nfo_path, dry_run=dry_run
                        )
                        if nfo_changed and not dry_run:
                            summary.nfo_written += 1
                        target_files.append(planned.nfo_path)
                        if not dry_run:
                            manifest_entries.append(
                                LinkManifestRecord(
                                    item_id=item.id,
                                    drive_root=str(unit.drive_root),
                                    target_path=str(planned.nfo_path),
                                    kind=LinkKind.NFO,
                                )
                            )

                    existing_poster = _existing_poster(planned)
                    if existing_poster is not None and not force_artwork and item.status == ItemStatus.SYNCED:
                        art_action = "exists"
                        target_files.append(existing_poster)
                        if not dry_run:
                            manifest_entries.append(
                                LinkManifestRecord(
                                    item_id=item.id,
                                    drive_root=str(unit.drive_root),
                                    target_path=str(existing_poster),
                                    kind=LinkKind.POSTER,
                                )
                            )
                    else:
                        allow_frame = effective_cat != MediaCategory.BD
                        if override and override.poster_source == "frame_grab":
                            online_p = None
                        else:
                            online_p = poster_url
                        art_res = await resolve_artwork(
                            unit,
                            planned,
                            custom_poster_path=custom_p,
                            custom_fanart_path=custom_f,
                            online_poster_url=online_p,
                            online_backdrop_url=backdrop_url,
                            frame_timestamp_sec=frame_ts,
                            enable_frame_grab=allow_frame,
                            client=self.http_client,
                            cache_dir=poster_cache_dir,
                            allowed_target_root=target_root,
                            dry_run=dry_run,
                        )
                        art_action = art_res.source
                        if art_res.poster_path is not None:
                            if not dry_run:
                                summary.artwork_resolved += 1
                                manifest_entries.append(
                                    LinkManifestRecord(
                                        item_id=item.id,
                                        drive_root=str(unit.drive_root),
                                        target_path=str(art_res.poster_path),
                                        kind=LinkKind.POSTER,
                                    )
                                )
                            target_files.append(art_res.poster_path)
                        if art_res.fanart_path is not None:
                            if not dry_run:
                                manifest_entries.append(
                                    LinkManifestRecord(
                                        item_id=item.id,
                                        drive_root=str(unit.drive_root),
                                        target_path=str(art_res.fanart_path),
                                        kind=LinkKind.FANART,
                                    )
                                )
                            target_files.append(art_res.fanart_path)

                    active_targets.update(target_files)
                    if links_to_create > 0 or nfo_changed or art_action not in ("none", "exists"):
                        modified_categories.add(effective_cat)

                summary.plans.append(
                    SyncPlanItem(
                        item_id=item.id,
                        category=effective_cat,
                        target_dir=str(planned.target_dir),
                        links_to_create=links_to_create,
                        nfo_changed=nfo_changed,
                        artwork_action=art_action,
                    )
                )

                if not dry_run:
                    old_entries = self.db.list_manifest_for_item(item.id)
                    old_paths = [Path(e.target_path) for e in old_entries]
                    new_path_set = {p.resolve(strict=False) for p in target_files}
                    stale_for_item = [p for p in old_paths if p.resolve(strict=False) not in new_path_set]
                    if stale_for_item:
                        cleanup_orphans(stale_for_item, set(target_files), target_root, dry_run=False)
                    self.db.delete_manifest_for_item(item.id)
                    for rec in manifest_entries:
                        self.db.record_link(rec)

                    item_upd = item.model_copy(
                        update={
                            "category": effective_cat,
                            "status": ItemStatus.SYNCED,
                            "review_reason": None,
                            "target_dir": str(planned.target_dir),
                            "target_files_json": [str(p) for p in target_files],
                        }
                    )
                    self.db.upsert_media_item(item_upd)
                    summary.synced_items += 1
                    cur_synced = summary.synced_items
                    trigger_nv = False
                    if (
                        effective_cat == MediaCategory.MUSIC
                        and len(items) > 1
                        and refresh_navidrome
                        and self.config.navidrome.refresh_after_sync
                        and self.navidrome.configured
                    ):
                        music_synced_since_nv += 1
                        if music_synced_since_nv >= 100:
                            music_synced_since_nv = 0
                            trigger_nv = True
                    if len(items) > 1 and cur_synced % 25 == 0:
                        await log(
                            "INFO",
                            f"Sync progress: {cur_synced}/{len(items)} synced, "
                            f"links={summary.links_created}, tags={summary.tags_updated}, "
                            f"lyrics={summary.lyrics_written}, errors={summary.errors}",
                        )
                    if trigger_nv:
                        try:
                            if await self.navidrome.start_scan():
                                summary.navidrome_refreshed = True
                        except Exception:
                            pass
            except (CrossDeviceLinkError, UnsafePathError, PermissionError):
                raise
            except Exception as exc:
                summary.errors += 1
                await log("WARNING", f"Sync failed for item #{item.id}: {type(exc).__name__}: {exc}")
                return

        eligible: list[tuple[MediaItemRecord, ManualOverrideRecord | None, MediaCategory]] = []
        for item in items:
            if item.id is None:
                continue
            override = self.db.get_override(item.source_key)
            if override is not None and override.action == OverrideAction.IGNORE:
                continue
            effective_cat = override.category if override else item.category
            eligible.append((item, override, effective_cat))

        concurrency = 1 if (dry_run or len(eligible) <= 1) else max(1, self.config.music.sync_concurrency)
        if concurrency <= 1:
            for item, override, effective_cat in eligible:
                await _process_one(item, override, effective_cat)
        else:
            non_music = [row for row in eligible if row[2] != MediaCategory.MUSIC]
            music_rows = [row for row in eligible if row[2] == MediaCategory.MUSIC]
            for item, override, effective_cat in non_music:
                await _process_one(item, override, effective_cat)
            if len(music_rows) <= 1:
                for item, override, effective_cat in music_rows:
                    await _process_one(item, override, effective_cat)
            else:
                queue: asyncio.Queue[tuple[MediaItemRecord, ManualOverrideRecord | None, MediaCategory]] = (
                    asyncio.Queue()
                )
                for row in music_rows:
                    queue.put_nowait(row)
                worker_count = min(concurrency, len(music_rows))

                async def _worker() -> None:
                    while True:
                        try:
                            w_item, w_override, w_cat = queue.get_nowait()
                        except asyncio.QueueEmpty:
                            return
                        try:
                            await _process_one(w_item, w_override, w_cat)
                        finally:
                            queue.task_done()

                workers = [asyncio.create_task(_worker()) for _ in range(worker_count)]
                try:
                    await asyncio.gather(*workers)
                except BaseException:
                    for w in workers:
                        w.cancel()
                    await asyncio.gather(*workers, return_exceptions=True)
                    raise

        if not dry_run:
            do_cleanup = (
                self.config.cleanup_orphans_on_sync if cleanup_orphans_flag is None else cleanup_orphans_flag
            )
            if do_cleanup and item_ids is None and not only_unsynced:
                tracked = self.db.list_all_manifest_paths()
                for drv in self.config.drives:
                    for cat in MediaCategory:
                        if cat.value not in self.config.libraries:
                            continue
                        troot = Path(drv) / self.config.get_library(cat).target_rel
                        removed = cleanup_orphans(tracked, active_targets, troot, dry_run=False)
                        if removed:
                            self.db.delete_manifest_paths(removed)
                            summary.orphans_removed += len(removed)

            for drv in self.config.drives:
                for cat in MediaCategory:
                    if cat == MediaCategory.MUSIC or cat.value not in self.config.libraries:
                        continue
                    troot = Path(drv) / self.config.get_library(cat).target_rel
                    audit = verify_hardlinks(troot)
                    summary.bad_nlink += audit.bad_nlink

            if refresh_jellyfin and self.config.jellyfin.refresh_after_sync and self.jellyfin.configured:
                for cat in sorted(modified_categories, key=lambda c: c.value):
                    if cat == MediaCategory.MUSIC:
                        continue
                    lib_name = self.config.get_library(cat).jellyfin_library_name
                    try:
                        if await self.jellyfin.refresh_library(lib_name):
                            summary.jellyfin_refreshed.append(lib_name)
                    except Exception:
                        pass

            if (
                refresh_navidrome
                and music_synced_since_nv > 0
                and MediaCategory.MUSIC in modified_categories
                and self.config.navidrome.refresh_after_sync
                and self.navidrome.configured
            ):
                try:
                    if await self.navidrome.start_scan():
                        summary.navidrome_refreshed = True
                except Exception:
                    pass

        await log(
            "INFO",
            f"Sync {'preview' if dry_run else 'complete'}: synced={summary.synced_items}, "
            f"links_created={summary.links_created}, nfo_written={summary.nfo_written}, "
            f"bad_nlink={summary.bad_nlink}, errors={summary.errors}",
        )
        return summary

    async def approve_item(
        self,
        item_id: int,
        payload: ApprovePayload,
        *,
        auto_sync: bool = True,
    ) -> MediaItemRecord | None:
        """Persist human review override and optionally sync that item immediately."""
        item = self.db.get_media_item(item_id)
        if item is None:
            return None

        for alias, canon in payload.add_artist_aliases.items():
            if alias.strip() and canon.strip():
                self.db.upsert_alias(alias.strip(), canon.strip(), note="added_via_review")

        override = ManualOverrideRecord(
            source_key=item.source_key,
            category=payload.category,
            action=OverrideAction.OVERRIDE,
            title=payload.title,
            original_title=payload.original_title,
            year=payload.year,
            premiered=payload.premiered,
            artists_json=payload.artists,
            genres_json=payload.genres,
            tags_json=payload.tags,
            album=payload.album,
            tmdb_id=payload.tmdb_id,
            external_id=payload.external_id or payload.tmdb_id,
            external_provider=payload.external_provider or ("tmdb" if payload.tmdb_id else "manual"),
            lockdata=payload.lockdata,
            version_tag=payload.version_tag,
            disc_number=payload.disc_number,
            poster_source=payload.poster_source,
            poster_path=payload.poster_path,
            fanart_path=payload.fanart_path,
            frame_timestamp_sec=payload.frame_timestamp_sec,
        )
        self.db.upsert_override(override)

        updated = self.db.upsert_media_item(
            item.model_copy(
                update={
                    "category": payload.category,
                    "status": ItemStatus.APPROVED,
                    "review_reason": None,
                    "matched_provider": override.external_provider,
                    "matched_external_id": override.external_id,
                    "confidence": 1.0,
                }
            )
        )
        if auto_sync:
            await self.sync(item_ids=[item_id], dry_run=False, force_artwork=True)
            updated = self.db.get_media_item(item_id)
        return updated

    async def batch_approve(
        self,
        item_ids: list[int],
        *,
        min_confidence: float = 0.70,
        auto_sync: bool = True,
    ) -> BatchApproveResult:
        """Approve multiple review items using their top matched candidate."""
        result = BatchApproveResult()
        approved_ids: list[int] = []
        for iid in item_ids:
            item = self.db.get_media_item(iid)
            if item is None:
                result.skipped += 1
                continue
            matched = item.matched_json or {}
            best_raw = matched.get("selected")
            best = MetadataCandidate.model_validate(best_raw) if isinstance(best_raw, dict) else None
            if best is None or best.score < min_confidence:
                result.skipped += 1
                continue
            nfo = candidate_to_nfo(item.category, ParsedMedia(title=best.title, clean_query=best.title), best)
            await self.approve_item(
                iid,
                ApprovePayload(
                    category=item.category,
                    title=nfo.title,
                    original_title=nfo.original_title,
                    artists=nfo.artists,
                    year=nfo.year,
                    premiered=nfo.premiered,
                    album=nfo.album,
                    genres=nfo.genres,
                    tags=nfo.tags,
                    tmdb_id=nfo.tmdb_id,
                    external_provider=best.provider,
                    external_id=best.external_id,
                    lockdata=nfo.lockdata,
                ),
                auto_sync=False,
            )
            result.approved += 1
            approved_ids.append(iid)

        if auto_sync and approved_ids:
            sync_res = await self.sync(item_ids=approved_ids, dry_run=False)
            result.synced = sync_res.synced_items
        return result

    async def ignore_item(self, item_id: int) -> MediaItemRecord | None:
        """Mark an item ignored and remove its tracked target links without touching source files."""
        item = self.db.get_media_item(item_id)
        if item is None:
            return None

        self.db.upsert_override(
            ManualOverrideRecord(
                source_key=item.source_key,
                category=item.category,
                action=OverrideAction.IGNORE,
                title=(item.parsed_json or {}).get("title") or Path(item.source_path).stem,
            )
        )
        manifest_paths = [Path(m.target_path) for m in self.db.list_manifest_for_item(item_id)]
        if manifest_paths:
            troot = Path(item.drive_root) / self.config.get_library(item.category).target_rel
            cleanup_orphans(manifest_paths, set(), troot, dry_run=False)
            self.db.delete_manifest_for_item(item_id)

        return self.db.upsert_media_item(
            item.model_copy(
                update={
                    "status": ItemStatus.IGNORED,
                    "review_reason": "ignored",
                    "target_dir": None,
                    "target_files_json": None,
                }
            )
        )

    async def re_search_item(
        self,
        item_id: int,
        query_text: str,
        *,
        category: MediaCategory | None = None,
        provider_filter: str | None = None,
        bypass_cache: bool = True,
    ) -> list[MetadataCandidate]:
        """Run live multi-provider search for the Web UI candidate picker."""
        item = self.db.get_media_item(item_id)
        if item is None:
            return []
        cat = category or item.category
        parsed_raw = item.parsed_json or {}
        unit_snap = parsed_raw.get("_unit") if isinstance(parsed_raw.get("_unit"), dict) else {}
        mm = (unit_snap.get("music_meta") or {}) if isinstance(unit_snap, dict) else {}
        query = SearchQuery(
            category=cat,
            query=query_text.strip(),
            title=query_text.strip(),
            artists=list(parsed_raw.get("artists") or []),
            year=parsed_raw.get("year"),
            catalog_number=parsed_raw.get("catalog_number"),
            languages=self.config.providers.tmdb_languages,
            track_durations=list(mm.get("track_durations") or []) if cat == MediaCategory.MUSIC else [],
            track_count=len(mm.get("tracks") or []) if cat == MediaCategory.MUSIC else 0,
            script_class=str(mm.get("script_class") or "") if cat == MediaCategory.MUSIC else "",
            bypass_cache=bypass_cache,
        )
        return await self.aggregator.search_candidates(query, provider_filter=provider_filter, limit=12)

    def grab_frame_preview(self, item_id: int, *, timestamp_sec: float | None = None) -> Path | None:
        """Capture a preview JPEG frame for an item under {data_dir}/previews/."""
        item = self.db.get_media_item(item_id)
        if item is None:
            return None
        ts_suffix = f"{timestamp_sec:.1f}" if timestamp_sec is not None else "auto"
        preview_path = self.config.data_dir / "previews" / f"item_{item_id}_{ts_suffix}.jpg"
        ok = grab_frame(
            Path(item.source_path),
            preview_path,
            timestamp_sec=timestamp_sec,
            duration_sec=item.duration_sec,
        )
        return preview_path if ok else None

    def preview_nfo_xml(self, item_id: int) -> str:
        """Render the current NFO XML string for an item without writing to disk."""
        item = self.db.get_media_item(item_id)
        if item is None:
            return ""
        override = self.db.get_override(item.source_key)
        nfo, *_ = self._build_nfo_and_urls(item, override)
        return render_nfo_xml(nfo)
