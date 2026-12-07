"""Jellyfin 12.4 XML NFO reader, renderer, and idempotent writer."""

from __future__ import annotations

import os
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field


class NfoData(BaseModel):
    """Structured representation of Jellyfin <movie> and <musicvideo> NFO files."""

    kind: Literal["movie", "musicvideo"] = "movie"
    title: str
    original_title: str | None = None
    year: int | None = None
    premiered: str | None = None
    plot: str | None = None
    tmdb_id: str | None = None
    imdb_id: str | None = None
    artists: list[str] = Field(default_factory=list)
    album: str | None = None
    genres: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    directors: list[str] = Field(default_factory=list)
    lockdata: bool = False


def build_nfo_element(data: NfoData) -> ET.Element:
    """Build an XML ElementTree element for a movie or musicvideo NFO."""
    root = ET.Element(data.kind)
    ET.SubElement(root, "title").text = data.title
    if data.kind == "movie":
        if data.original_title:
            ET.SubElement(root, "originaltitle").text = data.original_title
        for artist in data.artists:
            ET.SubElement(root, "artist").text = artist
            act = ET.SubElement(root, "actor")
            ET.SubElement(act, "name").text = artist
            ET.SubElement(act, "type").text = "Artist"
        if data.year is not None:
            ET.SubElement(root, "year").text = str(data.year)
        if data.premiered:
            ET.SubElement(root, "premiered").text = data.premiered
        if data.plot:
            ET.SubElement(root, "plot").text = data.plot
        if data.tmdb_id:
            ET.SubElement(root, "tmdbid").text = str(data.tmdb_id)
            uid = ET.SubElement(root, "uniqueid", {"type": "tmdb", "default": "true"})
            uid.text = str(data.tmdb_id)
        if data.imdb_id:
            uid_imdb = ET.SubElement(root, "uniqueid", {"type": "imdb"})
            uid_imdb.text = str(data.imdb_id)
        for genre in data.genres:
            ET.SubElement(root, "genre").text = genre
        for tag in data.tags:
            ET.SubElement(root, "tag").text = tag
        if data.lockdata:
            ET.SubElement(root, "lockdata").text = "true"
    else:
        for artist in data.artists:
            ET.SubElement(root, "artist").text = artist
        if data.album:
            ET.SubElement(root, "album").text = data.album
        if data.year is not None:
            ET.SubElement(root, "year").text = str(data.year)
        if data.premiered:
            ET.SubElement(root, "premiered").text = data.premiered
        if data.plot:
            ET.SubElement(root, "plot").text = data.plot
        for director in data.directors:
            ET.SubElement(root, "director").text = director
        for genre in data.genres or ["Music Video"]:
            ET.SubElement(root, "genre").text = genre
        for tag in data.tags:
            ET.SubElement(root, "tag").text = tag
        if data.lockdata:
            ET.SubElement(root, "lockdata").text = "true"

    return root


def render_nfo_xml(data: NfoData) -> str:
    """Render NfoData as a UTF-8 Jellyfin-compliant XML string."""
    root = build_nfo_element(data)
    ET.indent(root, space="  ")
    return (
        '<?xml version="1.0" encoding="utf-8" standalone="yes"?>\n'
        + ET.tostring(root, encoding="unicode")
        + "\n"
    )


def write_nfo_if_changed(data: NfoData, target: Path, *, dry_run: bool = False) -> bool:
    """Write NFO atomically only when rendered XML differs from existing file."""
    rendered = render_nfo_xml(data)
    if target.exists():
        try:
            if target.read_text(encoding="utf-8") == rendered:
                return False
        except OSError:
            pass
    if dry_run:
        return True
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
    target.write_text(rendered, encoding="utf-8")
    try:
        os.chmod(target, 0o644)
    except OSError:
        pass
    return True


def parse_nfo(path: Path) -> NfoData:
    """Parse an existing <movie> or <musicvideo> NFO file into NfoData."""
    tree = ET.parse(path)
    root = tree.getroot()
    kind: Literal["movie", "musicvideo"] = "musicvideo" if root.tag == "musicvideo" else "movie"

    def _text(tag: str) -> str | None:
        el = root.find(tag)
        return el.text.strip() if el is not None and el.text and el.text.strip() else None

    year_raw = _text("year")
    year = int(year_raw) if year_raw and year_raw.isdigit() else None

    tmdb_id = _text("tmdbid")
    imdb_id: str | None = None
    for uid in root.findall("uniqueid"):
        utype = (uid.attrib.get("type") or "").lower()
        val = uid.text.strip() if uid.text else ""
        if utype == "tmdb" and val and not tmdb_id:
            tmdb_id = val
        elif utype == "imdb" and val:
            imdb_id = val

    artists = [el.text.strip() for el in root.findall("artist") if el.text and el.text.strip()]
    if not artists:
        for actor in root.findall("actor"):
            name_el = actor.find("name")
            if name_el is not None and name_el.text and name_el.text.strip():
                artists.append(name_el.text.strip())

    genres = [el.text.strip() for el in root.findall("genre") if el.text and el.text.strip()]
    tags = [el.text.strip() for el in root.findall("tag") if el.text and el.text.strip()]
    directors = [el.text.strip() for el in root.findall("director") if el.text and el.text.strip()]
    lock_raw = (_text("lockdata") or "").lower()

    return NfoData(
        kind=kind,
        title=_text("title") or path.stem,
        original_title=_text("originaltitle"),
        year=year,
        premiered=_text("premiered"),
        plot=_text("plot"),
        tmdb_id=tmdb_id,
        imdb_id=imdb_id,
        artists=artists,
        album=_text("album"),
        genres=genres,
        tags=tags,
        directors=directors,
        lockdata=(lock_raw == "true"),
    )
