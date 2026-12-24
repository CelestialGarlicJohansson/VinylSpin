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
        self.hard_lock = False  # Picker lock: other releases are refused outright (see observe).
        self.reset()

    def reset(self) -> None:
        """Forget the spin (inactivity timeout). Stop/Start does NOT reset: see drop_pending.

        Under a picker lock the release lock AND the confirmed track survive: the record is still on the
        platter, so the locked track stays known. Only release_hard_lock() clears them.
        """
        with self._lock:
            self.pending_key = ""
            self.pending_ts = 0.0
            self.pending_count = 0
            if not self.hard_lock:
                self.last_track_key = ""
                self.last_artist = ""
                self.lock_release_id = None
                self.lock_source = ""  # "" (no lock) | "detected" | "manual"

    def _clear_pending(self) -> None:
        self.pending_key = ""
        self.pending_ts = 0.0
        self.pending_count = 0

    def drop_pending(self) -> None:
        """Start Listening: discard a half-confirmed candidate but keep the confirmed track.

        Keeping it means a song that is still playing after Stop/Start counts as unchanged, so it is not
        scrobbled a second time.
        """
        with self._lock:
            self._clear_pending()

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
        """A sample with no detection breaks the 'consecutive' chain: drop any pending candidate.

        Under a picker lock a miss is kept: Shazam often returns nothing for a bootleg even when the
        track is playing, so silence is not evidence against a pending candidate on the locked release.
        """
        with self._lock:
            if self.hard_lock:
                return
            self._clear_pending()

    def confirm_manual(self, track_key: str, artist: str, release_id: int | str | None = None) -> None:
        """The user clicked a track in the tracklist: it is confirmed and locks the release."""
        with self._lock:
            self._commit(track_key, artist, release_id, "manual")

    def forget_track(self) -> None:
        """The confirmed track was not heard long enough to count: hearing it again starts it anew."""
        with self._lock:
            self.last_track_key = ""

    def set_hard_lock(self, release_id: int | str, track_key: str = "", artist: str = "") -> None:
        """Picker lock: stay on ``release_id``; candidates from any other release are refused."""
        with self._lock:
            self.hard_lock = True
            self._commit(track_key, artist, release_id, "manual")

    def switch_release(self, release_id: int | str | None) -> None:
        """The playing track belongs to another copy of the album (or none). No effect under a picker lock."""
        with self._lock:
            if not self.hard_lock:
                self.lock_release_id = release_id
                self.lock_source = self.lock_source if release_id is not None else ""

    def release_hard_lock(self) -> None:
        """Unlock: back to full auto-detection. The spin state is kept until the next detection."""
        with self._lock:
            self.hard_lock = False
            self.lock_release_id = None
            self.lock_source = ""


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
    if not match or match.get("id") is None:
        session.observe_miss()
        return Decision(False, False, "not_in_discogs", 0)
    if not is_discogs_confirmed(match, source) and (source or "") != "local_fp":
        session.observe_miss()
        return Decision(False, False, "not_in_discogs", 0)
    if session.hard_lock and str(match.get("id")) != str(session.lock_release_id):
        # Picker lock: another release (including a studio album named in a live recording) is refused.
        session.observe_miss()
        return Decision(False, False, "locked_out", 0)
    # A learned (local_fp) match points at a release in your collection, so it may count, but it is never
    # Discogs-confirmed: it needs REQUIRED_HITS consecutive samples like any other unconfirmed candidate.
    return session.observe(
        track_key,
        artist,
        discogs_confirmed=is_discogs_confirmed(match, source),
        release_id=match.get("id"),
        now=now,
    )
