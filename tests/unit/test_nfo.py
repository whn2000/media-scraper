"""Unit tests for Jellyfin NFO rendering, round-trip parsing, and idempotency."""

from __future__ import annotations

import os
import time
from pathlib import Path

from backend.output.nfo import NfoData, parse_nfo, render_nfo_xml, write_nfo_if_changed


def test_nfo_movie_and_musicvideo_render_and_roundtrip(tmp_path: Path) -> None:
    movie_nfo = NfoData(
        kind="movie",
        title="Justin Bieber: Coachella Festival 2026 & Live",
        original_title="Coachella Festival 2026",
        year=2026,
        premiered="2026-04-11",
        plot="Live at Indio, CA.",
        tmdb_id="999001",
        genres=["音乐节", "演唱会"],
        tags=["Coachella"],
        artists=["Justin Bieber"],
        lockdata=True,
    )
    movie_xml = render_nfo_xml(movie_nfo)
    assert movie_xml.startswith('<?xml version="1.0" encoding="utf-8" standalone="yes"?>')
    assert '<uniqueid type="tmdb" default="true">999001</uniqueid>' in movie_xml
    assert "<type>Artist</type>" in movie_xml
    assert "<lockdata>true</lockdata>" in movie_xml

    movie_path = tmp_path / "movie.nfo"
    assert write_nfo_if_changed(movie_nfo, movie_path) is True
    parsed_movie = parse_nfo(movie_path)
    assert parsed_movie.kind == "movie"
    assert parsed_movie.title == movie_nfo.title
    assert parsed_movie.tmdb_id == "999001"
    assert parsed_movie.artists == ["Justin Bieber"]
    assert parsed_movie.genres == ["音乐节", "演唱会"]
    assert parsed_movie.lockdata is True

    mv_nfo = NfoData(
        kind="musicvideo",
        title="I Knew You Were Trouble",
        artists=["Taylor Swift"],
        album="Red",
        year=2012,
        premiered="2012-10-22",
        genres=["Pop"],
        tags=["MV", "1080p"],
        directors=["Anthony Mandler"],
        lockdata=True,
    )
    mv_path = tmp_path / "Taylor Swift - I Knew You Were Trouble (2012).nfo"
    assert write_nfo_if_changed(mv_nfo, mv_path) is True
    parsed_mv = parse_nfo(mv_path)
    assert parsed_mv.kind == "musicvideo"
    assert parsed_mv.artists == ["Taylor Swift"]
    assert parsed_mv.album == "Red"
    assert parsed_mv.directors == ["Anthony Mandler"]
    assert parsed_mv.tags == ["MV", "1080p"]
    assert parsed_mv.lockdata is True


def test_write_nfo_if_changed_is_idempotent_and_honors_dry_run(tmp_path: Path) -> None:
    data = NfoData(kind="musicvideo", title="Mockingbird", artists=["Eminem"], year=2004, lockdata=True)
    target = tmp_path / "Mockingbird.nfo"

    assert write_nfo_if_changed(data, target, dry_run=True) is True
    assert not target.exists()

    assert write_nfo_if_changed(data, target) is True
    old_mtime = os.stat(target).st_mtime_ns - 10_000_000_000
    os.utime(target, ns=(old_mtime, old_mtime))
    time.sleep(0.02)

    assert write_nfo_if_changed(data, target) is False
    assert os.stat(target).st_mtime_ns == old_mtime
