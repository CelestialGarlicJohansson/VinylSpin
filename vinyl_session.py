"""Pure session/confirmation state for VinylSpin (no GUI, audio, or network imports).

A detection is CONFIRMED when any of these holds:
  (a) it is Discogs-confirmed: the collection match resolved to a non-empty track title AND the
      detection did not come from the local fingerprint matcher (``source != "local_fp"``);
  (b) the same track key was detected on 2 consecutive samples within ``confirm_window_sec``;
  (c) the user clicked the track in the tracklist (``confirm_manual``).

Only confirmed detections may scrobble, update Discord, log a missing record, save a LocalFP entry,
or set the active-release lock. Local fingerprint detections are never Discogs-confirmed, so they
always need 2 consecutive hits.

Album lock: once a release is locked (``lock_release_id``), a detection that points at a DIFFERENT
release (or at no release at all) is "leaving the lock" and needs extra consecutive hits, because
sample-heavy records make Shazam attribute interludes to unrelated tracks:
  * Discogs-confirmed candidate on another release -> ``LEAVE_LOCK_HITS_DISCOGS`` hits;
  * anything else (unmatched / sample / LocalFP)    -> ``LEAVE_LOCK_HITS`` hits.
Track changes inside the locked release keep the normal rules above.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass

REQUIRED_HITS = 2
LEAVE_LOCK_HITS_DISCOGS = 2
LEAVE_LOCK_HITS = 3


def is_discogs_confirmed(match: dict | None, source: str | None) -> bool:
    """True only for an authoritative Discogs hit: non-empty matched track and not a LocalFP guess."""
    if not match or (source or "") == "local_fp":
        return False
    return bool((match.get("matched_track") or "").strip())


@dataclass(frozen=True)
class Decision:
    confirmed: bool  # Safe to act on (or already acted on, see is_new).
    is_new: bool  # Confirmed AND different from the previously confirmed track: run side effects once.
    reason: str  # "discogs" | "repeat_hits" | "unchanged" | "pending"
    hits: int  # Consecutive hits seen for this key (1 while pending).
    required: int = REQUIRED_HITS  # Hits this candidate needs before it is confirmed (3 to leave a lock).


class SessionState:
    def __init__(self, confirm_window_sec: float):
        self.confirm_window_sec = float(confirm_window_sec)
        self._lock = threading.RLock()
        self.reset()

    def reset(self) -> None:
        """Forget everything (Stop/Start, inactivity timeout)."""
        with self._lock:
            self.last_track_key = ""
            self.last_artist = ""
            self.pending_key = ""
            self.pending_ts = 0.0
            self.pending_count = 0
            self.lock_release_id: int | str | None = None
            self.lock_source = ""  # "" (no lock) | "detected" | "manual"

    def _clear_pending(self) -> None:
        self.pending_key = ""
        self.pending_ts = 0.0
        self.pending_count = 0

    def _commit(self, track_key: str, artist: str, release_id, source: str) -> None:
        self.last_track_key = track_key
        self.last_artist = artist
        self.lock_release_id = release_id
        self.lock_source = source if release_id is not None else ""
        self._clear_pending()

    def observe(
        self,
        track_key: str,
        artist: str,
        *,
        discogs_confirmed: bool,
        release_id: int | str | None = None,
        now: float | None = None,
    ) -> Decision:
        """Register one detected sample and decide whether it is confirmed."""
        ts = time.time() if now is None else now
        with self._lock:
            if track_key == self.last_track_key:
                self._clear_pending()
                return Decision(True, False, "unchanged", REQUIRED_HITS, REQUIRED_HITS)

            if discogs_confirmed and not self.is_leaving_lock(release_id):
                self._commit(track_key, artist, release_id, "detected")
                return Decision(True, True, "discogs", 1, 1)

            required = self.required_hits(discogs_confirmed, release_id)
            still_fresh = (ts - self.pending_ts) <= self.confirm_window_sec
            if track_key == self.pending_key and still_fresh:
                self.pending_count += 1
                self.pending_ts = ts
            else:
                self.pending_key = track_key
                self.pending_ts = ts
                self.pending_count = 1

            if self.pending_count >= required:
                hits = self.pending_count
                self._commit(track_key, artist, release_id, "detected")
                return Decision(True, True, "repeat_hits", hits, required)
            return Decision(False, False, "pending", self.pending_count, required)

    def is_leaving_lock(self, release_id: int | str | None) -> bool:
        """True when a release is locked and this candidate points at another release (or none)."""
        with self._lock:
            if self.lock_release_id is None:
                return False
            if release_id is None:
                return True
            return str(release_id) != str(self.lock_release_id)

    def required_hits(self, discogs_confirmed: bool, release_id: int | str | None = None) -> int:
        """Consecutive hits a candidate needs: 2 normally, 2-3 to leave the active release's lock."""
        with self._lock:
            if self.is_leaving_lock(release_id):
                return LEAVE_LOCK_HITS_DISCOGS if discogs_confirmed else LEAVE_LOCK_HITS
            return REQUIRED_HITS

    def observe_miss(self) -> None:
        """A sample with no detection breaks the 'consecutive' chain: drop any pending candidate."""
        with self._lock:
            self._clear_pending()

    def confirm_manual(self, track_key: str, artist: str, release_id: int | str | None = None) -> None:
        """The user clicked a track in the tracklist: it is confirmed and locks the release."""
        with self._lock:
            self._commit(track_key, artist, release_id, "manual")


def observe_detection(
    session: SessionState,
    track_key: str,
    artist: str,
    match: dict | None,
    source: str | None,
    now: float | None = None,
) -> Decision:
    """Gate a detection on the Discogs collection before it reaches the session.

    Only Discogs-matched tracks can be confirmed here. Anything else (no collection match, an
    album-only match, or a LocalFP guess) is reported as ``reason="not_in_discogs"``, never confirmed,
    and breaks the consecutive-hit chain. The caller must not scrobble, log, or learn from it.
    """
    if not is_discogs_confirmed(match, source):
        session.observe_miss()
        return Decision(False, False, "not_in_discogs", 0)
    return session.observe(
        track_key,
        artist,
        discogs_confirmed=True,
        release_id=match.get("id"),
        now=now,
    )
