"""The set list: what was played in this session, with the time and the tempo, as a text file to open or share.

The files are in ``%APPDATA%\\VinylSpin\\setlists``. A new one begins with the first track after the app was started, or
after a long break. Writing is best effort: a failed write must never stop the listening.
"""
from __future__ import annotations

import math
import os
import threading
from datetime import datetime
from pathlib import Path

NEW_LIST_SEC = 4 * 3600.0  # Nothing played for this long: the next track begins another set.
TEMPO_SEC = 300.0  # The tempo of a track is the one heard in this time after its start, or until the next track.


def set_lists_dir() -> Path:
    return Path(os.getenv("APPDATA", Path.home())) / "VinylSpin" / "setlists"


class SetList:
    def __init__(self, tempo_between, count) -> None:
        self._tempo_between = tempo_between  # (start, end) -> Tempo or None
        self._count = count  # () -> how the user counts, see Tempo.bpm
        self._lock = threading.Lock()  # Tracks come from several threads.
        self._rows: list[tuple[float, str, str, str]] = []  # (heard at, artist, track, album)
        self._path: Path | None = None
        self._written = ""

    def add(self, heard_at: float, artist: str, track: str, album: str) -> None:
        with self._lock:
            if self._rows and heard_at - self._rows[-1][0] > NEW_LIST_SEC:
                self._write()
                self._rows, self._path = [], None
            self._rows.append((float(heard_at), artist, track, album))
            self._rows.sort(key=lambda row: row[0])  # A track that waited for the user's OK comes late.
            self._write()

    def update(self) -> None:
        """The tempo of the latest track is known better now."""
        with self._lock:
            self._write()

    def path(self) -> Path | None:
        """The file of this session, or None as long as nothing was played."""
        with self._lock:
            self._write()
            return self._path

    def text(self) -> str:
        lines = [f"VinylSpin set list, {datetime.fromtimestamp(self._rows[0][0]):%Y-%m-%d}", ""] if self._rows else []
        starts = [row[0] for row in self._rows[1:]] + [math.inf]
        for (at, artist, track, album), following in zip(self._rows, starts):
            tempo = self._tempo_between(at, min(at + TEMPO_SEC, following))
            bpm = f"{tempo.bpm(self._count()):5.1f}" if tempo else "    -"
            lines.append(f"{datetime.fromtimestamp(at):%H:%M}  {bpm} BPM  {artist} - {track}" + (f" ({album})" if album else ""))
        return "\n".join(lines) + "\n"

    def _write(self) -> None:
        """Needs the lock."""
        text = self.text() if self._rows else ""
        if not text or self._path is not None and text == self._written:
            return
        try:
            path = self._path or set_lists_dir() / f"setlist-{datetime.fromtimestamp(self._rows[0][0]):%Y%m%d-%H%M%S}.txt"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8-sig")  # With a mark, so that every editor knows it is UTF-8.
            self._path, self._written = path, text
        except OSError:
            pass
