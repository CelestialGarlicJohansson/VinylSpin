"""Reads an album from music files: what is in the tags, or else what the file names say. Nothing is ever written.

The page plays the files itself (WebView2, the browser part of Edge), so only what it can play is listed.
"""
from __future__ import annotations

import base64
import math
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from tinytag import TinyTag

PLAYABLE = {
    ".flac": "FLAC", ".mp3": "MP3", ".m4a": "AAC", ".ogg": "OGG", ".oga": "OGG", ".opus": "Opus", ".wav": "WAV",
}
OTHER_MUSIC = {
    ".aif": "AIFF", ".aiff": "AIFF", ".aifc": "AIFF", ".alac": "Apple Lossless", ".wma": "WMA", ".ape": "APE",
    ".wv": "WavPack", ".dsf": "DSD", ".dff": "DSD",
}
MAX_FILES = 1000  # Somebody may open the folder with all their music.
MAX_COVER = 5_000_000  # Bytes.
COVER_NAMES = ("cover", "folder", "front", "album")
IMAGE_TYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}
VARIOUS = "Various Artists"
_DISC_FOLDER_RE = re.compile(r"^(?:cd|dis[ck])[\s._-]*(\d{1,2})\b", re.IGNORECASE)
# Without tags. Bandcamp names its files "Artist - Album - 01 Title".
_NAME_RES = (
    re.compile(r"^(?P<artist>.+?) - (?P<album>.+) - (?P<number>\d{2,3}) (?P<title>.+)$"),
    re.compile(r"^(?P<number>\d{1,3})\s*[-._)]\s*(?P<artist>.+?) - (?P<title>.+)$"),
    re.compile(r"^(?:(?P<number>\d{1,3})\s*[-._)]\s*|(?P<number2>\d{2,3})\s+)(?P<title>.+)$"),
    re.compile(r"^(?P<artist>.+?) - (?P<title>.+)$"),
)


class NothingToPlay(Exception):
    """There is no music in what was opened. The text says why."""


@dataclass
class Track:
    path: Path
    title: str
    artist: str
    album: str
    album_artist: str
    year: str
    disc: int
    number: int
    length: float  # Seconds, 0 = unknown.
    kind: str  # "FLAC"
    quality: str  # "24-bit / 48 kHz"
    side: str = ""  # The tab it is listed under.
    cover: str = ""  # As a data: URL, because the page cannot look into the file.


@dataclass
class Album:
    tracks: list[Track]
    artist: str
    title: str
    year: str
    skipped: dict[str, int]  # Music the page cannot play, by type.
    unreadable: int
    more: bool  # There were more than MAX_FILES.

    def sides(self) -> list[str]:
        return list(dict.fromkeys(t.side for t in self.tracks))


def _find(paths: list[Path]) -> tuple[list[Path], bool]:
    """Every file in these files and folders, folders in the order of their names."""
    found: list[Path] = []
    for path in paths:
        if path.is_dir():
            files = (p for p in path.rglob("*") if p.suffix.lower() in PLAYABLE or p.suffix.lower() in OTHER_MUSIC)
            inside = [p for p in files if not p.name.startswith("._") and p.is_file()]  # "._" files are leftovers of a Mac.
            found += sorted(inside, key=lambda p: [part.lower() for part in p.parts])
        elif path.is_file():
            found.append(path)
    found = list(dict.fromkeys(found))
    return found[:MAX_FILES], len(found) > MAX_FILES


def _from_name(path: Path) -> dict[str, str]:
    for pattern in _NAME_RES:
        m = pattern.match(path.stem.strip())
        if m:
            found = {k: v.strip() for k, v in m.groupdict().items() if v}
            if "number2" in found:
                found["number"] = found.pop("number2")
            return found
    return {"title": path.stem.strip()}


def _text(value) -> str:
    return " ".join(str(value or "").replace("\x00", " ").split())


def _album_folder(path: Path) -> Path:
    """Where the album is: above "CD1" and "CD2"."""
    return path.parent.parent if _DISC_FOLDER_RE.match(path.parent.name) else path.parent


def _read(path: Path) -> Track | None:
    """None for a file that is not what its name says, or that the page cannot play."""
    tag = TinyTag.get(path)
    kind = PLAYABLE[path.suffix.lower()]
    if kind == "AAC" and "alac" in (tag.mime_type or "").lower():
        return None
    named = {} if tag.title and tag.artist and tag.track else _from_name(path)
    if tag.title:
        named.pop("title", None)  # The name only fills the gaps.
    in_folder = _DISC_FOLDER_RE.match(path.parent.name)
    if tag.bitdepth and tag.samplerate and tag.is_lossless:
        quality = f"{tag.bitdepth}-bit / {tag.samplerate / 1000:g} kHz"
    else:
        quality = f"{tag.bitrate:.0f} kbps" if tag.bitrate else ""
    return Track(
        path=path,
        title=_text(tag.title) or named.get("title") or path.stem,
        artist=_text(tag.artist) or _text(tag.albumartist) or named.get("artist", ""),
        album=_text(tag.album) or named.get("album", ""),
        album_artist=_text(tag.albumartist),
        year=_text(tag.year)[:4],
        disc=int(tag.disc or (in_folder[1] if in_folder else 1)),
        number=int(tag.track or named.get("number") or 0),
        length=float(tag.duration or 0),
        kind=kind,
        quality=quality,
    )


def _data_url(kind: str, data: bytes) -> str:
    if kind not in IMAGE_TYPES.values() or not 0 < len(data) <= MAX_COVER:
        return ""
    return f"data:{kind};base64,{base64.b64encode(data).decode('ascii')}"


def _cover(tracks: list[Track]) -> str:
    """The picture inside the first file, or else the one next to it."""
    try:
        image = TinyTag.get(tracks[0].path, image=True).images.any
        inside = _data_url((image.mime_type or "").replace("image/jpg", "image/jpeg"), image.data) if image else ""
        if inside:
            return inside
    except Exception:  # noqa: BLE001 - a damaged picture is no reason not to play the music.
        pass
    for folder in dict.fromkeys((tracks[0].path.parent, _album_folder(tracks[0].path))):
        try:
            pictures = {p.stem.lower(): p for p in folder.iterdir() if p.suffix.lower() in IMAGE_TYPES}
            for name in COVER_NAMES:
                if name in pictures and pictures[name].stat().st_size <= MAX_COVER:
                    return _data_url(IMAGE_TYPES[pictures[name].suffix.lower()], pictures[name].read_bytes())
        except OSError:
            continue
    return ""


def _artist_of(tracks: list[Track]) -> str:
    """The artist of the whole album."""
    named = Counter(t.album_artist for t in tracks if t.album_artist)
    if named:
        return named.most_common(1)[0][0]
    artists = {t.artist for t in tracks if t.artist}
    return artists.pop() if len(artists) == 1 else VARIOUS if artists else ""


def open_music(paths) -> Album:
    """The music in these files and folders, in playing order. Raises NothingToPlay."""
    paths = [Path(p) for p in paths]
    files, more = _find(paths)
    skipped: Counter = Counter()
    unreadable, groups = 0, {}
    for path in files:
        ending = path.suffix.lower()
        if ending not in PLAYABLE:
            if ending in OTHER_MUSIC:
                skipped[OTHER_MUSIC[ending]] += 1
            continue
        try:
            track = _read(path)
        except Exception:  # noqa: BLE001 - tinytag has many ways to refuse a damaged file.
            unreadable += 1
            continue
        if track is None:
            skipped["Apple Lossless"] += 1
            continue
        # Not by artist: on a compilation every track has its own.
        groups.setdefault((track.album.casefold(), _album_folder(path)), []).append(track)
    if not groups:
        raise NothingToPlay(_why_nothing(paths, skipped, unreadable))

    tracks: list[Track] = []
    names: Counter = Counter()
    for group in groups.values():
        # Tracks without a number come last.
        group.sort(key=lambda t: (t.disc, t.number or math.inf, [part.lower() for part in t.path.parts]))
        cover, artist, discs = _cover(group), _artist_of(group), {t.disc for t in group}
        name = group[0].album or _album_folder(group[0].path).name or "Files"
        names[name] += 1
        shown = name if names[name] == 1 else f"{name} ({names[name]})"
        for i, track in enumerate(group):
            track.cover, track.album_artist = cover, artist
            track.number = track.number or i + 1
            if len(groups) > 1:
                track.side = shown
            else:
                track.side = f"Disc {track.disc}" if len(discs) > 1 else "Album"
        tracks += group
    one = len(groups) == 1
    return Album(
        tracks=tracks,
        artist=tracks[0].album_artist if one else "",
        title=(tracks[0].album or _album_folder(tracks[0].path).name) if one else f"{len(groups)} albums",
        year=tracks[0].year if one else "",
        skipped=dict(skipped),
        unreadable=unreadable,
        more=more,
    )


def _why_nothing(paths: list[Path], skipped: Counter, unreadable: int) -> str:
    if skipped:
        return f"VinylSpin cannot play {', '.join(skipped)}. FLAC, MP3, AAC, OGG, Opus and WAV work."
    if unreadable:
        return "These files are damaged, or they are not music."
    zips = any(p.suffix.lower() == ".zip" or p.is_dir() and any(p.glob("*.zip")) for p in paths)
    if zips:
        return "The music is still in a zip file. Right-click it, choose Extract All, and open the new folder."
    return "There is no music in there. FLAC, MP3, AAC, OGG, Opus and WAV work."
