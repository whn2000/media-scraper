"""Shared pytest fixtures."""

from __future__ import annotations

from pathlib import Path

import pytest

from backend.core import AppConfig, Database, LibraryConfig


@pytest.fixture()
def tmp_config(tmp_path: Path) -> AppConfig:
    """Create a dual-drive AppConfig isolated under tmp_path."""
    drive_a = tmp_path / "drive_a"
    drive_b = tmp_path / "drive_b"
    data_dir = tmp_path / "data"
    for drv in (drive_a, drive_b):
        for rel in ("bd", "media/live", "mv", "link/bd", "link/concerts", "link/mv"):
            (drv / rel).mkdir(parents=True, exist_ok=True)
    data_dir.mkdir(parents=True, exist_ok=True)
    return AppConfig(
        drives=[str(drive_a), str(drive_b)],
        libraries={
            "bd": LibraryConfig(source_rel="bd", target_rel="link/bd", jellyfin_library_name="BD原盘"),
            "concerts": LibraryConfig(
                source_rel="media/live", target_rel="link/concerts", jellyfin_library_name="演唱会"
            ),
            "mv": LibraryConfig(source_rel="mv", target_rel="link/mv", jellyfin_library_name="MV"),
        },
        data_dir=data_dir,
    )


@pytest.fixture()
def test_db(tmp_config: AppConfig) -> Database:
    """Provide an initialized SQLite WAL Database under tmp_config.data_dir."""
    db = Database(tmp_config.db_path)
    db.initialize()
    return db
