"""Records that are heard but are not in the Discogs collection (pure state: no threads, network, or UI).

Shazam regularly misreads interludes and samples as unrelated tracks, so one detection proves nothing.
A track has to be heard on consecutive samples before the user is asked about it, and nothing is ever
scrobbled until the user approves the record. A record is identified by its artist, because Shazam often
reports a different album name for each track. A DJ mix has many artists: once its tracks give the album away
(see ``find_release_by_tracks``), their records are merged into one.

Life of a record: "asking" (card on screen, tracks are held) -> "approved" (tracks go straight through)
or "ignored" (never asked about again until the app closes).
"""
from __future__ import annotations

import threading
from dataclasses import dataclass, field

from vinyl_gui import artists_match, key_part
from vinyl_session import LEAVE_LOCK_HITS, REQUIRED_HITS


@dataclass(frozen=True)
class HeardTrack:
    key: str
    artist: str
    track: str
    album: str
    cover: str
    heard_at: float  # First sample that heard it, so a late approval still scrobbles the real time.


@dataclass
class OffRecord:
    id: int
    artist: str
    album: str
    status: str = "asking"  # "asking" | "approved" | "ignored"
    held: list[HeardTrack] = field(default_factory=list)
    found_album: str = ""  # Album worked out from several tracks (a DJ mix); better than Shazam's per-track name.
    missing_key: str = ""  # Missing from Collection entry created for this card ("" when it was already listed).


@dataclass(frozen=True)
class OffDecision:
    kind: str  # "pending" | "ask" | "held" | "scrobble" | "unchanged" | "ignored"
    hits: int = 0
    required: int = 0
    record: OffRecord | None = None
    track: HeardTrack | None = None


def same_artist(a: str, b: str) -> bool:
    """``artists_match`` plus an exact comparison, because names without Latin letters normalize to nothing."""
    return artists_match(a, b) or (bool(a.strip()) and a.strip().casefold() == b.strip().casefold())


def off_track_key(artist: str, track: str) -> str:
    return f"{key_part(artist)}::{key_part(track)}"


class OffCollectionState:
    def __init__(self, confirm_window_sec: float):
        self.confirm_window_sec = float(confirm_window_sec)
        self._lock = threading.RLock()
        self._records: list[OffRecord] = []
        self._next_id = 1
        self._last_key = ""  # Last track that passed the hit count: more samples of it change nothing.
        self._current_id: int | None = None  # Record behind the most recent accepted sample.
        self._clear_chain()

    def _clear_chain(self) -> None:
        self._chain_key = ""
        self._chain_hits = 0
        self._chain_first = 0.0
        self._chain_last = 0.0

    def _find(self, artist: str) -> OffRecord | None:
        return next((r for r in reversed(self._records) if same_artist(artist, r.artist)), None)

    def _get(self, record_id) -> OffRecord | None:
        return next((r for r in self._records if str(r.id) == str(record_id)), None)

    def observe(
        self, artist: str, track: str, album: str = "", cover: str = "", *, leaving_release: bool, now: float,
        record_id: int | None = None,
    ) -> OffDecision:
        """Register one sample of a track with no collection match.

        ``leaving_release``: a collection release is active, so one more hit is needed (it is probably a
        sample or interlude on that record). ``record_id``: the caller knows the track is on this record's
        tracklist, so it belongs there whatever the artist (compilations).
        """
        with self._lock:
            rec = self._get(record_id) or self._find(artist)
            if rec is not None and rec.status == "ignored":
                self._clear_chain()
                return OffDecision("ignored", record=rec)

            key = off_track_key(artist, track)
            if key == self._last_key:
                self._clear_chain()
                self._current_id = rec.id if rec else None
                return OffDecision("unchanged", record=rec)

            required = LEAVE_LOCK_HITS if leaving_release else REQUIRED_HITS
            if key == self._chain_key and (now - self._chain_last) <= self.confirm_window_sec:
                self._chain_hits += 1
            else:
                self._chain_key, self._chain_hits, self._chain_first = key, 1, now
            self._chain_last = now
            if self._chain_hits < required:
                return OffDecision("pending", self._chain_hits, required, rec)

            hits = self._chain_hits
            heard = HeardTrack(key, artist, track, album, cover, self._chain_first)
            self._clear_chain()
            self._last_key = key
            if rec is None:
                rec = OffRecord(self._next_id, artist, album)
                self._next_id += 1
                self._records.append(rec)
                kind = "ask"
            else:
                kind = "scrobble" if rec.status == "approved" else "held"
            self._current_id = rec.id
            if kind != "scrobble":
                rec.held.append(heard)
            return OffDecision(kind, hits, required, rec, heard)

    def break_chain(self) -> None:
        """Anything else was heard (or nothing at all): the hits so far are no longer consecutive."""
        with self._lock:
            self._clear_chain()

    def on_collection_track(self, is_new: bool) -> None:
        """A collection track is confirmed. A new one also ends every approval."""
        with self._lock:
            self._clear_chain()
            self._current_id = None
            if is_new:
                self.end_approvals()

    def end_approvals(self) -> None:
        with self._lock:
            self._records = [r for r in self._records if r.status != "approved"]
            self._last_key = ""
            self._current_id = None

    def approve(self, record_id) -> tuple[list[HeardTrack], bool] | None:
        """(held tracks oldest first, is this record still the latest thing heard), or None if not asking."""
        with self._lock:
            rec = self._get(record_id)
            if rec is None or rec.status != "asking":
                return None
            rec.status = "approved"
            held, rec.held = rec.held, []
            return held, rec.id == self._current_id

    def merge(self, record_ids: list[int], album: str) -> tuple[OffRecord, list[HeardTrack]] | None:
        """These records turned out to be one album. Returns the record that is left and, when the user had
        already approved one of them, the held tracks to scrobble now."""
        with self._lock:
            recs = [r for r in self._records if r.id in record_ids and r.status != "ignored"]
            if not recs:
                return None
            keep = next((r for r in recs if r.status == "approved"), recs[0])
            keep.found_album = album
            keep.held = sorted((t for r in recs for t in r.held), key=lambda t: t.heard_at)
            gone = {r.id for r in recs if r is not keep}
            self._records = [r for r in self._records if r.id not in gone]
            if self._current_id in gone:
                self._current_id = keep.id
            release_now: list[HeardTrack] = []
            if keep.status == "approved":
                release_now, keep.held = keep.held, []
            return keep, release_now

    def ignore(self, record_id) -> OffRecord | None:
        with self._lock:
            rec = self._get(record_id)
            if rec is None or rec.status != "asking":
                return None
            rec.status = "ignored"
            rec.held = []
            if rec.id == self._current_id:
                self._current_id = None
            return rec

    def get(self, record_id) -> OffRecord | None:
        with self._lock:
            return self._get(record_id)

    def current_id(self) -> int | None:
        with self._lock:
            return self._current_id

    def confirm_manual(self, record_id: int, key: str) -> None:
        """The user clicked a track of this record: hearing it from now on changes nothing."""
        with self._lock:
            self._clear_chain()
            self._last_key = key
            self._current_id = record_id

    def prompt(self) -> dict | None:
        """What the card shows: the newest unanswered record, or None."""
        with self._lock:
            asking = [r for r in self._records if r.status == "asking"]
            if not asking:
                return None
            rec = asking[-1]
            last = rec.held[-1]
            return {
                "id": rec.id,
                "artist": rec.artist,
                "track": last.track,
                "album": rec.found_album or last.album,
                "art_url": last.cover,
                "held": len(rec.held),
                "more": len(asking) - 1,
            }
