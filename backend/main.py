"""CLI entrypoint for media-scraper server, scan, sync, import-nas, and verify."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

from backend.core.config import load_config
from backend.core.db import Database
from backend.core.hardlink import verify_hardlinks
from backend.core.models import MediaCategory
from backend.pipeline.engine import PipelineOrchestrator
from backend.pipeline.nas_importer import import_nas_legacy


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="media-scraper", description="PT-safe BD/Concert/MV/Music scraper")
    parser.add_argument("--config", type=Path, default=Path("config.yaml"), help="Path to config.yaml")

    sub = parser.add_subparsers(dest="command", required=True)

    p_serve = sub.add_parser("serve", help="Start FastAPI + Web UI server")
    p_serve.add_argument("--host", default="0.0.0.0")
    p_serve.add_argument("--port", type=int, default=None)

    p_scan = sub.add_parser("scan", help="Scan source directories and match metadata")
    p_scan.add_argument("--category", choices=["bd", "concerts", "mv", "music"], default=None)
    p_scan.add_argument("--no-probe", action="store_true")

    p_sync = sub.add_parser("sync", help="Create hardlinks, NFOs, artwork, tags, and lyrics")
    p_sync.add_argument("--category", choices=["bd", "concerts", "mv", "music"], default=None)
    p_sync.add_argument("--dry-run", action="store_true")
    p_sync.add_argument("--cleanup-orphans", action="store_true")

    p_imp = sub.add_parser("import-nas", help="Import existing NAS links, NFOs, and mv_metadata_cache.json")
    p_imp.add_argument("--cache-json", type=Path, default=None)
    p_imp.add_argument("--dry-run", action="store_true")

    sub.add_parser("verify", help="Verify st_nlink >= 2 across all target link directories")
    return parser


async def _run_async(args: argparse.Namespace) -> int:
    cfg = load_config(yaml_path=args.config if args.config.is_file() else None)
    db = Database(cfg.db_path)
    db.initialize()
    cfg = load_config(
        yaml_path=args.config if args.config.is_file() else None, db_settings=db.get_all_settings()
    )

    if args.command == "import-nas":
        rep = import_nas_legacy(cfg, db, cache_json_path=args.cache_json, dry_run=args.dry_run)
        print(json.dumps(rep.model_dump(), ensure_ascii=False, indent=2))
        return 0

    if args.command == "verify":
        total_bad = 0
        for drv in cfg.drives:
            for cat in MediaCategory:
                if cat == MediaCategory.MUSIC or cat.value not in cfg.libraries:
                    continue
                troot = Path(drv) / cfg.get_library(cat).target_rel
                audit = verify_hardlinks(troot)
                total_bad += audit.bad_nlink
                print(f"{troot}: files={audit.total_files} bad_nlink={audit.bad_nlink}")
        return 1 if total_bad > 0 else 0

    orch = PipelineOrchestrator(cfg, db)
    try:
        cats = [MediaCategory(args.category)] if getattr(args, "category", None) else None
        if args.command == "scan":
            res = await orch.scan(categories=cats, run_probe=not args.no_probe)
            print(json.dumps(res.model_dump(), ensure_ascii=False, indent=2))
        elif args.command == "sync":
            res = await orch.sync(
                categories=cats,
                dry_run=args.dry_run,
                cleanup_orphans_flag=True if args.cleanup_orphans else None,
            )
            print(json.dumps(res.model_dump(), ensure_ascii=False, indent=2))
        return 0
    finally:
        await orch.aclose()


def cli(argv: list[str] | None = None) -> int:
    """CLI entrypoint."""
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.command == "serve":
        import os

        import uvicorn

        os.environ["MS_CONFIG"] = str(args.config.resolve())
        cfg = load_config(yaml_path=args.config if args.config.is_file() else None)
        port = args.port or cfg.port
        uvicorn.run("backend.api.app:create_app", factory=True, host=args.host, port=port)
        return 0
    return asyncio.run(_run_async(args))


if __name__ == "__main__":
    sys.exit(cli())
