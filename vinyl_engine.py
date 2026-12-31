"""Headless listening engine for the pywebview UI.

Owns the detection state machine that used to live in ``VinylScrobblerGUI._listen_loop`` (now the single
copy). It never touches a widget: every display update goes through ``emit(event, data)``, which the
bridge forwards to the page. Config globals are read as ``vg.X`` at call time because ``reload_config()``
rebinds them.
"""
from __future__ import annotations

import asyncio
import collections
import math
import os
import threading
import time
from datetime import datetime
from pathlib import Path

from dotenv import set_key
import numpy as np
from shazamio import Shazam

import media_format
import session_log
import vinyl_gui as vg
from engine_helpers import (
    app_format_text,
    build_tracklist,
    classify_log,
    find_locked_track,
    find_track_index,
    pending_message,
    pressing_text,
    recognized_by_text,
    scrobble_release_id,
    search_collection,
)
from album_follow import NEAR_CHANGE_SEC, AlbumClock, parse_length
from album_prints import AlbumPrints, Found, Take, resample
from audio_inputs import AudioInputs, TryAgain
from discord_link import DiscordLink
from file_player import FilePlayer
from off_collection import HeardTrack, OffCollectionState, OffRecord, off_track_key, same_artist
from set_list import SetList
from tempo import EVERY_SEC, TempoMeter
from vinyl_session import SessionState, observe_detection

LEVEL_STALE_SEC = 0.4  # A level older than this means no capture is running: the meter reads flat.
FLAT_DB = -120.0
SILENCE_DB = 20 * math.log10(vg.SILENCE_RMS_THRESHOLD)
SILENT_BLOCKS = 60  # The page says "Silent" after 3 s of sound data without sound. Pauses between samples do not count.
DISC_CHANGE_SILENCE_SEC = 20.0  # Two silent samples in a row: the record was probably changed or flipped.
FOLLOW_CHECK_SEC = 30.0  # While following, ask Shazam this often whether the disc is still where we think it is.
FOLLOW_TOLERANCE_SEC = 45.0  # Tracks of a mix overlap: the neighbour this close to a change proves nothing.
LEARNED_CHECK_SEC = 10.0  # The same with the learned fingerprints, which cost nothing.
SHAZAM_LIMIT_SEC = 20.0  # While following, give up on an answer after this long.
VOTE_SEC = 100.0  # Two Shazam answers further apart than this are not "twice in a row".
DISC_GONE_MISSES = 3  # Learned checks in a row, after a long silence, that say the locked album is gone.
LEARNED_TOLERANCE_SEC = 4.0  # A learned track that starts this close to where the clock has it confirms the clock.
LEARN_LATE_SEC = 8.0  # A track is learned only if at most this much of its start was missed...
LEARN_MISSING_SEC = 12.0  # ...and this much of its end.
LEARN_MAX_SEC = 25 * 60  # Longer tracks would take too much memory.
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
        self.session = SessionState(2 * (vg.LISTEN_INTERVAL_SEC + vg.RECORD_SECONDS))
        self.off_collection = OffCollectionState(self.session.confirm_window_sec)
        self.status = "idle"
        self.discord_state = "idle"
        self._rpc_queue: list[dict] = []
        self._rpc_queue_lock = threading.Lock()
        self._presence: dict | None = None  # Latest Discord activity, so it can be restored after Stop/Start.
        self._presence_active = False  # Discord shows an activity from this app, or will once it is connected.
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
        self._quiet_blocks = SILENT_BLOCKS  # Blocks of sound data since the last one with sound...
        self._signal_from = ""  # ...from this input.
        self.tempo = TempoMeter()
        self.set_list = SetList(self.tempo.between, lambda: vg.BPM_COUNT)
        self.inputs = AudioInputs(self.log, self._publish_inputs)
        self._input_fault = ""  # Why no sound data arrives, as last logged. Empty while it does.
        # Albums learned while they were followed.
        self.prints = AlbumPrints(vg.ALBUM_PRINTS_DIR or vg.DEFAULT_PRINTS_DIR, picked=bool(vg.ALBUM_PRINTS_DIR))
        self._prints_available = True  # What the user was last told about that folder.
        self._take: Take | None = None  # The track being learned right now.
        # Where the last learned match put the disc, as (release id, track index, start). Two that agree count.
        self._learned_vote: tuple | None = None
        # Following an album by the clock (see album_follow). None when not following.
        self._follow: AlbumClock | None = None
        self._follow_match: dict | None = None
        self._follow_pending: tuple | None = None  # Scrobble of the current track, held until enough was heard.
        # What the last checks heard instead, with the time: (track index, ts) and (release id, ts). Twice counts.
        self._follow_vote: tuple[int, float] = (-1, 0.0)
        self._other_vote: tuple = (None, 0.0)
        self._follow_misses = 0  # Checks in a row that did not hear the followed album.
        self._follow_played: dict[int, float] = {}  # Start of each track scrobbled in this play of the album.
        self._sound_since: float | None = None  # When sound came back after silence.
        self._last_hit_ts = 0.0  # Last sample that heard the confirmed track.
        self._sample_forced = False  # Sample Now: check at once while following.
        self.files = FilePlayer(self)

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

    @staticmethod
    def _note(message: str) -> None:
        """Only in the log file: details for tuning that would flood the window."""
        session_log.write(datetime.now().strftime("%H:%M:%S"), message)

    def _set_status(self, status: str) -> None:
        self.status = status
        self.emit("status", {"state": status})

    def is_listening(self) -> bool:
        return bool(self.worker_thread and self.worker_thread.is_alive() and not self.stop_event.is_set())

    # ---- meter (polled by the page; no event per audio block) -----------------------------------
    def on_level(self, db: float) -> None:
        self._level_db = float(db)
        self._level_ts = time.monotonic()
        self._quiet_blocks = 0 if db >= SILENCE_DB else self._quiet_blocks + 1
        self._input_fault = ""

    def get_level(self) -> dict:
        """The level in dBFS, and what arrives from the input: "active", "silent", "none" (it fails), or "idle".
        While listening also the tempo (None = not known), and whether it can be counted another way."""
        if not self.is_listening():
            return {"db": FLAT_DB, "signal": "idle"}
        fresh = time.monotonic() - self._level_ts <= LEVEL_STALE_SEC
        signal = "none" if self._input_fault else "active" if self._quiet_blocks < SILENT_BLOCKS else "silent"
        return {"db": self._level_db if fresh else FLAT_DB, "signal": signal, **self.tempo_state()}

    # ---- tempo ----------------------------------------------------------------------------------
    def tempo_state(self) -> dict:
        tempo = self.tempo.now()
        return {"bpm": tempo and round(tempo.bpm(vg.BPM_COUNT), 1), "bpm_flip": bool(tempo and tempo.can_flip())}

    def flip_bpm(self) -> dict:
        """The user counts the other way: 174 instead of 87, or the reverse. Remembered, also for the next records."""
        tempo = self.tempo.now()
        if tempo is None or not tempo.can_flip():
            return {"ok": False, "error": "This tempo can only be counted one way."}
        vg.BPM_COUNT = "slow" if tempo.bpm(vg.BPM_COUNT) > tempo.slow else "fast"
        os.environ["BPM_COUNT"] = vg.BPM_COUNT
        set_key(str(vg.ENV_PATH), "BPM_COUNT", vg.BPM_COUNT)
        self.set_list.update()
        return {"ok": True, **self.tempo_state()}

    def watch_tempo(self, done: threading.Event) -> None:
        """Runs in a thread of its own while there is something to listen to."""
        while not done.wait(EVERY_SEC):
            try:
                self.tempo.measure(time.time())
                self.set_list.update()
            except Exception as e:  # noqa: BLE001 - the tempo is an extra. It must never disturb the listening.
                self._note(f"[Error] Tempo: {e}")
        self.tempo.forget()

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

    def set_discord(self, state: str) -> None:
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
        self.prints.preload()
        self._check_prints_folder()

    # ---- audio inputs ---------------------------------------------------------------------------
    def list_inputs(self, rescan: bool = False) -> dict:
        """The inputs and the chosen one. ``rescan`` looks for new ones, also while listening."""
        if rescan:
            self.inputs.rescan()
            if self._input_fault:
                self.wake_event.set()  # Try again now, not after the pause.
        return self.inputs.state()

    def _publish_inputs(self) -> None:
        self.emit("inputs", self.inputs.state())

    def select_input(self, dev_id: str) -> dict:
        """The listen loop notices a change by itself and goes on with the new input."""
        was_missing = any(i.get("missing") for i in self.inputs.state()["items"])
        row = self.inputs.choose(str(dev_id or "").strip())
        if row is None or was_missing:
            self._publish_inputs()  # The page still lists an input that is not there.
        if row is None:
            return {"ok": False, "error": "Unknown input device."}
        self.log(f"[Audio] Selected input: {row['label']}")
        return {"ok": True}

    def _input_failed(self, error: vg.InputError) -> None:
        """Say why nothing can be heard, once. Listening goes on, and tries again after the usual pause."""
        self._quiet_blocks = SILENT_BLOCKS  # What was heard before says nothing about the input once it is back.
        if isinstance(error, TryAgain):
            self._input_fault = self._input_fault or str(error)  # Not the last word, so nothing to say yet.
        elif str(error) != self._input_fault:
            self._input_fault = str(error)
            self.log(f"[!] {error}")

    def _signal_starts(self, row: dict) -> None:
        """Another input counts as silent until it sends sound, whatever came from the one before."""
        if row["id"] != self._signal_from:
            self._signal_from, self._quiet_blocks = row["id"], SILENT_BLOCKS

    def _record_sample(self) -> tuple | None:
        """(WAV, samples) of one sample. (None, None) if it is silent or the input fails. None if the next one should
        follow at once: another input was chosen, somebody looks for new ones, or there is another way to open it.
        Runs in a thread of its own."""
        try:
            with self.inputs.use() as row:
                self._signal_starts(row)
                if not self._input_fault:
                    self.log(f"[Audio] Sampling {vg.RECORD_SECONDS}s snippet...")
                wav_path, samples, _rms_db, _peak_db = vg.record_audio_snippet(
                    row["index"],
                    vg.RECORD_SECONDS,
                    44100,
                    self.log,
                    self.on_level,  # UI-only: feeds the live meter.
                    lambda: self.stop_event.is_set() or self._follow is not None or self.inputs.interrupted(),
                    on_sound=self.tempo.add,
                )
        except vg.InputError as e:
            self._input_failed(e)
            return None if isinstance(e, TryAgain) else (None, None)
        if wav_path is None and self.inputs.interrupted():
            return None
        return wav_path, samples

    # ---- media format (what is playing: vinyl, CD, cassette) --------------------------------------
    def _store_medium(self, key: str) -> None:
        before, vg.MEDIA_FORMAT = vg.MEDIA_FORMAT, key
        os.environ["MEDIA_FORMAT"] = key
        set_key(str(vg.ENV_PATH), "MEDIA_FORMAT", key)
        self.log(f"[Format] Now playing from: {media_format.label(key)}.")
        self.emit("medium", {"medium": key})
        if key == media_format.FILES:
            self.stop_listening()  # Or it would hear, and scrobble, what the app itself plays.
            self._stop_follow()
            self._release_lock()
            self._forget_spin()
            self.files.show()
        elif before == media_format.FILES:
            self.files.leave()
            self._forget_spin()

    @staticmethod
    def _playing_files() -> bool:
        return vg.MEDIA_FORMAT == media_format.FILES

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
            if self._follow is not None and self._follow_match is not match:
                self._stop_follow()  # It followed the other copy.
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
        self.wake_event.set()
        scrobble_args = self._confirm_entry(match, entry, "manual", now)
        if scrobble_args is None:
            return {"ok": False, "error": "Release has no artist/title."}
        self._follow_played = {}  # A click outranks what the app thought it had heard.
        if self.session.hard_lock or self._follow is not None:
            self._click_ends_take(match, entry["i"], now)
            self._start_follow(match, entry["i"], now)
            if self._follow is not None and self.is_listening():
                # Scrobbled once enough of it was heard, so a slip of the mouse can still be corrected.
                self._follow_pending, self._follow.scrobbled = scrobble_args, False
                return {"ok": True}
        self._follow_played[entry["i"]] = now
        threading.Thread(target=self._manual_side_effects, args=scrobble_args, daemon=True).start()
        return {"ok": True}

    @staticmethod
    def _entry_artist(match: dict, entry: dict) -> str:
        artist = match.get("artist", "").strip()
        if vg._is_compilation(match):  # On a mix each track has its own artist, as Shazam would report it.
            artist = vg._extract_track_entries(match.get("tracks"))[entry["i"]].get("artist") or artist
        return artist

    def _confirm_entry(self, match: dict, entry: dict, source: str, started_at: float) -> tuple | None:
        """Make a tracklist row the current track: session, Now Spinning, and Discord.

        Returns the arguments for ``_manual_side_effects``; the caller scrobbles.
        """
        artist = self._entry_artist(match, entry)
        track_title = entry["title"]
        album_display = match.get("title", "").strip() or track_title
        cover_url = match.get("cover_image", "")
        if not artist or not track_title:
            return None

        track_key = vg.make_track_key(artist, track_title)
        self.session.confirm_manual(track_key, artist, match.get("id"))  # A click confirms and sets the lock.
        self.off_collection.on_collection_track(is_new=True)
        what = {"manual": "[Manual] Selected", "learned": "[Learned] Recognized"}.get(source, "[Follow] Now playing")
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
            clock, lengths = self._follow, self._lengths(match)
            if clock is not None and self._follow_match is match and len(clock.lengths) == len(lengths):
                clock.lengths = lengths  # The user clicked before they arrived.
                self._publish_follow()
            if not any(lengths):
                self.log("[Follow] Discogs has no track lengths for this album. Double-click each track as it starts.")

        threading.Thread(target=_run, daemon=True).start()

    @staticmethod
    def _titles(match: dict) -> list[str]:
        return [vg.normalize(t["title"]) or t["title"] for t in vg._extract_track_entries(match.get("tracks"))]

    def _lengths(self, match: dict) -> list[float]:
        """Seconds per track: from Discogs, else as heard when it was learned, else 0."""
        heard = self.prints.lengths(match["id"], self._titles(match))
        return [
            parse_length(t.get("duration")) or heard.get(i, 0)
            for i, t in enumerate(vg._extract_track_entries(match.get("tracks")))
        ]

    def _start_follow(self, match: dict, index: int, started_at: float, exact: bool = True) -> None:
        """Track ``index`` of the album started at ``started_at``. Without its length the clock stays on it."""
        lengths = self._lengths(match)
        tl = build_tracklist(match)
        self._follow = self._follow_pending = self._take = self._learned_vote = None
        self._reset_votes()
        if self._follow_match is None or match["id"] != self._follow_match["id"]:
            self._follow_played = {}
        if tl and len(tl["tracks"]) == len(lengths) and time.time() - started_at < (lengths[index] or float("inf")):
            clock = AlbumClock(lengths, [t["side"] for t in tl["tracks"]], index, started_at, exact)
            clock.scrobbled = True  # The click or detection that got us here already scrobbles this track.
            self._follow_match, self._follow = match, clock
            self.wake_event.set()
        self._publish_follow()

    def _reset_votes(self) -> None:
        """The music is where the clock says: whatever was heard instead no longer counts."""
        self._learned_vote, self._follow_vote, self._other_vote, self._follow_misses = None, (-1, 0.0), (None, 0.0), 0

    def _stop_follow(self) -> None:
        if self._follow_pending is not None:
            self.session.forget_track()  # Not scrobbled yet, so it must be when it is heard again.
        clock, take = self._follow, self._take
        if take and take.clock is clock and clock.paused_at is not None and clock.index == len(clock.lengths) - 1:
            self._finish_take(clock.paused_at - clock.started_at)  # The last track played out.
        self._follow = self._follow_pending = self._take = self._learned_vote = None
        self._publish_follow()

    def follow_state(self) -> dict:
        """What the tracklist chip shows. ``remaining`` counts down on the page."""
        clock = self._follow
        if clock is None:
            return {"state": "off"}
        return {
            "state": "paused" if clock.paused_at is not None else "following",
            "remaining": round(clock.remaining(time.time())) if clock.lengths[clock.index] else None,
            "last": clock.next_index() is None,
        }

    def _publish_follow(self) -> None:
        self.emit("follow", self.follow_state())

    def _follow_hear(self, clock: AlbumClock, loud: bool, sec: float, now: float) -> list[str]:
        """Feed the clock and act on what happened. Runs in the listen loop, several times a second."""
        events = clock.hear(loud, sec, now)
        for event in events:
            if self._follow is not clock:
                return events  # The user clicked, unlocked, or stopped meanwhile.
            self._event_ends_take(event, clock)
            if event == "track":
                self._follow_enter(clock)
            elif event == "paused" and not self.session.hard_lock:
                self.log("[Follow] Silence. Listening for what comes next.")
                self._stop_follow()  # Without a lock the next sound may be another record.
                return events
            elif event == "ended":
                side = clock.sides[clock.index]
                self._follow = self._follow_pending = None
                last = clock.index == len(clock.lengths) - 1
                if last:
                    self._follow_played = {}
                    self.log("[Follow] End of the album. Listening for the next one.")
                    self._release_lock()  # A changer goes on with another disc.
                else:
                    self.log(f"[Follow] End of {side}. To go on, double-click the next track as it starts.")
                self.emit("follow", {"state": "ended", "side": side, "last": last})
                return events
            elif event == "resumed":
                self._reset_votes()  # From before the silence.
                self.log("[Follow] Sound is back.")
            else:
                self.log("[Follow] Silence: the clock is paused.")
            self._publish_follow()
        # Something else was heard at the last check: wait for the next one.
        doubt = self._follow_misses
        if self.session.hard_lock:
            doubt = self._other_vote[1] > now - VOTE_SEC or (
                self._follow_misses and clock.doubtful and self._is_learned(self._follow_match, clock.index)
            )
        if self._follow_pending and not doubt and clock.scrobble_due():
            args, self._follow_pending = self._follow_pending, None
            self._follow_played[clock.index] = clock.started_at
            threading.Thread(target=self._manual_side_effects, args=args, daemon=True).start()
        return events

    def _follow_enter(self, clock: AlbumClock, moved: bool = False) -> None:
        """The clock reached a track, or a check ``moved`` it there."""
        self._follow_vote = (-1, 0.0)
        entry = build_tracklist(self._follow_match)["tracks"][clock.index]
        self._follow_pending = self._confirm_entry(self._follow_match, entry, "follow", clock.started_at)
        before = self._follow_played.get(clock.index)
        if before is not None and (moved or clock.started_at < before + clock.lengths[clock.index]):
            self._follow_pending, clock.scrobbled = None, True  # One play, one scrobble, wherever the clock goes.
            self._note(f"[Follow] '{entry['title']}' was already scrobbled in this play.")

    def _follow_check(self, clock: AlbumClock, detected: dict | None, now: float) -> None:
        """Shazam named a track while following. Two checks in a row that name another track move the clock."""
        if self._follow is not clock:
            return
        match = detected and vg.match_collection(
            detected["artist"], detected["album"], detected["title"], self.collection,
            prefer_release_id=self.session.lock_release_id, prefer_format=vg.MEDIA_FORMAT,
        )
        if not match or match.get("id") != self._follow_match.get("id"):
            if match and match.get("matched_track"):
                self._heard_other_album(clock, match, now)
            return  # Unknown, or a sample of another record: no evidence against the clock.
        self._follow_misses, self._other_vote = 0, (None, 0.0)
        tracks = build_tracklist(self._follow_match)["tracks"]
        idx = find_locked_track(tracks, match.get("matched_track", ""))
        same = idx == clock.index or idx >= 0 and vg.normalize(tracks[idx]["title"]) == vg.normalize(tracks[clock.index]["title"])
        overlap = (idx == clock.index + 1 and clock.remaining(now) < FOLLOW_TOLERANCE_SEC) or (
            # In a mix the track before can play on for minutes.
            idx == clock.index - 1 and (clock.exact or clock.elapsed(now) < FOLLOW_TOLERANCE_SEC)
        )
        if idx < 0 or same or overlap:
            self._follow_vote = (-1, 0.0)
        elif self._follow_vote[0] != idx or now - self._follow_vote[1] > VOTE_SEC:
            self._follow_vote = (idx, now)
            self.log(f"[Follow] Heard '{tracks[idx]['title']}' instead of '{tracks[clock.index]['title']}'. Checking once more.")
        else:
            self._take = None
            # It was already playing at the last check. When it started is a guess, so nothing is learned from here.
            clock.move_to(idx, now - FOLLOW_CHECK_SEC - vg.RECORD_SECONDS, exact=False)
            self._follow_enter(clock, moved=True)
            self._publish_follow()

    def _follow_miss(self, clock: AlbumClock) -> None:
        """A check did not hear the followed album. Two are enough to stop. The user's lock outranks that, unless
        the disc may have been changed during a long silence."""
        self._follow_misses += 1
        if not self.session.hard_lock:
            if self._follow_misses >= 2:
                self.log("[Follow] This no longer sounds like the album. Listening for what is playing.")
                self._stop_follow()
        elif clock.doubtful and self._follow_misses >= DISC_GONE_MISSES:
            self._disc_gone()

    def _heard_other_album(self, clock: AlbumClock, match: dict, now: float) -> None:
        """A check named another album of the collection."""
        (other, at), self._other_vote = self._other_vote, (match["id"], now if clock.doubtful else 0.0)
        if self.session.hard_lock:
            if clock.doubtful and other == match["id"] and now - at <= VOTE_SEC:
                self._disc_gone()
        else:
            self._follow_miss(clock)

    def _disc_gone(self) -> None:
        self.log("[Follow] This is another disc now. Unlocked, and listening for what is playing.")
        self._stop_follow()
        self._release_lock()

    def _follow_learned(self, clock: AlbumClock, match: dict, found: Found, began: float, now: float) -> None:
        """A learned track was heard while following, in a snippet that started at ``began``."""
        if self._follow is not clock:
            return
        if match["id"] != self._follow_match["id"]:  # Not "is": a Discogs sync replaces the objects.
            self._learned_vote = None
            self._heard_other_album(clock, match, now)
            return
        self._follow_misses, self._other_vote = 0, (None, 0.0)
        started = began - found.position
        expected = clock.start_of(found.index)
        if expected is not None and abs(started - expected) <= LEARNED_TOLERANCE_SEC:
            self._reset_votes()
            clock.doubtful = False
            if not clock.exact:
                clock.started_at, clock.exact = clock.started_at + started - expected, True
            return
        if clock.exact and found.index == clock.index - 1 and not self._is_learned(match, clock.index):
            # In a mix the track before can play on for minutes, and the current one cannot answer yet.
            self._learned_vote = None
            return
        self._take = None  # The disc may have been moved: do not learn this under the current title.
        if not self._learned_twice(match, found.index, started):
            return
        title = vg._extract_track_entries(match["tracks"])[found.index]["title"]
        self._learned_vote = None
        if found.index == clock.index:
            clock.move_to(found.index, started)
            clock.sound_sec, clock.scrobbled = float(vg.RECORD_SECONDS), self._follow_pending is None
            self.log(f"[Learned] The clock was off. '{title}' has played for {now - started:.0f} s.")
        else:
            clock.move_to(found.index, started)
            clock.sound_sec = float(vg.RECORD_SECONDS)
            self._follow_enter(clock, moved=True)
        self._publish_follow()

    async def _follow_ask(self, shazam, snippet) -> dict | None:
        """Shazam's answer. It goes to the log file only: it is one more opinion, not what the app decided."""
        wav_path = vg.write_snippet(vg.normalize_for_recognition(snippet))
        detected = await vg.identify_track(shazam, wav_path, self._note)
        if detected:
            self._note(f"[Recognize] Shazam heard '{detected['artist']} - {detected['title']}' ({detected['album']}).")
        return detected

    async def _follow_album(self, rpc, shazam) -> None:
        """Listen without gaps while an album is followed. Returns when following ends."""
        self.log("[Follow] Following the album. Double-click a track to correct it.")
        while not self.stop_event.is_set() and self._follow is not None:
            try:
                await self._follow_sound(rpc, shazam)
            except vg.InputError as e:
                self._input_failed(e)
                if not isinstance(e, TryAgain):
                    self.log("[Follow] Following is off.")
                    self._stop_follow()
            self._take = None  # Another input was opened, so there is a gap in the sound of this track.

    async def _follow_sound(self, rpc, shazam) -> None:
        """The work of _follow_album, until following ends or the input has to be opened again."""
        blocks: collections.deque = collections.deque()
        recent: collections.deque = collections.deque()  # The last RECORD_SECONDS of audio, for the checks.
        recent_len = 0
        last_block = last_check = last_shazam = time.time()
        # Two kinds of checks, so a slow answer from Shazam does not hold up the learned one.
        check: asyncio.Task | None = None
        asked: asyncio.Task | None = None
        checked: tuple = ()  # (clock, its snippet, when that started, is it within one learned track, ask Shazam too)
        question: tuple = ()  # (clock, when Shazam was asked, is it within one learned track)

        def keep(block: np.ndarray) -> None:
            blocks.append(block)
            self.tempo.add(block)

        try:
            with self.inputs.use() as row, vg.open_capture(row["index"], keep, self.on_level):
                self._signal_starts(row)
                while not self.stop_event.is_set() and self._follow is not None and not self.inputs.interrupted():
                    await asyncio.sleep(0.25)
                    now = time.time()
                    clock = self._follow
                    got = [blocks.popleft() for _ in range(len(blocks))]
                    if got and clock is not None:
                        last_block = now
                        audio = np.concatenate(got)
                        self._take_audio(clock, audio, now)  # First: this sound still belongs to the old track.
                        if "resumed" in self._follow_hear(clock, vg.is_loud(audio), audio.size / 44100, now):
                            recent.clear()
                            recent_len = 0
                            last_check = 0.0  # The disc may have been moved.
                        recent.append(audio)
                        recent_len += audio.size
                        while recent_len - recent[0].size >= vg.RECORD_SECONDS * 44100:
                            recent_len -= recent.popleft().size
                    elif now - last_block > vg.CAPTURE_STALL_SEC:
                        raise vg.InputError("it sends no sound data any more")
                    if await self._flush_queued_rpc(rpc):
                        self._presence_active = True

                    if check is not None and check.done():
                        learned, check = check.result(), None
                        of, snippet, began, within, ask_shazam = checked
                        if learned:
                            self._follow_learned(of, *learned, began, now)
                        else:
                            self._learned_vote = None  # Two in a row, or it does not count.
                            if ask_shazam and asked is None:
                                last_shazam, question = now, (of, now, within)
                                asked = asyncio.create_task(self._follow_ask(shazam, snippet))
                            elif within and of is self._follow:
                                self._follow_miss(of)
                    if asked is not None and (asked.done() or now - question[1] > SHAZAM_LIMIT_SEC):
                        detected = asked.result() if asked.done() else None
                        if not asked.done():
                            asked.cancel()
                            self._note("[Recognize] Shazam did not answer in time.")
                        asked, (of, at, within) = None, question
                        if detected:
                            self._follow_check(of, detected, at)
                        elif within and of is self._follow:
                            self._follow_miss(of)
                    clock = self._follow
                    if clock is None or check is not None or recent_len < vg.RECORD_SECONDS * 44100:
                        continue
                    known = self._is_learned(self._follow_match, clock.index)
                    soon = known or self._follow_misses or self._learned_vote or self._other_vote[1] > now - VOTE_SEC
                    wait = LEARNED_CHECK_SEC if soon else FOLLOW_CHECK_SEC
                    if self._sample_forced or now - last_check >= wait:
                        ask_shazam = self._sample_forced or now - last_shazam >= FOLLOW_CHECK_SEC
                        self._sample_forced = False
                        last_check = now
                        snippet = np.concatenate(recent)
                        if vg.is_loud(snippet):
                            began = now - snippet.size / 44100
                            within = began - clock.started_at > 2 and clock.remaining(now) > 2
                            checked = (clock, snippet, began, known and within, ask_shazam)
                            expect = (self._follow_match["id"], clock.index, began - clock.started_at)
                            check = asyncio.create_task(asyncio.to_thread(self._match_learned, snippet, expect))
        finally:
            for task in (check, asked):
                if task is not None:
                    task.cancel()

    # ---- learned albums --------------------------------------------------------------------------
    def _take_audio(self, clock: AlbumClock, audio: np.ndarray, now: float) -> None:
        """Collect the sound of a track of the locked album, if it is heard from its start."""
        take = self._take
        if take is not None and (take.clock is not clock or take.index != clock.index):
            take = self._take = None
        if take is None:
            offset = now - audio.size / 44100 - clock.started_at
            if (
                offset > LEARN_LATE_SEC or clock.interrupted or clock.paused_at is not None
                or not clock.exact or clock.doubtful  # The wrong music under a title is worse than none.
                or not self.session.hard_lock or clock.lengths[clock.index] > LEARN_MAX_SEC
                or self._is_learned(self._follow_match, clock.index)
            ):
                return
            take = self._take = Take(self._follow_match, clock, clock.index, offset)
        if clock.paused_at is None:
            take.add(audio)
            if take.end() > LEARN_MAX_SEC:
                self._take = None

    def _event_ends_take(self, event: str, clock: AlbumClock) -> None:
        take = self._take
        if take is None or take.clock is not clock:
            return
        length = clock.lengths[take.index]
        if event == "track":
            self._finish_take(length)
        elif event == "ended":  # The last track of a disc is as long as it was heard.
            heard = math.inf if clock.ended_at is None else clock.ended_at - clock.started_at
            self._finish_take(min(length or math.inf, heard))
        elif event == "resumed" or length and clock.remaining(clock.paused_at) > NEAR_CHANGE_SEC:
            self._take = None  # Interrupted. Of unknown length, it is kept: the silence may be the end of a side.
        elif length:
            self._finish_take(length)  # It faded out.

    def _click_ends_take(self, match: dict, index: int, now: float) -> None:
        """The user clicked the next track as it started, so the one before was heard to its end."""
        take, clock = self._take, self._follow
        if take is None or take.clock is not clock or take.match is not match or index != take.index + 1:
            return
        length = clock.lengths[take.index]
        if not length:
            self._finish_take(clock.elapsed(now))
        elif clock.remaining(now) <= NEAR_CHANGE_SEC:
            self._finish_take(length)

    def _finish_take(self, seconds: float) -> None:
        take, self._take = self._take, None
        if take is not None and take.size and take.end() >= seconds - LEARN_MISSING_SEC:
            threading.Thread(target=self._learn_track, args=(take, seconds), daemon=True).start()

    def _learn_track(self, take: Take, seconds: float) -> None:
        match = take.match
        title = vg._extract_track_entries(match["tracks"])[take.index]["title"]
        try:
            codes, times = take.prints(seconds)
            saved = self.prints.add(match["id"], self._titles(match), take.index, codes, times, seconds)
        except Exception as e:  # noqa: BLE001 - learning must never stop the listening.
            self.log(f"[Error] Could not learn '{title}': {e}")
            return
        if saved:
            state = self._learned_state(match)
            self.log(f"[Learned] '{title}' ({state['learned']} of {state['total']} tracks of this album).")
            self._note(f"[Learned] {len(codes)} pairs, {take.offset:.1f} to {take.end():.1f} of {seconds:.1f} s.")
            self.emit("learned", state)
        else:
            self.log(f"[Learned] '{title}' is too quiet or too short to learn.")

    def _is_learned(self, match: dict, index: int) -> bool:
        return index in self.prints.lengths(match["id"], self._titles(match))

    def _learned_state(self, match: dict) -> dict:
        titles = self._titles(match)
        return {
            "release_id": match["id"], "learned": len(self.prints.lengths(match["id"], titles)), "total": len(titles),
            "available": self.prints.available,
        }

    def _emit_locked_learned(self) -> None:
        match = self._release(self.session.lock_release_id) if self.session.hard_lock else None
        if match is not None:
            self.emit("learned", self._learned_state(match))

    def _check_prints_folder(self) -> None:
        """Say it once when the folder the user picked is missing, and once when it is back."""
        if self.prints.available == self._prints_available:
            return
        self._prints_available = self.prints.available
        if self._prints_available:
            self.log("[Learned] The fingerprint folder is back.")
        else:
            self.log(
                f"[!] The fingerprint folder {self.prints.folder} is not available. Until it is back, learned albums "
                "are not recognized and nothing new is learned."
            )
        self._emit_locked_learned()

    def prints_info(self) -> dict:
        return {
            "folder": str(self.prints.folder), "default_folder": str(vg.DEFAULT_PRINTS_DIR),
            "picked": bool(vg.ALBUM_PRINTS_DIR), "available": self.prints.available,
        }

    def set_prints_folder(self, folder) -> dict:
        """Keep the learned albums in this folder ("" = the default one). The ones learned so far move along."""
        path = Path(str(folder or "").strip() or vg.DEFAULT_PRINTS_DIR)
        # Forward slashes: older versions of dotenv drop backslashes at the start or end of a value.
        stored = "" if path == vg.DEFAULT_PRINTS_DIR else path.as_posix()
        if stored == vg.ALBUM_PRINTS_DIR:
            return {"ok": True}
        if self.status != "idle":
            return {"ok": False, "error": "Stop listening to change the fingerprint folder."}
        if not path.is_absolute():
            return {"ok": False, "error": "Choose a full folder path."}

        def save() -> None:
            set_key(str(vg.ENV_PATH), "ALBUM_PRINTS_DIR", stored)
            os.environ["ALBUM_PRINTS_DIR"] = vg.ALBUM_PRINTS_DIR = stored

        try:
            moved, both = self.prints.move(path, bool(stored), save)
        except OSError as e:
            return {"ok": False, "error": f"Could not use that folder, so nothing was changed. {e}"}
        self._prints_available = True
        self.log(f"[Learned] Fingerprint folder: {path} ({moved} learned album{'' if moved == 1 else 's'} moved).")
        for rid in both:
            title = (self._release(rid) or {}).get("title") or f"release {rid}"
            self.log(f"[Learned] '{title}' was in both folders. The more complete one is used, the other is kept as .bak.")
        self._emit_locked_learned()
        return {"ok": True}

    def forget_album(self, release_id) -> dict:
        """Delete what was learned about an album."""
        match = self._release(release_id)
        if match is None or not self.prints.forget(match["id"]):
            return {"ok": False, "error": "Nothing is learned for this album."}
        self._take = None  # Whatever made it wrong may also apply to the current track.
        self.log(f"[Learned] Forgot '{match.get('title', '')}'.")
        self.emit("learned", self._learned_state(match))
        return {"ok": True}

    def _match_learned(self, samples: np.ndarray, expect: tuple | None = None) -> tuple[dict, Found] | None:
        """The learned track in a 44.1 kHz snippet, with its release from the collection. Slow: not for the event loop."""
        prefer = [self.session.lock_release_id] if self.session.lock_release_id is not None else []
        prefer += [
            r.get("id") for r in self.collection
            if media_format.for_release(r.get("format_str", ""), vg.MEDIA_FORMAT) == vg.MEDIA_FORMAT
        ]
        found = self.prints.match(resample(samples), prefer, expect, any_speed=vg.MEDIA_FORMAT != "cd")
        self._check_prints_folder()
        if found is None:
            return None
        self._note(
            f"[Learned] {'Match' if found.sure else 'No match'}: '{found.title}' of {found.release_id} at "
            f"{found.position:.1f} s, score {found.score}, next best {found.second}, speed {found.speed:.3f}."
        )
        match = self._release(found.release_id)
        if not found.sure or match is None or self._titles(match)[found.index : found.index + 1] != [found.title]:
            return None
        return match, found

    def _learned_twice(self, match: dict, index: int, started: float) -> bool:
        """Do two samples in a row agree on the album and on when the track started? The second may already be in the
        next track."""
        last, self._learned_vote = self._learned_vote, (match["id"], index, started)
        title = vg._extract_track_entries(match["tracks"])[index]["title"]
        if last and last[0] == match["id"] and index - last[1] in (0, 1):
            length = self.prints.lengths(match["id"], self._titles(match)).get(last[1], 0) if index > last[1] else 0
            if abs(started - (last[2] + length)) <= LEARNED_TOLERANCE_SEC:
                return True
        self.log(f"[Learned] Sounds like '{title}' from '{match.get('title', '')}'. Checking once more.")
        return False

    def _learned_hit(self, match: dict, found: Found, began: float) -> bool:
        """A learned track was heard while not following. False: not usable, so Shazam should be asked."""
        entry = build_tracklist(match)["tracks"][found.index]
        if str(match["id"]) != str(self.session.lock_release_id):
            if self.session.hard_lock:
                self._learned_vote = None
                self.log(f"[Locked] Heard '{entry['title']}' from '{match.get('title', '')}'; ignored while locked to your pick.")
                return False
            if not self._learned_twice(match, found.index, began - found.position):
                return True
        started = began - found.position
        self._disc_changed = False
        self._off_heard = []
        if self.active_match is not match:
            self._set_tracklist(match)
        args = None
        if vg.make_track_key(self._entry_artist(match, entry), entry["title"]) != self.session.last_track_key:
            args = self._confirm_entry(match, entry, "learned", started)
        elif not self._presence_active and self._presence:
            self._queue_rpc_update(self._presence)  # Same track as before Stop/Start or a pause.
        self._start_follow(match, found.index, started)
        clock = self._follow
        before = self._follow_played.get(found.index)
        if before is not None and started < before + self._lengths(match)[found.index]:
            args = None  # The same play of the track, found again.
        if clock is not None:
            clock.interrupted = True  # Its start was not heard.
            clock.sound_sec = float(vg.RECORD_SECONDS)
            self._follow_pending, clock.scrobbled = args, args is None
        elif args:
            threading.Thread(target=self._manual_side_effects, args=args, daemon=True).start()
        return True

    def _follow_detected(self, match: dict, index: int, now: float) -> None:
        """A locked track was recognized without a click. Follow from here if its start time is known."""
        if not self._lengths(match)[index]:
            return
        heard_from = now - vg.RECORD_SECONDS
        previous = self._last_hit_ts
        first = index == 0 or self.tracklist["tracks"][index - 1]["side"] != self.tracklist["tracks"][index]["side"]
        if first and self._sound_since is not None:
            self._start_follow(match, index, self._sound_since, exact=False)
        elif previous and heard_from - previous <= FOLLOW_TOLERANCE_SEC:
            self._start_follow(match, index, (previous + heard_from) / 2, exact=False)  # It changed between two samples.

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
        on_top = self.off_collection.current_id() == rec.id and not self.session.hard_lock and not self._playing_files()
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
        if self._playing_files():
            return False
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
        if is_current and not self.session.hard_lock and not self._playing_files():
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
        file_info: dict | None = None,
    ) -> bool:
        """Send one track to Last.fm and ListenBrainz unless it is in cooldown. Blocking: call off the event loop."""
        # The cooldown is for a record that is recognized twice. A file that is played again was played again.
        cooldown = vg.SCROBBLE_COOLDOWN_SEC if file_info is None else 0
        in_cooldown, remaining = vg.is_in_cooldown(track_key, cooldown, heard_at)
        if in_cooldown:
            self.log(f"[Cooldown] Skipping duplicate scrobble for '{artist} - {track}' ({remaining}s left).")
            return False
        self.set_list.add(heard_at, artist, track, album)  # Also if sending it fails.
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
            **({} if file_info is None else {"file_info": file_info}),
        )
        if not (submitted_lb or lastfm_enabled):
            return False
        vg.record_scrobble_timestamp(track_key, heard_at)
        return True

    def scrobble_file(self, track, started_at: float) -> bool:
        """A music file (see local_files.Track) that was played long enough."""
        info = {"duration_ms": round(track.length * 1000), "tracknumber": str(track.number)}
        return self._scrobble(
            track.artist, track.title, track.album, vg.make_track_key(track.artist, track.title), started_at,
            track.album_artist, file_info={k: v for k, v in info.items() if v},
        )

    # ---- picker lock (Phase 1) ------------------------------------------------------------------
    def search_collection(self, query: str) -> list[dict]:
        return search_collection(self.collection, query)

    def _release(self, release_id) -> dict | None:
        return next((r for r in self.collection if str(r.get("id")) == str(release_id)), None)

    def preview_release(self, release_id) -> dict | None:
        """Read-only: the grouped tracklist of a collection release. Changes no lock or state."""
        return build_tracklist(self._release(release_id))

    def lock_release(self, release_id, track_index: int | None = None) -> dict:
        """Pick a release from the collection and lock to it. Works idle or listening.

        Sets the tracklist, a hard lock (other releases are refused), and, when a track is given, confirms
        it and sends the Discord update. Nothing is sent while idle: RPC only exists inside the listen loop.
        """
        match = self._release(release_id)
        if match is None:
            return {"ok": False, "error": "That release is not in your collection cache."}
        tl = build_tracklist(match)
        if not tl:
            return {"ok": False, "error": "That release has no tracklist to lock to."}
        medium = media_format.for_release(match.get("format_str", ""), vg.MEDIA_FORMAT)
        if medium != vg.MEDIA_FORMAT:
            self._store_medium(medium)  # Picking a CD by hand says a CD is playing.
        self._stop_follow()  # Whatever was followed before.
        self._follow_played = {}
        self._set_tracklist(match)
        self.session.set_hard_lock(match.get("id"))
        self._load_lengths(match)
        self.off_collection.on_collection_track(is_new=True)
        self._presence = self._spin = None  # The previous record's activity no longer applies.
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
                **self._learned_state(match),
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
        match = self._release(self.session.lock_release_id)
        if match is None:
            return None
        return {
            "release_id": match.get("id"),
            "artist": match.get("artist", ""),
            "title": match.get("title", ""),
            "art_url": match.get("cover_image", ""),
            "waiting": self.session.last_track_key == "",
            **self._learned_state(match),
        }

    def unlock(self) -> dict:
        if not self.session.hard_lock:
            return {"ok": False, "error": "Not locked to a release."}
        self._stop_follow()
        self._release_lock()
        self.log("[Lock] Unlocked. Back to automatic detection.")
        return {"ok": True}

    def _release_lock(self) -> None:
        if self.session.hard_lock:
            self.session.release_hard_lock()
            self.wake_event.set()
            self.emit("unlocked", {})

    def _manual_side_effects(
        self, artist, track_title, album_display, cover_url, release_id, track_key, now, index, album_artist="",
        scrobble_id=None,
    ) -> None:
        if self._scrobble(artist, track_title, album_display, track_key, now, album_artist, scrobble_id):
            self.emit("scrobbled", {"release_id": release_id, "track_index": index})

    # ---- start / stop / sample ------------------------------------------------------------------
    def start_listening(self) -> dict:
        if self._playing_files():
            return {"ok": False, "error": "Choose Vinyl, CD or Cassette to listen to a record."}
        if self.worker_thread and self.worker_thread.is_alive():
            return {"ok": False, "error": "Already listening (or still stopping)."}
        self.stop_event.clear()
        self.wake_event.clear()
        self.inputs.expire()
        self._input_fault, self._quiet_blocks = "", SILENT_BLOCKS
        self._set_status("listening")
        self.worker_thread = threading.Thread(target=self._run_async_worker, daemon=True)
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
        self._sample_forced = True
        self.wake_event.set()
        return {"ok": True}

    def shutdown(self) -> None:
        self.files.leave()
        self.stop_event.set()
        self.wake_event.set()

    def _run_async_worker(self) -> None:
        done = threading.Event()
        threading.Thread(target=self.watch_tempo, args=(done,), daemon=True).start()
        try:
            asyncio.run(self._listen_loop())
        finally:
            done.set()

    async def _pause(self, rpc) -> None:
        """Between two samples. The input stays open, so that the wave and the tempo go on."""
        if vg.LISTEN_INTERVAL_SEC and not self._input_fault:
            try:
                with self.inputs.use() as row, vg.open_capture(row["index"], self.tempo.add, self.on_level):
                    self._signal_starts(row)
                    await self._wait(rpc, vg.LISTEN_INTERVAL_SEC)
                return
            except vg.InputError as e:
                self._input_failed(e)
        await self._wait(rpc, vg.LISTEN_INTERVAL_SEC or (1 if self._input_fault else 0))  # A broken input fails at once.

    async def _wait(self, rpc, seconds: int) -> None:
        for _ in range(seconds * 4):
            if self.stop_event.is_set() or self.wake_event.is_set():
                break
            if self.inputs.interrupted() or self.inputs.changed():
                break  # Another input was chosen, or something was plugged in.
            if await self._flush_queued_rpc(rpc):
                self._presence_active = True
            await asyncio.sleep(0.25)

    # ---- the detection state machine (moved verbatim from VinylScrobblerGUI._listen_loop) -------
    async def _listen_loop(self) -> None:
        shazam = Shazam()
        rpc = DiscordLink(
            lambda: vg.connect_discord_rpc(vg.DISCORD_APP_ID, log_fn=self.log), self.log, self.set_discord
        )
        last_detected_ts = 0.0
        self._presence_active = False
        self.session.drop_pending()  # The confirmed track survives Stop/Start: no duplicate scrobble.
        self._sample_forced = False

        try:
            await rpc.start()  # Never fails: without Discord, listening goes on.
            # Under a picker lock a known track may never be recognized again, so restore Discord right away.
            # Without a lock it is restored once the track is heard (the record may have been changed).
            if self.session.hard_lock and self._presence and not self._rpc_queue:
                self._queue_rpc_update(self._presence)

            while not self.stop_event.is_set():
                if await self._flush_queued_rpc(rpc):
                    self._presence_active = True
                    last_detected_ts = time.time()

                if self._follow is not None:
                    await self._follow_album(rpc, shazam)
                    last_detected_ts = time.time()
                    self._quiet_since = self._sound_since = None
                    continue

                self._sample_forced = False
                sample = await asyncio.to_thread(self._record_sample)
                if sample is None:
                    continue
                wav_path, samples = sample
                sampled_at = time.time()
                if self.stop_event.is_set():
                    if wav_path and os.path.exists(wav_path):
                        os.remove(wav_path)
                    break
                if self._follow is not None:  # The user clicked a track: listen to it from its start.
                    if wav_path and os.path.exists(wav_path):
                        os.remove(wav_path)
                    continue

                if wav_path:
                    if self._quiet_since is not None:
                        self._sound_since = time.time() - vg.RECORD_SECONDS
                    self._quiet_since = None
                elif self._quiet_since is None:
                    self._quiet_since = time.time()
                elif time.time() - self._quiet_since >= DISC_CHANGE_SILENCE_SEC:
                    self._disc_changed = True
                    self._off_heard = []  # Whatever comes next is not the same mix.

                if samples is not None and len(samples):
                    began = sampled_at - len(samples) / 44100
                    vote = self._learned_vote
                    learned = await asyncio.to_thread(
                        self._match_learned, samples, vote and (vote[0], vote[1], began - vote[2])
                    )
                    if self._playing_files():
                        break  # Chosen meanwhile.
                    if self._follow is None and learned and self._learned_hit(*learned, began):
                        if wav_path and os.path.exists(wav_path):
                            os.remove(wav_path)
                        last_detected_ts = time.time()
                        continue  # Follow it, or take the second sample right away.
                    self._learned_vote = None

                detected = await vg.identify_track(shazam, wav_path, self.log) if wav_path else None
                if self._playing_files():
                    break  # Chosen meanwhile.
                if self._follow is not None:
                    continue  # The user clicked a track meanwhile, which outranks this answer.

                now = time.time()

                if detected and detected["title"]:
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
                        # Picker lock: another release is refused. No scrobble, Discord, or lock change.
                        self.log(
                            f"[Locked] Heard '{detected['artist']} - {resolved_track}' from another release; "
                            "ignored while locked to your pick."
                        )
                    elif decision.reason == "not_in_discogs":
                        # Pending/unmatched: no scrobble, Discord update, or Missing from Collection entry.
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
                        self.log(f"[Session] Still spinning '{resolved_track}'; not scrobbled again.")

                    # Side effects (missing-record log, tracklist/lock, Discord, scrobble) run only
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
                                self._follow_detected(match, entry_idx, now)
                        self._last_hit_ts = now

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
                else:
                    self.off_collection.break_chain()
                    self.session.observe_miss()  # Breaks the "2 consecutive samples" chain (kept while locked).
                    # A picker lock keeps Discord up: Shazam often misses bootlegs, so silence is not evidence.
                    if self._presence_active and not self.session.hard_lock and (now - last_detected_ts) > vg.INACTIVITY_TIMEOUT_SEC:
                        await rpc.clear()
                        self._presence_active = False
                        self.off_collection.end_approvals()
                        self._forget_spin()
                        self.log("[Session] Cleared the last track due to inactivity.")

                self.wake_event.clear()
                await self._pause(rpc)

        except Exception as e:
            self.log(f"[Error] {e}")
        finally:
            if self._presence_active:
                await rpc.clear()
            await rpc.close()
            self._stop_follow()
            self._presence_active = False
            self._level_db = FLAT_DB  # Meter goes flat when idle.
            if not self.files.on_discord():  # It may have taken over already.
                self.set_discord("idle")
            self._set_status("idle")
