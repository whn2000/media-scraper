"""PT-seeding-safe physical-drive-aware hardlink primitives."""

from __future__ import annotations

import os
import stat
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

LinkStatus = Literal["linked", "exists", "would_link"]
DEFAULT_SIDECAR_EXCLUDES: set[str] = {".nfo", ".jpg", ".jpeg", ".png", ".webp", ".lrc"}


class CrossDeviceLinkError(RuntimeError):
    """Raised when source and target live on different filesystems/devices."""


class UnsafePathError(ValueError):
    """Raised when a target path escapes the allowed target root directory."""


@dataclass(slots=True)
class TreeLinkReport:
    """Summary of recursive directory tree hardlinking."""

    linked: int = 0
    exists: int = 0
    would_link: int = 0
    target_files: list[Path] = field(default_factory=list)


@dataclass(slots=True)
class HardlinkAudit:
    """Result of verifying st_nlink >= 2 across linked media files."""

    total_files: int = 0
    bad_nlink: int = 0
    bad_paths: list[Path] = field(default_factory=list)


def _safe_chmod(path: Path, mode: int) -> None:
    try:
        os.chmod(path, mode)
    except OSError:
        pass


def _ensure_dir(path: Path) -> None:
    if not path.is_dir():
        path.mkdir(parents=True, exist_ok=True, mode=0o755)
    _safe_chmod(path, 0o755)


def _assert_within_root(target: Path, allowed_target_root: Path) -> Path:
    resolved_root = allowed_target_root.resolve(strict=False)
    resolved_target = target.resolve(strict=False)
    if resolved_target == resolved_root or not resolved_target.is_relative_to(resolved_root):
        raise UnsafePathError(f"Target path escapes allowed root {resolved_root}: {target}")
    return resolved_target


def _nearest_existing_dir(path: Path) -> Path:
    probe = path
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    return probe


def safe_hardlink(
    src: Path,
    dst: Path,
    allowed_target_root: Path,
    *,
    dry_run: bool = False,
    preserve_existing_cow: bool = False,
) -> LinkStatus:
    """Create an idempotent same-device hardlink from src to dst without copying."""
    _assert_within_root(dst, allowed_target_root)

    st_src = os.stat(src)
    if not stat.S_ISREG(st_src.st_mode):
        raise IsADirectoryError(f"Source is not a regular file: {src}")

    probe_dir = _nearest_existing_dir(dst.parent)
    st_dir = os.stat(probe_dir)
    if st_src.st_dev != st_dir.st_dev:
        raise CrossDeviceLinkError(f"Cross-device hardlink refused: {src} -> {dst}")

    if dry_run:
        if dst.exists():
            st_dst = os.stat(dst)
            if (st_dst.st_dev, st_dst.st_ino) == (st_src.st_dev, st_src.st_ino):
                return "exists"
            if preserve_existing_cow and dst.is_file() and st_dst.st_nlink == 1:
                return "exists"
        return "would_link"

    _ensure_dir(dst.parent)
    if os.stat(dst.parent).st_dev != st_src.st_dev:
        raise CrossDeviceLinkError(f"Cross-device hardlink refused: {src} -> {dst}")

    if dst.exists():
        st_dst = os.stat(dst)
        if (st_dst.st_dev, st_dst.st_ino) == (st_src.st_dev, st_src.st_ino):
            return "exists"
        if preserve_existing_cow and dst.is_file() and st_dst.st_nlink == 1:
            return "exists"
        dst.unlink()

    os.link(src, dst)
    return "linked"


def link_tree(
    src_root: Path,
    dst_root: Path,
    allowed_target_root: Path,
    *,
    dry_run: bool = False,
) -> TreeLinkReport:
    """Recursively mirror directory tree and hardlink every regular file."""
    _assert_within_root(dst_root, allowed_target_root)
    report = TreeLinkReport()

    if not dry_run:
        _ensure_dir(dst_root)

    for dirpath, _, filenames in os.walk(src_root):
        rel = os.path.relpath(dirpath, src_root)
        target_dir = dst_root if rel == "." else dst_root / rel
        if not dry_run:
            _ensure_dir(target_dir)
        for fn in sorted(filenames):
            src_file = Path(dirpath) / fn
            dst_file = target_dir / fn
            status = safe_hardlink(src_file, dst_file, allowed_target_root, dry_run=dry_run)
            if status == "linked":
                report.linked += 1
            elif status == "exists":
                report.exists += 1
            else:
                report.would_link += 1
            report.target_files.append(dst_file)

    return report


def verify_hardlinks(
    target_root: Path,
    exclude_exts: set[str] | None = None,
) -> HardlinkAudit:
    """Audit all non-sidecar media files under target_root to verify st_nlink >= 2."""
    excludes = DEFAULT_SIDECAR_EXCLUDES if exclude_exts is None else {e.lower() for e in exclude_exts}
    audit = HardlinkAudit()
    if not target_root.is_dir():
        return audit

    for dirpath, _, filenames in os.walk(target_root):
        for fn in sorted(filenames):
            fpath = Path(dirpath) / fn
            if fpath.suffix.lower() in excludes:
                continue
            audit.total_files += 1
            if os.stat(fpath).st_nlink < 2:
                audit.bad_nlink += 1
                audit.bad_paths.append(fpath)

    return audit


def cleanup_orphans(
    tracked_paths: list[Path],
    active_paths: set[Path],
    allowed_target_root: Path,
    *,
    dry_run: bool = False,
) -> list[Path]:
    """Unlink tracked stale target paths absent from active_paths and prune empty dirs."""
    resolved_root = allowed_target_root.resolve(strict=False)
    resolved_active = {p.resolve(strict=False) for p in active_paths}
    removed: list[Path] = []

    for candidate in tracked_paths:
        resolved = candidate.resolve(strict=False)
        if resolved == resolved_root or not resolved.is_relative_to(resolved_root):
            continue
        if resolved in resolved_active:
            continue
        if not (candidate.exists() or candidate.is_symlink()):
            continue

        removed.append(candidate)
        if dry_run:
            continue

        candidate.unlink()
        parent = candidate.parent
        while parent.resolve(strict=False) != resolved_root and parent.resolve(strict=False).is_relative_to(
            resolved_root
        ):
            try:
                parent.rmdir()
            except OSError:
                break
            parent = parent.parent

    return removed
