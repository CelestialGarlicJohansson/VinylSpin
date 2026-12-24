"""Follows an album by the clock (pure state: no threads, network, audio, or UI).

Shazam does not know every DJ mix or bootleg. Once the user says which track is starting, the track lengths
on Discogs tell when each following track begins. Time only counts while there is sound: pausing the disc
pauses the clock.
"""
from __future__ import annotations

PAUSE_SEC = 5.0  # This much silence means the disc was paused...
PAUSE_NEAR_CHANGE_SEC = 12.0  # ...but tracks often fade out, so allow more silence around a track change.
NEAR_CHANGE_SEC = 10.0
SCROBBLE_AFTER_SEC = 15.0  # Sound that has to be heard before a followed track counts as played.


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
    def __init__(self, lengths: list[int], sides: list[str], index: int, started_at: float):
        self.lengths = list(lengths)
        self.sides = list(sides)
        self.paused_at: float | None = None
        self._quiet_since: float | None = None
        self.move_to(index, started_at)
        self.interrupted = False

    def move_to(self, index: int, started_at: float) -> None:
        """The track at ``index`` started at ``started_at``: a correction, not a normal track change."""
        self.index = index
        self.started_at = float(started_at)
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
        return max(0.0, self.lengths[self.index] - self.elapsed(now))

    def near_change(self, now: float, margin: float = NEAR_CHANGE_SEC) -> bool:
        return self.elapsed(now) < margin or self.remaining(now) < margin

    def hear(self, loud: bool, sec: float, now: float) -> list[str]:
        """Register ``sec`` seconds of audio ending at ``now``. Returns what happened, in order:
        "paused", "resumed", "track" (a new track began), "ended" (end of the side or disc)."""
        events: list[str] = []
        if not loud:
            if self._quiet_since is None:
                self._quiet_since = now - sec
            limit = PAUSE_NEAR_CHANGE_SEC if self.near_change(self._quiet_since) else PAUSE_SEC
            if self.paused_at is None and now - self._quiet_since >= limit:
                self.paused_at = self._quiet_since
                self.interrupted = True
                events.append("paused")
            return events  # A track never changes during silence: the disc may have been stopped there.

        self._quiet_since = None
        if self.paused_at is not None:
            self.started_at += (now - sec) - self.paused_at
            self.paused_at = None
            events.append("resumed")
        self.sound_sec += sec
        while self.lengths[self.index] and now - self.started_at >= self.lengths[self.index]:
            following = self.next_index()
            if following is None:
                events.append("ended")
                break
            self.started_at += self.lengths[self.index]
            self.index = following
            self.sound_sec = 0.0
            self.scrobbled = False
            self.interrupted = False
            events.append("track")
        return events

    def scrobble_due(self) -> bool:
        """True once per track, when enough of it was heard."""
        need = min(SCROBBLE_AFTER_SEC, self.lengths[self.index] / 2)
        if self.scrobbled or self.sound_sec < need:
            return False
        self.scrobbled = True
        return True
