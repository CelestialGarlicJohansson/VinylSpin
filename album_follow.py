"""Follows an album by the clock (pure state: no threads, network, audio, or UI).

Shazam does not know every DJ mix or bootleg. Once the user says which track is starting, the track lengths
on Discogs tell when each following track begins. Time only counts while there is sound: pausing the disc
pauses the clock.
"""
from __future__ import annotations

import math

PAUSE_SEC = 5.0  # This much silence means the disc was paused...
PAUSE_NEAR_CHANGE_SEC = 12.0  # ...but tracks often fade out, so allow more silence around a track change.
NEAR_CHANGE_SEC = 10.0
SCROBBLE_AFTER_SEC = 15.0  # Sound that has to be heard before a followed track counts as played.
END_SEC = 30.0  # A disc or side may end this much before or after the length on Discogs.
END_SILENCE_SEC = 20.0  # Silence that ends a last track of unknown length.
LONG_SILENCE_SEC = 15.0  # After this much silence it may be another disc: a changer needs about 20 s.


def parse_length(text) -> int:
    """Discogs duration ("4:23", "1:02:03") in seconds, or 0 when it is missing or unreadable."""
    parts = str(text or "").strip().split(":")
    if not 2 <= len(parts) <= 3 or not all(p.isascii() and p.isdigit() for p in parts):
        return 0
    total = 0
    for part in parts:
        total = total * 60 + int(part)
    return total


class AlbumClock:
    def __init__(self, lengths: list[int], sides: list[str], index: int, started_at: float, exact: bool = True):
        self.lengths = list(lengths)
        self.sides = list(sides)
        self.paused_at: float | None = None
        self.ended_at: float | None = None  # When the silence began that ended the side or disc.
        self._quiet_since: float | None = None
        self.move_to(index, started_at, exact)
        self.interrupted = False

    def move_to(self, index: int, started_at: float, exact: bool = True) -> None:
        """The track at ``index`` started at ``started_at``: a correction, not a normal track change."""
        self.index = index
        self.started_at = float(started_at)
        self.exact = exact  # False: a guess that can be half a minute off.
        self.doubtful = False  # Silent for so long that this may be another disc now.
        self.sound_sec = 0.0
        self.scrobbled = False
        self.interrupted = True  # Its start was not heard on schedule.

    def next_index(self) -> int | None:
        """The next track on the same side or disc, or None at the end of it."""
        i = self.index + 1
        return i if i < len(self.lengths) and self.sides[i] == self.sides[self.index] else None

    def elapsed(self, now: float) -> float:
        return max(0.0, (now if self.paused_at is None else self.paused_at) - self.started_at)

    def remaining(self, now: float) -> float:
        """Seconds until the next track, or infinity when this track's length is unknown."""
        if not self.lengths[self.index]:
            return math.inf
        return max(0.0, self.lengths[self.index] - self.elapsed(now))

    def start_of(self, index: int) -> float | None:
        """When track ``index`` starts or started, or None when that cannot be worked out."""
        first, last = sorted((index, self.index))
        between = self.lengths[first:last]
        if self.sides[index] != self.sides[self.index] or not all(between):
            return None
        return self.started_at + (sum(between) if index > self.index else -sum(between))

    def near_change(self, now: float, margin: float = NEAR_CHANGE_SEC) -> bool:
        return self.elapsed(now) < margin or self.remaining(now) < margin

    def hear(self, loud: bool, sec: float, now: float) -> list[str]:
        """Register ``sec`` seconds of audio ending at ``now``. Returns what happened, in order:
        "paused", "resumed", "track" (a new track began), "ended" (end of the side or disc)."""
        events: list[str] = []
        if not loud:
            if self._quiet_since is None:
                self._quiet_since = now - sec
            quiet, left = now - self._quiet_since, self.remaining(self._quiet_since)
            near_end = self.next_index() is None and left <= END_SEC
            limit = PAUSE_NEAR_CHANGE_SEC if near_end or self.near_change(self._quiet_since) else PAUSE_SEC
            if near_end and quiet >= limit or self._last_of_unknown_length() and quiet >= END_SILENCE_SEC:
                self.ended_at = self._quiet_since
                return ["ended"]
            if self.paused_at is None and quiet >= limit:
                self.paused_at = self._quiet_since
                self.interrupted = True
                events.append("paused")
            return events  # A track never changes during silence: the disc may have been stopped there.

        self._quiet_since = None
        if self.paused_at is not None:
            silence = (now - sec) - self.paused_at
            self.started_at += silence
            self.doubtful = self.doubtful or silence >= LONG_SILENCE_SEC
            self.paused_at = None
            events.append("resumed")
        self.sound_sec += sec
        while self.lengths[self.index] and now - self.started_at >= self.lengths[self.index]:
            following = self.next_index()
            if following is None:
                if now - self.started_at >= self.lengths[self.index] + END_SEC:
                    events.append("ended")
                break  # Until then, wait for the silence at the end.
            self.started_at += self.lengths[self.index]
            self.index = following
            self.sound_sec = 0.0
            self.scrobbled = False
            self.interrupted = False
            events.append("track")
        return events

    def _last_of_unknown_length(self) -> bool:
        return self.index == len(self.lengths) - 1 and not self.lengths[self.index]

    def scrobble_due(self) -> bool:
        """True once per track, when enough of it was heard."""
        need = min(SCROBBLE_AFTER_SEC, (self.lengths[self.index] or math.inf) / 2)
        if self.scrobbled or self.sound_sec < need:
            return False
        self.scrobbled = True
        return True
