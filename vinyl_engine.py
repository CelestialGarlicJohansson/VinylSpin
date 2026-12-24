"""Headless listening engine for the pywebview UI.

Owns the detection state machine that used to live in ``VinylScrobblerGUI._listen_loop`` (now the single
copy). It never touches a widget: every display update goes through ``emit(event, data)``, which the
bridge forwards to the page. Config globals are read as ``vg.X`` at call time because ``reload_config()``
rebinds them.
"""
from __future__ import annotations

import asyncio
import collections
import functools
import os
import threading
import time
from datetime import datetime

from dotenv import set_key
import numpy as np
from shazamio import Shazam

import media_format
import session_log
import vinyl_gui as vg
from engine_helpers import (
    app_format_text,
    build_tracklist,
    choose_input,
    classify_log,
    find_locked_track,
    find_track_index,
    group_inputs,
    pending_message,
    pressing_text,
    recognized_by_text,
    scrobble_release_id,
    search_collection,
    LEARN_SAMPLES_PER_TRACK,
    gate_message,
    learn_progress_message,
    should_idle,
    should_learn,
    should_recognize,
)
from album_follow import AlbumClock, parse_length
from off_collection import HeardTrack, OffCollectionState, OffRecord, off_track_key, same_artist
from vinyl_session import SessionState, observe_detection

LEVEL_STALE_SEC = 0.4  # A level older than this means no capture is running: the meter reads flat.
FLAT_DB = -120.0
DISC_CHANGE_SILENCE_SEC = 20.0  # Two silent samples in a row: the record was probably changed or flipped.
FOLLOW_CHECK_SEC = 30.0  # While following, ask Shazam this often whether the disc is still where we think it is.
FOLLOW_TOLERANCE_SEC = 45.0  # Tracks of a mix overlap: the neighbour this close to a change proves nothing.
CAPTURE_STALL_SEC = 10.0  # No audio blocks for this long: the input device is gone.
MIX_TRACKS = 6  # Latest unowned tracks compared to work out which mix or compilation is playing.


class VinylEngine:
    def __init__(self, emit):
        self._emit = emit
        self.stop_event = threading.Event()
        self.wake_event = threading.Event()
        self.worker_thread: threading.Thread | None = None
        self.sync_in_progress = False
        self.collection: list[dict] = []
        self.active_match: dict | None = None
        self.tracklist: dict | None = None
        self.latest_fingerprint: list[float] = []
        self.latest_fingerprint_ts = 0.0
        self.session = SessionState(2 * (vg.LISTEN_INTERVAL_SEC + vg.RECORD_SECONDS))
        self.off_collection = OffCollectionState(self.session.confirm_window_sec)
        self.status = "idle"
        self.discord_state = "idle"
        self._rpc_queue: list[dict] = []
        self._rpc_queue_lock = threading.Lock()
        self._presence: dict | None = None  # Latest Discord activity, so it can be restored after Stop/Start.
        self._presence_active = False  # Discord currently shows an activity from this app.
        self._quiet_since: float | None = None
        self._disc_changed = False  # A long silence since the last confirmed track.
        # Tracklists found on Discogs for albums that are not in the collection, by off-collection record id.
        self._off_releases: dict[int, dict] = {}
        self._off_tried: set[tuple] = set()
        self._off_looking: int | None = None
        self._off_scrobbled: dict[int, list[str]] = {}
        # Accepted tracks since the last disc change, as (record id, track), and their Discogs search results.
        self._off_heard: list[tuple[int, HeardTrack]] = []
        self._off_searches: dict[tuple, dict] = {}
        self._mix_lock = threading.Lock()
        self._spin: dict | None = None  # What _presence describes, so it can be relabeled for another format.
        self._level_db = FLAT_DB
        self._level_ts = 0.0
        # Picker-lock learning: the confirmed track the next snippets are saved under (None when not learning).
        self._learn: dict | None = None
        # Following a locked album by the clock (see album_follow). None when not following.
        self._follow: AlbumClock | None = None
        self._follow_match: dict | None = None
        self._follow_pending: tuple | None = None  # Scrobble of the current track, held until enough was heard.
        self._follow_vote = -1  # Another track Shazam named at the last check; twice in a row moves there.
        self._clicked: tuple | None = None  # (release id, track index, time) of the last click under a lock.
        self._seek = False  # Locked, but the position is unknown: keep recognizing instead of going idle.
        self._sound_since: float | None = None  # When sound came back after silence.
        self._last_hit_ts = 0.0  # Last sample that heard the confirmed track.
        self._sample_forced = False  # Sample Now forces one recognition cycle even while a locked track is known.

    # ---- plumbing -------------------------------------------------------------------------------
    def emit(self, event: str, data: dict | None = None) -> None:
        try:
            self._emit(event, data or {})
        except Exception:  # noqa: BLE001 - a broken page must never kill the listen loop.
            pass

    def log(self, message: str) -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        session_log.write(stamp, message)  # Also kept on disk so the run can be read without copying.
        self.emit("log", {"time": stamp, "message": message, "level": classify_log(message)})

    def _set_status(self, status: str) -> None:
        self.status = status
        self.emit("status", {"state": status})

    def is_listening(self) -> bool:
        return bool(self.worker_thread and self.worker_thread.is_alive() and not self.stop_event.is_set())

    # ---- meter (polled by the page; no event per audio block) -----------------------------------
    def on_level(self, db: float) -> None:
        self._level_db = float(db)
        self._level_ts = time.monotonic()

    def get_level(self) -> float:
        if not self.is_listening() or time.monotonic() - self._level_ts > LEVEL_STALE_SEC:
            return FLAT_DB
        return self._level_db

    # ---- services / config ----------------------------------------------------------------------
    def services(self) -> dict:
        lastfm = bool(vg.LASTFM_API_KEY and vg.LASTFM_API_SECRET and vg.LASTFM_SESSION_KEY)
        lb = bool(vg.LISTENBRAINZ_TOKEN)
        discord_text = {"active": "Discord RPC: Active", "error": "Discord RPC: Unavailable"}.get(
            self.discord_state, "Discord RPC: Idle"
        )
        return {
            "lastfm": {"on": lastfm, "text": "Last.fm: Scrobbling" if lastfm else "Last.fm: Off"},
            "listenbrainz": {"on": lb, "text": "ListenBrainz: Scrobbling" if lb else "ListenBrainz: Off"},
            "discord": {"on": self.discord_state == "active", "text": discord_text},
        }

    def publish_services(self) -> None:
        self.emit("services", self.services())

    def _set_discord(self, state: str) -> None:
        self.discord_state = state
        self.publish_services()

    def log_config_status(self) -> None:
        if vg.LISTENBRAINZ_TOKEN:
            self.log(f"[ListenBrainz] Scrobbling enabled (cooldown: {vg.SCROBBLE_COOLDOWN_SEC}s).")
        else:
            self.log("[ListenBrainz] Open Settings to add your ListenBrainz User Token.")
        if vg.LASTFM_API_KEY and vg.LASTFM_API_SECRET and vg.LASTFM_SESSION_KEY:
            self.log("[Last.fm] Direct scrobbling enabled.")

    def startup(self) -> None:
        self.log_config_status()
        self.sync_discogs(force=False)

    # ---- audio inputs ---------------------------------------------------------------------------
    def _persist_device(self, idx: str) -> None:
        os.environ["AUDIO_DEVICE_INDEX"] = idx
        set_key(str(vg.ENV_PATH), "AUDIO_DEVICE_INDEX", idx)

    def list_inputs(self, rescan: bool = False) -> dict:
        if rescan and not self.is_listening():
            try:  # PortAudio caches the device list; re-init so a freshly plugged-in UCA202 shows up.
                vg.sd._terminate()
                vg.sd._initialize()
            except Exception as e:  # noqa: BLE001
                self.log(f"[Audio] Could not rescan devices: {e}")
        try:
            items = group_inputs(vg.get_input_devices())
        except Exception as e:  # noqa: BLE001
            self.log(f"[Audio] Could not list input devices: {e}")
            items = []
        saved = os.getenv("AUDIO_DEVICE_INDEX", "").strip()
        selected = choose_input(items, saved)
        if selected and selected != saved:
            self._persist_device(selected)
        return {"items": items, "selected": selected}

    def select_input(self, dev_id: str) -> dict:
        dev_id = str(dev_id or "").strip()
        row = next((i for i in self.list_inputs()["items"] if i["id"] == dev_id), None)
        if row is None:
            return {"ok": False, "error": "Unknown input device."}
        self._persist_device(dev_id)
        self.log(f"[Audio] Selected input: {row['label']}")
        return {"ok": True}

    def selected_device_index(self) -> int | None:
        saved = os.getenv("AUDIO_DEVICE_INDEX", "").strip()
        return int(saved) if saved.isdigit() else None

    # ---- media format (what is playing: vinyl, CD, cassette) --------------------------------------
    def _store_medium(self, key: str) -> None:
        vg.MEDIA_FORMAT = key
        os.environ["MEDIA_FORMAT"] = key
        set_key(str(vg.ENV_PATH), "MEDIA_FORMAT", key)
        self.log(f"[Format] Now playing from: {media_format.label(key)}.")
        self.emit("medium", {"medium": key})

    def set_medium(self, key) -> dict:
        """The user says what is playing. Relabels the current track at once; never scrobbles it again."""
        key = str(key or "").strip().lower()
        if not media_format.is_known(key):
            return {"ok": False, "error": "Unknown format."}
        if key == vg.MEDIA_FORMAT:
            return {"ok": True}
        self._store_medium(key)
        self._relabel_spin()
        return {"ok": True}

    def _relabel_spin(self) -> None:
        spin = self._spin
        if spin is None:
            self.session.switch_release(None)
            return
        match = spin["match"]
        if match and not self.session.hard_lock:
            # The same track on the copy in the new format, if there is one.
            other = vg.match_collection(
                match.get("artist", ""), match.get("title", ""), spin["track"], self.collection,
                prefer_format=vg.MEDIA_FORMAT,
            )
            if other and other.get("matched_track") and other.get("id") != match.get("id"):
                match = spin["match"] = other
                spin["cover"] = other.get("cover_image") or spin["cover"]
                spin["side"] = ""
                spin.pop("entry", None)  # Row numbers belong to the other copy's tracklist.
                self._set_tracklist(other)
            self.session.switch_release(match.get("id"))
        self._presence = self._presence_for(spin)
        if self._presence_active or self._rpc_queue:
            self._queue_rpc_update(self._presence)
        if not spin["waiting"]:
            self._emit_now(spin)
        rec = self.off_collection.get(spin["off_id"]) if spin["off_id"] else None
        if rec:  # The other format may have a different layout.
            heard = HeardTrack("", spin["artist"], spin["track"], spin["album"], spin["cover"], spin["ts"])
            self._look_up_tracklist(rec, heard, other_format=True)

    # ---- Discogs sync ---------------------------------------------------------------------------
    def _on_sync_progress(self, current: int, total: int, label: str) -> None:
        if label:
            self.emit("sync", {"running": True, "current": current, "total": total, "label": label})

    def sync_discogs(self, force: bool = True) -> bool:
        if self.sync_in_progress:
            return False
        self.sync_in_progress = True
        self.emit("sync", {"running": True, "current": 0, "total": 0, "label": "Starting..."})

        def _run() -> None:
            try:
                self.collection = vg.sync_discogs_collection(
                    force=force, log_fn=self.log, progress_fn=self._on_sync_progress
                )
            except Exception as e:  # noqa: BLE001
                self.log(f"[Discogs] {'Force sync failed' if force else 'Sync error'}: {e}")
            finally:
                self.sync_in_progress = False
                self.emit(
                    "sync",
                    {"running": False, "count": len(self.collection), "username": vg.DISCOGS_USERNAME},
                )

        threading.Thread(target=_run, daemon=True).start()
        return True

    # ---- tracklist / now spinning ---------------------------------------------------------------
    def _set_tracklist(self, match: dict | None) -> None:
        self.active_match = match
        self.tracklist = build_tracklist(match)
        self.emit("tracklist", {"tracklist": self.tracklist, "looking": match is None and self._off_looking is not None})

    def _now_payload(self, match: dict, artist: str, track: str, pressing: str, art_url: str, source: str) -> dict:
        tracks = self.tracklist["tracks"] if self.tracklist else []
        # Under a picker lock the title must match a track exactly ("Schism" is not "Schism Intro").
        if self.session.hard_lock:
            idx = find_locked_track(tracks, track)
        else:
            idx = find_track_index(tracks, track)
        rid = match.get("id")
        return {
            "artist": artist,
            "track": track,
            "album": match.get("title", ""),
            "year": match.get("year"),
            "format": pressing,
            "release_id": rid,
            "discogs_url": vg.discogs_release_url(rid),
            "art_url": art_url,
            "source": source,
            "track_index": idx,
            "side": tracks[idx]["side"] if idx >= 0 else "",
        }

    def _set_spin(
        self, artist: str, track: str, album: str, cover: str, ts: float, match: dict | None,
        source: str = "shazam", side: str = "", waiting: bool = False, off_id: int | None = None,
    ) -> dict:
        """Remember what is playing and build its Discord activity. ``match`` None = not in the collection."""
        self._spin = {
            "artist": artist, "track": track, "album": album, "cover": cover, "ts": int(ts),
            "match": match, "source": source, "side": side, "waiting": waiting,
            "off_id": off_id,
        }
        self._presence = self._presence_for(self._spin)
        return self._spin

    def _server_line(self, artist: str, track: str) -> str:
        return f"{artist} - {track} - {media_format.label(vg.MEDIA_FORMAT)}"

    def _presence_for(self, spin: dict) -> dict:
        match = spin["match"]
        state = pressing_text(match, vg.MEDIA_FORMAT) if match else media_format.label(vg.MEDIA_FORMAT)
        if spin["waiting"]:
            state += " \u00b7 waiting for a track"
        elif spin["side"]:
            state += f" \u2022 {spin['side']}"
        return vg.build_discord_activity(
            self._server_line(spin["artist"], spin["track"]),
            state,
            spin["album"] or spin["track"],  # Shazam often has no album, and Discord rejects empty text.
            spin["ts"],
            spin["cover"],
            vg.discogs_release_url(scrobble_release_id(match, vg.MEDIA_FORMAT)) if match else None,
        )

    def _emit_now(self, spin: dict) -> None:
        match = spin["match"]
        if match:
            text = app_format_text(match, vg.MEDIA_FORMAT)
            payload = self._now_payload(match, spin["artist"], spin["track"], text, spin["cover"], spin["source"])
        else:
            shown = self._shown_off_release()  # Closest release on Discogs, not a copy the user owns.
            idx = self._off_track_index(spin["track"])
            payload = {
                "artist": spin["artist"],
                "track": spin["track"],
                "album": spin["album"],
                "year": None,
                "format": media_format.label(vg.MEDIA_FORMAT),
                "release_id": shown.get("id") if shown else None,
                "discogs_url": vg.discogs_release_url(shown["id"]) if shown else None,
                "closest_match": bool(shown),
                "art_url": spin["cover"] or (shown or {}).get("cover_image", ""),
                "source": spin["source"],
                "track_index": idx,
                "side": self.tracklist["tracks"][idx]["side"] if idx >= 0 else "",
            }
        payload.update(spin.get("entry") or {})
        self.emit("now", payload)

    def _queue_rpc_update(self, rpc_kwargs: dict) -> None:
        with self._rpc_queue_lock:
            self._rpc_queue.append(rpc_kwargs)

    async def _flush_queued_rpc(self, rpc) -> bool:
        queued: list[dict] = []
        with self._rpc_queue_lock:
            if self._rpc_queue:
                queued = list(self._rpc_queue)
                self._rpc_queue.clear()
        if not queued:
            return False
        await rpc.update(**queued[-1])
        return True

    def manual_match(self, index: int) -> dict:
        """User picked a track in the tracklist: confirm it, set the lock, update Discord, scrobble."""
        match, tl = self.active_match, self.tracklist
        if not match or not tl:
            return {"ok": False, "error": "No active record to match against."}
        try:
            entry = tl["tracks"][int(index)]
        except (TypeError, ValueError, IndexError):
            return {"ok": False, "error": "Unknown track."}
        if match.get("off_collection"):
            return self._manual_off_collection(match, entry["title"])
        now = time.time()
        self.wake_event.set()  # Wakes the loop if it is idle after learning a previous track.
        scrobble_args = self._confirm_entry(match, entry, "manual", now)
        if scrobble_args is None:
            return {"ok": False, "error": "Release has no artist/title."}
        if self.session.hard_lock:
            self._clicked = (match.get("id"), entry["i"], now)
            self._start_follow(match, entry["i"], now)
            if self._follow is not None and self.is_listening():
                # Scrobbled once enough of it was heard, so a slip of the mouse can still be corrected.
                self._follow_pending, self._follow.scrobbled = scrobble_args, False
                return {"ok": True}
        fp_copy = vg.fresh_manual_fingerprint(self.latest_fingerprint, self.latest_fingerprint_ts, now)
        threading.Thread(target=self._manual_side_effects, args=(fp_copy, *scrobble_args), daemon=True).start()
        return {"ok": True}

    def _confirm_entry(self, match: dict, entry: dict, source: str, started_at: float) -> tuple | None:
        """Make a tracklist row the current track: session, Now Spinning, and Discord.

        Returns the arguments for ``_manual_side_effects`` (after the fingerprint); the caller scrobbles.
        """
        artist = match.get("artist", "").strip()
        if vg._is_compilation(match):  # On a mix each track has its own artist, as Shazam would report it.
            artist = vg._extract_track_entries(match.get("tracks"))[entry["i"]].get("artist") or artist
        track_title = entry["title"]
        album_display = match.get("title", "").strip() or track_title
        cover_url = match.get("cover_image", "")
        if not artist or not track_title:
            return None

        track_key = vg.make_track_key(artist, track_title)
        self.session.confirm_manual(track_key, artist, match.get("id"))  # A click confirms and sets the lock.
        self.off_collection.on_collection_track(is_new=True)
        self._set_learn_target(match, entry, artist, track_title, album_display, cover_url, track_key)
        what = "[Manual] Selected" if source == "manual" else "[Follow] Now playing"
        self.log(f"{what} '{self._server_line(artist, track_title)}' from '{album_display}' \u2022 {entry['side']}.")
        release_id = match.get("id")
        spin = self._set_spin(
            artist, track_title, album_display, cover_url, started_at, match, source=source, side=entry["side"]
        )
        # The clicked row, not a title lookup: a tracklist can hold the same title twice.
        spin["entry"] = {"side": entry["side"], "track_index": entry["i"]}
        self._emit_now(spin)
        self._queue_rpc_update(self._presence)
        return (
            artist,
            track_title,
            album_display,
            cover_url,
            release_id,
            track_key,
            started_at,
            entry["i"],
            match.get("artist", ""),
            scrobble_release_id(match, vg.MEDIA_FORMAT),
        )

    # ---- following a locked album by the clock ---------------------------------------------------
    def _load_lengths(self, match: dict) -> None:
        """Fetch the track lengths of a newly locked album in the background, then start following."""
        if match.get("track_lengths") or not vg.DISCOGS_TOKEN:
            return

        def _run() -> None:
            if not vg.load_track_lengths(match):
                self.log("[Follow] Could not get the track lengths from Discogs. Double-click each track as it starts.")
                return
            clicked = self._clicked
            if self._follow is None and clicked and clicked[0] == match.get("id") == self.session.lock_release_id:
                self._start_follow(match, clicked[1], clicked[2])
            elif not any(self._lengths(match)):
                self.log("[Follow] Discogs has no track lengths for this album. Double-click each track as it starts.")

        threading.Thread(target=_run, daemon=True).start()

    @staticmethod
    def _lengths(match: dict) -> list[int]:
        return [parse_length(t.get("duration")) for t in vg._extract_track_entries(match.get("tracks"))]

    def _start_follow(self, match: dict, index: int, started_at: float) -> None:
        """Track ``index`` of the locked album started at ``started_at``. Without its length nothing changes."""
        lengths = self._lengths(match)
        tl = build_tracklist(match)
        self._follow = self._follow_pending = None
        self._follow_vote = -1
        self._seek = False
        if tl and len(tl["tracks"]) == len(lengths) and time.time() - started_at < lengths[index]:
            clock = AlbumClock(lengths, [t["side"] for t in tl["tracks"]], index, started_at)
            clock.scrobbled = True  # The click or detection that got us here already scrobbles this track.
            self._follow_match, self._follow = match, clock
            self.wake_event.set()
        self._publish_follow()

    def _stop_follow(self) -> None:
        self._follow = self._follow_pending = self._clicked = None
        self._seek = False
        self._publish_follow()

    def follow_state(self) -> dict:
        """What the tracklist chip shows. ``remaining`` counts down on the page."""
        clock = self._follow
        if clock is None:
            return {"state": "off"}
        return {
            "state": "paused" if clock.paused_at is not None else "following",
            "remaining": round(clock.remaining(time.time())),
            "last": clock.next_index() is None,
        }

    def _publish_follow(self) -> None:
        self.emit("follow", self.follow_state())

    def _follow_hear(self, clock: AlbumClock, loud: bool, sec: float, now: float) -> None:
        """Feed the clock and act on what happened. Runs in the listen loop, several times a second."""
        for event in clock.hear(loud, sec, now):
            if self._follow is not clock:
                return  # The user clicked, unlocked, or stopped meanwhile.
            if event == "track":
                self._follow_enter(clock)
            elif event == "ended":
                side = clock.sides[clock.index]
                self._follow = self._follow_pending = None
                self._seek = True  # Shazam may still recognize the next side by itself.
                last = clock.index == len(clock.lengths) - 1
                self.log(
                    "[Follow] End of the album." if last
                    else f"[Follow] End of {side}. To go on, double-click the next track as it starts."
                )
                self.emit("follow", {"state": "ended", "side": side, "last": last})
                return
            else:
                self.log("[Follow] Silence: the clock is paused." if event == "paused" else "[Follow] Sound is back.")
            self._publish_follow()
        if clock.scrobble_due() and self._follow_pending:
            args, self._follow_pending = self._follow_pending, None
            threading.Thread(target=self._manual_side_effects, args=(None, *args), daemon=True).start()

    def _follow_enter(self, clock: AlbumClock) -> None:
        self._follow_vote = -1
        entry = build_tracklist(self._follow_match)["tracks"][clock.index]
        self._follow_pending = self._confirm_entry(self._follow_match, entry, "follow", clock.started_at)

    def _follow_check(self, clock: AlbumClock, detected: dict | None, now: float) -> None:
        """Shazam named a track while following. Two checks in a row that name another track move the clock."""
        if self._follow is not clock:
            return
        match = detected and vg.match_collection(
            detected["artist"], detected["album"], detected["title"], self.collection,
            prefer_release_id=self.session.lock_release_id, prefer_format=vg.MEDIA_FORMAT,
        )
        if not match or match.get("id") != self._follow_match.get("id"):
            return  # Unknown, or a sample of another record: no evidence against the clock.
        tracks = build_tracklist(self._follow_match)["tracks"]
        idx = find_locked_track(tracks, match.get("matched_track", ""))
        same = idx == clock.index or idx >= 0 and vg.normalize(tracks[idx]["title"]) == vg.normalize(tracks[clock.index]["title"])
        overlap = (idx == clock.index + 1 and clock.remaining(now) < FOLLOW_TOLERANCE_SEC) or (
            idx == clock.index - 1 and clock.elapsed(now) < FOLLOW_TOLERANCE_SEC
        )
        if idx < 0 or same or overlap:
            self._follow_vote = -1
        elif self._follow_vote != idx:
            self._follow_vote = idx
            self.log(f"[Follow] Heard '{tracks[idx]['title']}' instead of '{tracks[clock.index]['title']}'. Checking once more.")
        elif self._lengths(self._follow_match)[idx]:
            clock.move_to(idx, now - FOLLOW_CHECK_SEC - vg.RECORD_SECONDS)  # It was already playing at the last check.
            self._follow_enter(clock)
            self._publish_follow()

    async def _follow_album(self, rpc, shazam, dev_idx: int | None) -> None:
        """Listen without gaps while an album is followed. Returns when following ends."""
        blocks: collections.deque = collections.deque()
        recent: collections.deque = collections.deque()  # The last RECORD_SECONDS of audio, for the Shazam checks.
        recent_len = 0
        last_block = last_check = time.time()
        check: asyncio.Task | None = None
        checked: AlbumClock | None = None
        self.log("[Follow] Following the album by its track lengths. Double-click a track to correct it.")
        try:
            with vg.open_capture(dev_idx, blocks.append, self.on_level):
                while not self.stop_event.is_set() and self._follow is not None:
                    await asyncio.sleep(0.25)
                    now = time.time()
                    clock = self._follow
                    got = [blocks.popleft() for _ in range(len(blocks))]
                    if got and clock is not None:
                        last_block = now
                        audio = np.concatenate(got)
                        self._follow_hear(clock, vg.is_loud(audio), audio.size / 44100, now)
                        recent.append(audio)
                        recent_len += audio.size
                        while recent_len - recent[0].size >= vg.RECORD_SECONDS * 44100:
                            recent_len -= recent.popleft().size
                    elif now - last_block > CAPTURE_STALL_SEC:
                        self.log("[Audio] The audio input stopped sending sound. Following is off.")
                        self._stop_follow()
                    if await self._flush_queued_rpc(rpc):
                        self._presence_active = True

                    if check is not None and check.done():
                        self._follow_check(checked, check.result(), now)
                        check = None
                    due = self._sample_forced or now - last_check >= FOLLOW_CHECK_SEC
                    if check is None and due and recent_len >= vg.RECORD_SECONDS * 44100:
                        self._sample_forced = False
                        last_check = now
                        snippet = np.concatenate(recent)
                        if vg.is_loud(snippet):
                            checked = clock
                            wav_path = vg.write_snippet(vg.normalize_for_recognition(snippet))
                            check = asyncio.create_task(vg.identify_track(shazam, wav_path, lambda *_: None))
        finally:
            if check is not None:
                check.cancel()

    def _follow_detected(self, match: dict, index: int, now: float) -> None:
        """A locked track was recognized without a click. Follow from here if its start time is known."""
        heard_from = now - vg.RECORD_SECONDS
        previous = self._last_hit_ts
        first = index == 0 or self.tracklist["tracks"][index - 1]["side"] != self.tracklist["tracks"][index]["side"]
        if first and self._sound_since is not None:
            self._start_follow(match, index, self._sound_since)
        elif previous and heard_from - previous <= FOLLOW_TOLERANCE_SEC:
            self._start_follow(match, index, (previous + heard_from) / 2)  # It changed between two samples.
        if self._follow is None and any(self._lengths(match)):
            self._seek = True

    # ---- records that are not in the Discogs collection ------------------------------------------
    def _collection_unavailable(self) -> bool:
        """Discogs is set up but nothing is loaded (first sync, or it failed): "not in Discogs" is unknown."""
        return not self.collection and (self.sync_in_progress or bool(vg.DISCOGS_USERNAME and vg.DISCOGS_TOKEN))

    def off_collection_prompt(self) -> dict | None:
        return self.off_collection.prompt()

    def _publish_off_collection(self) -> None:
        self.emit("off_collection", {"prompt": self.off_collection.prompt()})

    def _publish_missing(self) -> None:
        self.emit("missing", {"count": len(vg.load_missing_records())})

    def _observe_off_collection(self, detected: dict, now: float):
        """One Shazam detection with no collection match. Logs, asks, and returns the decision."""
        artist, track, album = detected["artist"], detected["title"], detected.get("album") or ""
        cover = detected.get("cover") or ""
        decision = self.off_collection.observe(
            artist,
            track,
            album,
            cover,
            leaving_release=self.session.lock_release_id is not None and not self._disc_changed,
            now=now,
            record_id=self._off_record_with(artist, track),
        )
        name = f"'{artist} - {track}'"
        if decision.kind in ("ask", "held") and self._disc_changed:
            self._forget_spin()  # The previous record is over: stop showing it.
        if decision.track is not None:
            self._look_up_tracklist(decision.record, decision.track)
        if decision.kind == "pending":
            self.log(
                f"[Not in Discogs] Heard {name}, which is not in your collection "
                f"({decision.hits}/{decision.required} matching samples)."
            )
        elif decision.kind == "ask":
            if self.collection:  # Without a collection there is nothing for it to be missing from.
                try:
                    decision.record.missing_key = vg.log_missing_record(artist, album, track, log_fn=self.log)
                    self._publish_missing()
                except OSError as e:
                    self.log(f"[Error] Could not update Missing from Collection: {e}")
            self.log(f"[Not in Discogs] {name} is waiting for your OK. Click 'Scrobble this album' or 'Ignore'.")
            self._publish_off_collection()
        elif decision.kind == "held":
            self.log(f"[Not in Discogs] {name} is also waiting for your OK ({len(decision.record.held)} tracks held).")
            self._publish_off_collection()
        elif decision.kind == "ignored":
            what = "album" if decision.record.found_album else "artist"
            self.log(f"[Not in Discogs] Ignoring {name}: you chose to ignore this {what}.")
        elif decision.kind == "unchanged" and decision.record is not None and decision.record.status == "asking":
            self.log(f"[Not in Discogs] Still hearing {name}. It waits for your OK; listening goes on.")
        if decision.kind in ("pending", "ask", "held") and self.session.last_track_key == "":
            # Nothing confirmed on screen: show what is being heard.
            waiting = decision.kind != "pending"
            if waiting or self.off_collection.prompt() is None:  # A stray hit must not replace a waiting album.
                self.emit(
                    "unmatched",
                    {"artist": artist, "track": track, "album": album, "art_url": cover, "waiting": waiting},
                )
            if waiting:
                self._show_off_release(decision.record.id)
        if decision.track is not None:
            self._find_mix(decision.record, decision.track)
        return decision

    def _off_record_with(self, artist: str, track: str) -> int | None:
        """The unowned album whose tracklist holds this track: a recognized mix, else the album playing now."""
        for rid, release in list(self._off_releases.items()):
            if (
                release.get("by_tracks")
                and vg.credited_index(release, artist, track) >= 0
                and self.off_collection.get(rid) is not None
            ):
                return rid
        current = self.off_collection.current_id()
        return current if current in self._off_releases and vg.has_track(self._off_releases[current], track) else None

    # ---- mixes and compilations that are not in the collection -----------------------------------
    def _find_mix(self, rec: OffRecord, heard: HeardTrack) -> None:
        """Shazam names the track, never the mix. Look for the one album that holds the last few tracks."""
        self._off_heard = (self._off_heard + [(rec.id, heard)])[-MIX_TRACKS:]
        release = self._off_releases.get(rec.id)
        if release and vg.credited_index(release, heard.artist, heard.track) >= 0:
            return
        medium = vg.MEDIA_FORMAT
        tracks = [(rid, t) for rid, t in self._off_heard if rid == rec.id or not self._is_own_album(rid)]
        several_artists = any(not same_artist(t.artist, heard.artist) for _, t in tracks)
        if len(tracks) < 2 or not (several_artists or not any(t.album for _, t in tracks)):
            return

        def _run() -> None:
            with self._mix_lock:
                known, results = [], []
                for rid, t in tracks:
                    if (t.key, medium) not in self._off_searches:
                        found = vg.search_track_releases(t.artist, t.track, medium, log_fn=self.log)
                        if found is not None:
                            self._off_searches[(t.key, medium)] = found
                    found = self._off_searches.get((t.key, medium))
                    if found is not None:
                        known.append((rid, t))
                        results.append(found)
                if len(known) < 2 or known[-1][1] is not heard:
                    return
                mix = vg.find_release_by_tracks([(t.artist, t.track) for _, t in known], results, log_fn=self.log)
                if mix:
                    ids = [rid for rid, t in known if vg.credited_index(mix, t.artist, t.track) >= 0]
                    self._use_mix(mix, ids, heard)

        threading.Thread(target=_run, daemon=True).start()

    def _is_own_album(self, record_id: int) -> bool:
        """Two or more heard tracks are on the album found for this record, so it is not part of a mix."""
        release = self._off_releases.get(record_id)
        return bool(release) and sum(
            rid == record_id and vg.has_track(release, t.track) for rid, t in self._off_heard
        ) >= 2

    def _use_mix(self, mix: dict, record_ids: list[int], heard: HeardTrack) -> None:
        """The heard tracks are all on ``mix``: one card, one list entry, and one approval from here on."""
        old = [r for r in map(self.off_collection.get, dict.fromkeys(record_ids)) if r is not None]
        merged = self.off_collection.merge([r.id for r in old], mix["title"])
        if merged is None:
            return  # Ignored, or a collection record started meanwhile.
        rec, release_now = merged
        gone = {r.id for r in old} - {rec.id}
        self.log(f"[Discogs] These tracks are on '{mix['artist']} - {mix['title']}'. Treating them as one album.")
        self._off_releases[rec.id] = mix
        self._off_heard = [(rec.id if rid in gone else rid, t) for rid, t in self._off_heard]
        for rid in gone:
            self._off_releases.pop(rid, None)
            self._off_scrobbled.setdefault(rec.id, []).extend(self._off_scrobbled.pop(rid, []))
        old_keys = {r.missing_key for r in old if r.missing_key}
        if old_keys:
            try:
                vg.remove_missing_records(old_keys)
                rec.missing_key = vg.log_missing_record(mix["artist"], mix["title"], heard.track, log_fn=self.log)
                self._publish_missing()
            except OSError as e:
                self.log(f"[Error] Could not update Missing from Collection: {e}")
        self._publish_off_collection()

        if self._spin is not None and self._spin["off_id"] in gone:
            self._spin["off_id"] = rec.id
        on_top = self.off_collection.current_id() == rec.id and not self.session.hard_lock
        if release_now and on_top:
            self._show_off_collection(release_now[-1], rec.id)
            if self.is_listening():
                self._queue_rpc_update(self._presence)
        elif self._off_visible(rec.id):
            if self._spin is not None:
                self._spin["album"] = mix["title"]
                self._presence = self._presence_for(self._spin)
                if self._presence_active:
                    self._queue_rpc_update(self._presence)
            else:
                self.emit(
                    "unmatched",
                    {"artist": heard.artist, "track": heard.track, "album": mix["title"],
                     "art_url": mix["cover_image"] or heard.cover, "waiting": True},
                )
            self._show_off_release(rec.id)
            if self._spin is not None:
                self._emit_now(self._spin)
        for t in release_now:
            self._scrobble_heard(t, rec.id)

    def _off_mix(self, record_id: int, heard: HeardTrack) -> dict | None:
        """The recognized mix this track is on, whose name replaces Shazam's album name."""
        release = self._off_releases.get(record_id)
        on_it = release and release.get("by_tracks") and vg.credited_index(release, heard.artist, heard.track) >= 0
        return release if on_it else None

    def _forget_spin(self) -> None:
        """Back to "nothing detected". The caller clears Discord."""
        self.session.reset()
        self._presence = self._spin = None
        self._set_tracklist(None)
        self.emit("cleared", {})

    def _shown_off_release(self) -> dict | None:
        match = self.active_match
        return match if match and match.get("off_collection") else None

    def _off_track_index(self, track: str) -> int:
        shown = self._shown_off_release()
        if not shown or not self.tracklist:
            return -1
        title = vg._find_matched_track(vg.normalize(track), vg._extract_track_entries(shown["tracks"], True))
        return find_track_index(self.tracklist["tracks"], title)

    def _off_visible(self, record_id: int) -> bool:
        """Is this record the one on screen (approved and playing, or waiting with nothing else confirmed)?"""
        if self._spin is not None:
            return self._spin["off_id"] == record_id
        return self.session.last_track_key == "" and self.off_collection.current_id() == record_id

    def _show_off_release(self, record_id: int) -> None:
        """Put the record's tracklist (or none yet) on screen and mark what was already scrobbled."""
        release = self._off_releases.get(record_id)
        if release is None or release is not self.active_match:
            self._set_tracklist(release)
        for track in self._off_scrobbled.get(record_id, []):
            self._emit_off_scrobbled(track)

    def _emit_off_scrobbled(self, track: str) -> None:
        idx = self._off_track_index(track)
        if idx >= 0:
            self.emit("scrobbled", {"release_id": self.active_match.get("id"), "track_index": idx})

    def _look_up_tracklist(self, rec: OffRecord, heard: HeardTrack, other_format: bool = False) -> None:
        """Find the album on Discogs in the background, once per album name and format."""
        have = self._off_releases.get(rec.id)
        attempt = (rec.id, vg.key_part(heard.album), vg.MEDIA_FORMAT)
        if not heard.album or attempt in self._off_tried or (
            have and not other_format and vg.has_track(have, heard.track)
        ):
            return
        self._off_tried.add(attempt)
        self._off_looking = rec.id
        medium = vg.MEDIA_FORMAT

        def _run() -> None:
            found = vg.find_release_for_tracklist(heard.artist, heard.album, heard.track, medium, log_fn=self.log)
            if self._off_looking == rec.id:
                self._off_looking = None
            if found and self._off_mix(rec.id, heard):
                return  # The mix was recognized meanwhile; this is only the single or EP.
            if found:
                self._off_releases[rec.id] = found
                self.log(f"[Discogs] Found a tracklist for '{heard.artist} - {heard.album}' ({len(found['tracks'])} tracks).")
            else:
                self.log(f"[Discogs] No tracklist found for '{heard.artist} - {heard.album}'.")
            if self._off_visible(rec.id):
                self._show_off_release(rec.id)
                if self._spin is not None:
                    self._emit_now(self._spin)

        threading.Thread(target=_run, daemon=True).start()

    def _manual_off_collection(self, match: dict, title: str) -> dict:
        """A click in the tracklist of an album that is not in the collection. Also approves the album."""
        record_id = next((rid for rid, rel in self._off_releases.items() if rel is match), None)
        rec = self.off_collection.get(record_id)
        if rec is None:
            return {"ok": False, "error": "That album is no longer active."}
        entry = next((e for e in vg._extract_track_entries(match["tracks"]) if e["title"] == title), {})
        artist = (entry.get("artist") if match.get("by_tracks") else "") or rec.artist  # A mix has many artists.
        key = off_track_key(artist, title)
        if rec.status == "asking":
            held_key = rec.held[-1].key
            res = self.scrobble_off_collection(record_id)
            if not res["ok"] or held_key == key:
                return res
        spin = self._spin or {}
        cover = spin.get("cover") or match.get("cover_image", "")
        heard = HeardTrack(key, artist, title, rec.album or match["title"], cover, time.time())
        self.off_collection.confirm_manual(record_id, key)
        self._show_off_collection(heard, record_id, source="manual")
        if self.is_listening():
            self._queue_rpc_update(self._presence)
        threading.Thread(target=self._scrobble_heard, args=(heard, record_id), daemon=True).start()
        return {"ok": True}

    def _show_off_collection(self, heard: HeardTrack, record_id: int, source: str = "shazam") -> None:
        """Make an approved track the current one: session, Now Spinning, and the Discord activity."""
        self.session.confirm_manual(heard.key, heard.artist, None)  # No release, so no album lock.
        self._disc_changed = False
        self.log(f"{self._server_line(heard.artist, heard.track)} | Not in Discogs collection | Approved by you")
        mix = self._off_mix(record_id, heard)
        spin = self._set_spin(
            heard.artist, heard.track, mix["title"] if mix else heard.album,
            (mix["cover_image"] if mix else "") or heard.cover, heard.heard_at, None, source=source, off_id=record_id,
        )
        self._show_off_release(record_id)
        self._emit_now(spin)

    def _scrobble_heard(self, heard: HeardTrack, record_id: int) -> None:
        mix = self._off_mix(record_id, heard)
        album, album_artist = (mix["title"], mix["artist"]) if mix else (heard.album, "")
        if self._scrobble(heard.artist, heard.track, album, heard.key, heard.heard_at, album_artist):
            self._off_scrobbled.setdefault(record_id, []).append(heard.track)
            if self._off_visible(record_id):
                self._emit_off_scrobbled(heard.track)

    def scrobble_off_collection(self, record_id) -> dict:
        """The user approved a record: scrobble what was held, at the times it was heard."""
        rec = self.off_collection.get(record_id)
        res = self.off_collection.approve(record_id)
        if res is None:
            return {"ok": False, "error": "That album is no longer waiting."}
        record_id = rec.id  # The page may send it as text.
        held, is_current = res
        self.log(f"[Not in Discogs] Approved '{held[-1].artist}': scrobbling {len(held)} held track(s).")
        self._publish_off_collection()
        if is_current and not self.session.hard_lock:
            self._show_off_collection(held[-1], record_id)
            if self.is_listening():  # When stopped, Discord is restored once the track is heard again.
                self._queue_rpc_update(self._presence)

        def _run() -> None:
            for heard in held:
                self._scrobble_heard(heard, record_id)

        threading.Thread(target=_run, daemon=True).start()
        return {"ok": True}

    def ignore_off_collection(self, record_id) -> dict:
        """The user rejected a record: drop its held tracks and the Missing from Collection entry this card made."""
        rec = self.off_collection.ignore(record_id)
        if rec is None:
            return {"ok": False, "error": "That album is no longer waiting."}
        if self._shown_off_release() is not None and self._shown_off_release() is self._off_releases.get(rec.id):
            self._set_tracklist(None)
        if rec.missing_key:
            vg.remove_missing_records({rec.missing_key})
            self._publish_missing()
        self.log(f"[Not in Discogs] Ignoring '{rec.artist}' until VinylSpin is closed.")
        self._publish_off_collection()
        return {"ok": True}

    # ---- scrobbling (every path ends here) -------------------------------------------------------
    def _scrobble(
        self,
        artist: str,
        track: str,
        album: str,
        track_key: str,
        heard_at: float,
        album_artist: str = "",
        release_id=None,
    ) -> bool:
        """Send one track to Last.fm and ListenBrainz unless it is in cooldown. Blocking: call off the event loop."""
        in_cooldown, remaining = vg.is_in_cooldown(track_key, vg.SCROBBLE_COOLDOWN_SEC, heard_at)
        if in_cooldown:
            self.log(f"[Cooldown] Skipping duplicate scrobble for '{artist} - {track}' ({remaining}s left).")
            return False
        lastfm_enabled = bool(vg.LASTFM_API_KEY and vg.LASTFM_API_SECRET and vg.LASTFM_SESSION_KEY)
        if lastfm_enabled:
            vg.scrobble_lastfm(artist, track, album, int(heard_at), log_fn=self.log, album_artist=album_artist)
        submitted_lb = vg.submit_listenbrainz(
            artist,
            track,
            album,
            log_fn=self.log,
            album_artist=album_artist,
            release_id=release_id,
            listened_at=int(heard_at),
        )
        if not (submitted_lb or lastfm_enabled):
            return False
        vg.record_scrobble_timestamp(track_key, heard_at)
        return True

    # ---- picker-lock learning (Phase 1b) --------------------------------------------------------
    def _set_learn_target(self, match, entry, artist, track_title, album_display, cover_url, track_key) -> None:
        """Start learning the confirmed track. Only meaningful while a picker lock is on."""
        if not self.session.hard_lock:
            self._learn = None
            return
        self._learn = {
            "release_id": match.get("id"),
            "track_key": track_key,
            "artist": artist,
            "track": track_title,
            "album": album_display,
            "cover": cover_url,
            "index": entry["i"],
            "learned": 0,
        }

    def _maybe_learn(self, fingerprint) -> None:
        """Save this snippet as a learned sample of the locked track (capped per track). Runs only under a lock."""
        target = self._learn
        if not should_learn(self.session.hard_lock, target is not None, target["learned"] if target else 0, fingerprint):
            return
        saved = vg.save_local_fingerprint(
            fingerprint,
            artist=target["artist"],
            track=target["track"],
            album=target["album"],
            cover=target["cover"],
            log_fn=self.log,
            source="manual",
            release_id=target["release_id"],
            confirmed=True,
        )
        if saved:
            target["learned"] += 1

    # ---- picker lock (Phase 1) ------------------------------------------------------------------
    def search_collection(self, query: str) -> list[dict]:
        return search_collection(self.collection, query)

    def preview_release(self, release_id) -> dict | None:
        """Read-only: the grouped tracklist of a collection release. Changes no lock or state."""
        match = next((r for r in self.collection if str(r.get("id")) == str(release_id)), None)
        return build_tracklist(match)

    def lock_release(self, release_id, track_index: int | None = None) -> dict:
        """Pick a release from the collection and lock to it. Works idle or listening.

        Sets the tracklist, a hard lock (other releases are refused), and, when a track is given, confirms
        it and sends the Discord update. Nothing is sent while idle: RPC only exists inside the listen loop.
        """
        match = next((r for r in self.collection if str(r.get("id")) == str(release_id)), None)
        if match is None:
            return {"ok": False, "error": "That release is not in your collection cache."}
        tl = build_tracklist(match)
        if not tl:
            return {"ok": False, "error": "That release has no tracklist to lock to."}
        self._stop_follow()  # Whatever was followed before.
        self._set_tracklist(match)
        self.session.set_hard_lock(match.get("id"))
        self._load_lengths(match)
        self.off_collection.on_collection_track(is_new=True)
        self._presence = self._spin = None  # The previous record's activity no longer applies.
        medium = media_format.for_release(match.get("format_str", ""), vg.MEDIA_FORMAT)
        if medium != vg.MEDIA_FORMAT:
            self._store_medium(medium)  # Picking a CD by hand says a CD is playing.
        label = f"{match.get('artist', '')} - {match.get('title', '')}"
        self.log(f"[Lock] Locked to '{label}'. Other releases are ignored.")
        if track_index is not None:
            res = self.manual_match(track_index)
            self._emit_locked(match, waiting=False)
            return res
        self._emit_locked(match, waiting=True)
        self._queue_waiting_presence(match)
        return {"ok": True}

    def _emit_locked(self, match: dict, waiting: bool) -> None:
        self.emit(
            "locked",
            {
                "release_id": match.get("id"),
                "title": match.get("title", ""),
                "artist": match.get("artist", ""),
                "art_url": match.get("cover_image", ""),
                "waiting": waiting,
            },
        )

    def _queue_waiting_presence(self, match: dict) -> None:
        """Discord shows the locked release with no track claimed yet. Sent on the next listen-loop tick."""
        album = match.get("title", "")
        self._set_spin(
            match.get("artist", ""), album, album, match.get("cover_image", ""), time.time(), match, waiting=True
        )
        self._queue_rpc_update(self._presence)

    def locked_release(self) -> dict | None:
        """The active picker lock as {release_id, artist, title, waiting}, or None when auto-detecting."""
        if not self.session.hard_lock:
            return None
        match = next((r for r in self.collection if str(r.get("id")) == str(self.session.lock_release_id)), None)
        if match is None:
            return None
        return {
            "release_id": match.get("id"),
            "artist": match.get("artist", ""),
            "title": match.get("title", ""),
            "art_url": match.get("cover_image", ""),
            "waiting": self.session.last_track_key == "",
        }

    def unlock(self) -> dict:
        if not self.session.hard_lock:
            return {"ok": False, "error": "Not locked to a release."}
        self.session.release_hard_lock()
        self._stop_follow()
        self._learn = None  # Unlocked: nothing is learned any more.
        self.wake_event.set()  # Wakes an idle loop so it resumes automatic detection right away.
        self.emit("unlocked", {})
        self.log("[Lock] Unlocked. Back to automatic detection.")
        return {"ok": True}

    def _manual_side_effects(
        self, fp_copy, artist, track_title, album_display, cover_url, release_id, track_key, now, index, album_artist="",
        scrobble_id=None,
    ) -> None:
        if fp_copy:
            vg.save_local_fingerprint(
                fp_copy,
                artist=artist,
                track=track_title,
                album=album_display,
                cover=cover_url,
                log_fn=self.log,
                source="manual",
                release_id=release_id,
                confirmed=True,
            )
        if self._scrobble(artist, track_title, album_display, track_key, now, album_artist, scrobble_id):
            self.emit("scrobbled", {"release_id": release_id, "track_index": index})

    # ---- start / stop / sample ------------------------------------------------------------------
    def start_listening(self) -> dict:
        if self.worker_thread and self.worker_thread.is_alive():
            return {"ok": False, "error": "Already listening (or still stopping)."}
        self.stop_event.clear()
        self.wake_event.clear()
        self._set_status("listening")
        self.worker_thread = threading.Thread(
            target=self._run_async_worker, args=(self.selected_device_index(),), daemon=True
        )
        self.worker_thread.start()
        return {"ok": True}

    def stop_listening(self) -> dict:
        if not self.is_listening():
            return {"ok": False, "error": "Not listening."}
        self._stop_follow()  # The disc may be moved while nobody listens.
        self.stop_event.set()
        self.wake_event.set()
        self._set_status("stopping")
        return {"ok": True}

    def sample_now(self) -> dict:
        if not self.is_listening():
            return {"ok": False, "error": "Start listening first."}
        self.log("[Audio] Manual sample requested...")
        self._sample_forced = True  # One recognition cycle even while a locked track is known.
        self.wake_event.set()
        return {"ok": True}

    def shutdown(self) -> None:
        self.stop_event.set()
        self.wake_event.set()

    def _run_async_worker(self, dev_idx: int | None) -> None:
        asyncio.run(self._listen_loop(dev_idx))

    # ---- the detection state machine (moved verbatim from VinylScrobblerGUI._listen_loop) -------
    async def _listen_loop(self, dev_idx: int | None) -> None:
        shazam = Shazam()
        rpc = None
        last_detected_ts = 0.0
        self._presence_active = False
        self.session.drop_pending()  # The confirmed track survives Stop/Start: no duplicate scrobble.
        self._sample_forced = False
        # Stopped in the middle of a followed album: nobody knows where the disc is now.
        self._seek = bool(
            self.session.hard_lock and self.session.last_track_key and self._follow is None
            and self.active_match and any(self._lengths(self.active_match))
        )

        try:
            try:
                rpc = await vg.connect_discord_rpc(vg.DISCORD_APP_ID, log_fn=self.log)
            except Exception:
                self._set_discord("error")
                raise
            self._set_discord("active")
            # Under a picker lock a known track may never be recognized again, so restore Discord right away.
            # Without a lock it is restored once the track is heard (the record may have been changed).
            if self.session.hard_lock and self._presence and not self._rpc_queue:
                self._queue_rpc_update(self._presence)

            while not self.stop_event.is_set():
                if await self._flush_queued_rpc(rpc):
                    self._presence_active = True
                    last_detected_ts = time.time()

                if self._follow is not None:
                    await self._follow_album(rpc, shazam, dev_idx)
                    last_detected_ts = time.time()
                    self._quiet_since = self._sound_since = None
                    continue

                # Learning is finished for the locked track: stop recording and wait for a wake-up
                # (double-click, Sample Now, Unlock, or Stop). Discord and scrobbling are not affected.
                learned_now = self._learn["learned"] if self._learn else 0
                track_known = self.session.last_track_key != ""
                if not self._seek and should_idle(
                    self.session.hard_lock, track_known, learned_now, LEARN_SAMPLES_PER_TRACK, self._sample_forced
                ):
                    self.log(
                        f"[Audio] Locked track learned ({learned_now}/{LEARN_SAMPLES_PER_TRACK}). Idle: no capture until "
                        "you double-click a track, press Sample Now, or Unlock."
                    )
                    self.wake_event.clear()
                    while not self.stop_event.is_set() and not self.wake_event.is_set():
                        if await self._flush_queued_rpc(rpc):
                            self._presence_active = True
                            last_detected_ts = time.time()
                        await asyncio.sleep(1)
                    continue

                forced = self._sample_forced
                self._sample_forced = False
                track_confirmed = self.session.last_track_key != ""
                recognize = should_recognize(self.session.hard_lock, track_confirmed, forced) or self._seek
                self.log(gate_message(self.session.hard_lock, track_confirmed, recognize, forced, self._seek))
                if not recognize:
                    learned = self._learn["learned"] if self._learn else 0
                    self.log(learn_progress_message(learned))
                else:
                    self.log(f"[Audio] Sampling {vg.RECORD_SECONDS}s snippet...")
                wav_path, fingerprint, _capture_db, _ = await asyncio.to_thread(
                    vg.record_audio_snippet,
                    dev_idx,
                    vg.RECORD_SECONDS,
                    44100,
                    self.log,
                    self.on_level,  # UI-only: feeds the live meter.
                    self.stop_event.is_set,
                )
                if self.stop_event.is_set():
                    if wav_path and os.path.exists(wav_path):
                        os.remove(wav_path)
                    break

                if wav_path:
                    if self._quiet_since is not None:
                        self._sound_since = time.time() - vg.RECORD_SECONDS
                    self._quiet_since = None
                elif self._quiet_since is None:
                    self._quiet_since = time.time()
                elif time.time() - self._quiet_since >= DISC_CHANGE_SILENCE_SEC:
                    self._disc_changed = True
                    self._off_heard = []  # Whatever comes next is not the same mix.

                if fingerprint:
                    self.latest_fingerprint = fingerprint
                    self.latest_fingerprint_ts = time.time()

                if not recognize:
                    # Locked track is known: no Shazam, no LocalFP. Learn the snippet and move on.
                    if wav_path and os.path.exists(wav_path):
                        os.remove(wav_path)
                    self._maybe_learn(fingerprint)
                    detected = None
                    recognized_now = False
                else:
                    recognized_now = True
                    detected = await vg.identify_track(shazam, wav_path, self.log) if wav_path else None
                    if not detected and fingerprint:
                        detected = await asyncio.to_thread(
                            vg.match_local_fingerprint,
                            fingerprint,
                            vg.LOCAL_FP_SIMILARITY_THRESHOLD,
                            self.log,
                        )

                now = time.time()

                if not recognized_now:
                    pass  # Nothing to decide this cycle; the miss handling below must not run either.
                elif detected and detected["title"]:
                    last_detected_ts = now
                    match = vg.match_collection(
                        detected["artist"],
                        detected["album"],
                        detected["title"],
                        self.collection,
                        prefer_release_id=self.session.lock_release_id,
                        prefer_format=vg.MEDIA_FORMAT,
                    )
                    resolved_track = (match.get("matched_track") if match else "") or detected["title"]
                    track_key = vg.make_track_key(detected["artist"], resolved_track)

                    decision = observe_detection(
                        self.session, track_key, detected["artist"], match, detected.get("source"), now
                    )
                    # No collection match at all, heard by Shazam: ask before scrobbling it.
                    off = None
                    if decision.reason == "unchanged":
                        self._last_hit_ts = now
                    if decision.confirmed:
                        self.off_collection.on_collection_track(decision.is_new)
                        if decision.is_new:
                            self._off_heard = []
                        self._disc_changed = False
                    elif (
                        match is None
                        and detected.get("source") == "shazam"
                        and detected["artist"].strip()
                        and not self.session.hard_lock
                        and not self._collection_unavailable()
                    ):
                        off = self._observe_off_collection(detected, now)
                    else:
                        self.off_collection.break_chain()

                    if off is not None:
                        if self._presence is None and self._presence_active:  # The previous record is over.
                            await rpc.clear()
                            self._presence_active = False
                        if off.kind == "scrobble":
                            self._show_off_collection(off.track, off.record.id)
                            await rpc.update(**self._presence)
                            self._presence_active = True
                            await asyncio.to_thread(self._scrobble_heard, off.track, off.record.id)
                    elif decision.reason == "locked_out":
                        # Picker lock: another release is refused. No scrobble, Discord, lock change, or LocalFP.
                        self.log(
                            f"[Locked] Heard '{detected['artist']} - {resolved_track}' from another release; "
                            "ignored while locked to your pick."
                        )
                    elif decision.reason == "not_in_discogs":
                        # Pending/unmatched: no scrobble, Discord update, Missing from Collection entry, or LocalFP save.
                        self.log(
                            pending_message(
                                detected["artist"],
                                resolved_track,
                                match,
                                self.session.lock_release_id,
                                detected.get("source"),
                            )
                        )
                        # While a Discogs release is locked, keep the confirmed record on screen.
                        if self.session.lock_release_id is None:
                            self.emit("unmatched", {"artist": detected["artist"], "track": resolved_track})
                    elif not decision.confirmed:
                        self.log(
                            f"[Recognize] Unconfirmed '{detected['artist']} - {resolved_track}' "
                            f"({detected.get('source', 'unknown')}) — {decision.hits}/{decision.required} "
                            f"matching samples"
                            + (
                                " (leaving the active album)."
                                if self.session.is_leaving_lock(match.get("id") if match else None)
                                else "."
                            )
                        )

                    # Same track as before Stop/Start: bring Discord back without scrobbling again.
                    still_playing = decision.reason == "unchanged" or (
                        off is not None and off.kind == "unchanged" and off.record is not None
                        and off.record.status == "approved"
                    )
                    if still_playing and not self._presence_active and self._presence:
                        await rpc.update(**self._presence)
                        self._presence_active = True
                        self.log(f"[Discord] Still spinning '{resolved_track}'; presence restored, not scrobbled again.")

                    # Side effects (missing-record log, tracklist/lock, LocalFP, Discord, scrobble) run only
                    # for a confirmed detection that differs from the last confirmed track.
                    if decision.is_new:  # Always a Discogs-matched track (see observe_detection).
                        pressing_info = app_format_text(match, vg.MEDIA_FORMAT)
                        art_url = match["cover_image"] or detected["cover"]
                        album_display = match["title"]
                        discogs_status = "In Discogs Collection"

                        self._set_tracklist(match)
                        if self.session.hard_lock and resolved_track:
                            entry_idx = find_locked_track(self.tracklist["tracks"], resolved_track)
                            if entry_idx >= 0:
                                self._set_learn_target(
                                    match,
                                    self.tracklist["tracks"][entry_idx],
                                    detected["artist"],
                                    resolved_track,
                                    album_display,
                                    art_url,
                                    track_key,
                                )
                                self._follow_detected(match, entry_idx, now)
                        self._last_hit_ts = now

                        # decision.is_new is the CONFIRMING sample: the only one LocalFP may learn from.
                        if fingerprint and detected.get("source") != "local_fp":
                            await asyncio.to_thread(
                                functools.partial(
                                    vg.save_local_fingerprint,
                                    fingerprint,
                                    detected["artist"],
                                    resolved_track,
                                    album_display,
                                    art_url,
                                    self.log,
                                    source=detected.get("source") or "shazam",
                                    release_id=match.get("id") if match else None,
                                    confirmed=decision.confirmed,
                                )
                            )

                        server_line = self._server_line(detected["artist"], resolved_track)
                        self.log(f"{server_line} | {pressing_info} | {discogs_status} | {recognized_by_text(detected.get('source'))}")
                        source = detected.get("source") or "shazam"
                        self._emit_now(
                            self._set_spin(
                                detected["artist"], resolved_track, album_display, art_url, now, match, source=source
                            )
                        )
                        await rpc.update(**self._presence)
                        self._presence_active = True

                        if await asyncio.to_thread(
                            self._scrobble,
                            detected["artist"],
                            resolved_track,
                            album_display,
                            track_key,
                            now,
                            match.get("artist", ""),
                            scrobble_release_id(match, vg.MEDIA_FORMAT),
                        ):
                            tl = self.tracklist["tracks"] if self.tracklist else []
                            self.emit(
                                "scrobbled",
                                {"release_id": match.get("id"), "track_index": find_track_index(tl, resolved_track)},
                            )
                elif recognized_now:
                    self.off_collection.break_chain()
                    self.session.observe_miss()  # Breaks the "2 consecutive samples" chain (kept while locked).
                    # A picker lock keeps Discord up: Shazam often misses bootlegs, so silence is not evidence.
                    if self._presence_active and not self.session.hard_lock and (now - last_detected_ts) > vg.INACTIVITY_TIMEOUT_SEC:
                        await rpc.clear()
                        self._presence_active = False
                        self.off_collection.end_approvals()
                        self._forget_spin()
                        self.log("[Discord] Cleared presence due to inactivity.")

                self.wake_event.clear()
                for _ in range(vg.LISTEN_INTERVAL_SEC):
                    if self.stop_event.is_set() or self.wake_event.is_set():
                        break
                    if await self._flush_queued_rpc(rpc):
                        self._presence_active = True
                    await asyncio.sleep(1)

        except Exception as e:
            self.log(f"[Error] {e}")
        finally:
            if rpc is not None:
                try:
                    if self._presence_active:
                        await rpc.clear()
                    await rpc.close()
                except Exception:
                    pass
            self._stop_follow()
            self._presence_active = False
            self._level_db = FLAT_DB  # Meter goes flat when idle.
            self.discord_state = "idle"
            self.publish_services()
            self._set_status("idle")
