"""Headless listening engine for the pywebview UI.

Owns the detection state machine that used to live in ``VinylScrobblerGUI._listen_loop`` (now the single
copy). It never touches a widget: every display update goes through ``emit(event, data)``, which the
bridge forwards to the page. Config globals are read as ``vg.X`` at call time because ``reload_config()``
rebinds them.
"""
from __future__ import annotations

import asyncio
import functools
import os
import threading
import time
from datetime import datetime

from dotenv import set_key
from shazamio import Shazam

import vinyl_gui as vg
from engine_helpers import build_tracklist, choose_input, classify_log, find_track_index, group_inputs
from vinyl_session import SessionState, observe_detection

LEVEL_STALE_SEC = 0.4  # A level older than this means no capture is running: the meter reads flat.
FLAT_DB = -120.0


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
        self.status = "idle"
        self.discord_state = "idle"
        self._rpc_queue: list[dict] = []
        self._rpc_queue_lock = threading.Lock()
        self._level_db = FLAT_DB
        self._level_ts = 0.0

    # ---- plumbing -------------------------------------------------------------------------------
    def emit(self, event: str, data: dict | None = None) -> None:
        try:
            self._emit(event, data or {})
        except Exception:  # noqa: BLE001 - a broken page must never kill the listen loop.
            pass

    def log(self, message: str) -> None:
        self.emit(
            "log",
            {"time": datetime.now().strftime("%H:%M:%S"), "message": message, "level": classify_log(message)},
        )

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
        self.emit("tracklist", {"tracklist": self.tracklist})

    def _now_payload(self, match: dict, artist: str, track: str, pressing: str, art_url: str, source: str) -> dict:
        tracks = self.tracklist["tracks"] if self.tracklist else []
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

        artist = match.get("artist", "").strip()
        track_title = entry["title"]
        album_display = match.get("title", "").strip() or track_title
        pressing = match.get("clean_format_str") or vg.format_pressing_display(match.get("format_str", "Vinyl"))
        cover_url = match.get("cover_image", "")
        if not artist or not track_title:
            return {"ok": False, "error": "Release has no artist/title."}

        now = time.time()
        ts_int = int(now)
        track_key = vg.make_track_key(artist, track_title)
        self.session.confirm_manual(track_key, artist, match.get("id"))  # A click confirms and sets the lock.
        server_line = f"{artist} - {track_title} - Vinyl"
        side_tag = f" • {entry['side']}"
        self.log(f"[Manual LP] Selected '{server_line}' from '{album_display}'{side_tag}.")

        payload = self._now_payload(match, artist, track_title, pressing, cover_url, "manual")
        payload["side"] = entry["side"]
        payload["track_index"] = entry["i"]
        self.emit("now", payload)

        release_id = match.get("id")
        self._queue_rpc_update(
            vg.build_discord_activity(
                server_line, f"{pressing}{side_tag}", album_display, ts_int, cover_url, vg.discogs_release_url(release_id)
            )
        )
        fp_copy = vg.fresh_manual_fingerprint(self.latest_fingerprint, self.latest_fingerprint_ts, now)
        threading.Thread(
            target=self._manual_side_effects,
            args=(fp_copy, artist, track_title, album_display, cover_url, release_id, track_key, now, entry["i"]),
            daemon=True,
        ).start()
        return {"ok": True}

    def _manual_side_effects(
        self, fp_copy, artist, track_title, album_display, cover_url, release_id, track_key, now, index
    ) -> None:
        ts_int = int(now)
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
        in_cooldown, remaining = vg.is_in_cooldown(track_key, vg.SCROBBLE_COOLDOWN_SEC, now)
        if in_cooldown:
            self.log(f"[Cooldown] Skipping duplicate scrobble for '{artist} - {track_title}' ({remaining}s left).")
            return
        lastfm_enabled = bool(vg.LASTFM_API_KEY and vg.LASTFM_API_SECRET and vg.LASTFM_SESSION_KEY)
        if lastfm_enabled:
            vg.scrobble_lastfm(artist, track_title, album_display, ts_int, log_fn=self.log)
        submitted_lb = vg.submit_listenbrainz(artist, track_title, album_display, log_fn=self.log)
        if submitted_lb or lastfm_enabled:
            vg.record_scrobble_timestamp(track_key, now)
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
        self.stop_event.set()
        self.wake_event.set()
        self._set_status("stopping")
        return {"ok": True}

    def sample_now(self) -> dict:
        if not self.is_listening():
            return {"ok": False, "error": "Start listening first."}
        self.log("[Audio] Manual sample requested...")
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
        presence_active = False
        self.session.reset()  # Every Start begins a fresh session.

        try:
            try:
                rpc = await vg.connect_discord_rpc(vg.DISCORD_APP_ID, log_fn=self.log)
            except Exception:
                self._set_discord("error")
                raise
            self._set_discord("active")

            while not self.stop_event.is_set():
                if await self._flush_queued_rpc(rpc):
                    presence_active = True
                    last_detected_ts = time.time()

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

                if fingerprint:
                    self.latest_fingerprint = fingerprint
                    self.latest_fingerprint_ts = time.time()

                detected = await vg.identify_track(shazam, wav_path, self.log) if wav_path else None
                if not detected and fingerprint:
                    detected = await asyncio.to_thread(
                        vg.match_local_fingerprint,
                        fingerprint,
                        vg.LOCAL_FP_SIMILARITY_THRESHOLD,
                        self.log,
                    )

                now = time.time()
                ts_int = int(now)

                if detected and detected["title"]:
                    last_detected_ts = now
                    match = vg.match_collection(
                        detected["artist"],
                        detected["album"],
                        detected["title"],
                        self.collection,
                        prefer_release_id=self.session.lock_release_id,
                    )
                    resolved_track = (match.get("matched_track") if match else "") or detected["title"]
                    track_key = vg.make_track_key(detected["artist"], resolved_track)

                    decision = observe_detection(
                        self.session, track_key, detected["artist"], match, detected.get("source"), now
                    )
                    if decision.reason == "not_in_discogs":
                        # Pending/unmatched: no scrobble, Discord update, Missing Records entry, or LocalFP save.
                        self.log(
                            f"[Pending] '{detected['artist']} - {resolved_track}' is not in your Discogs "
                            "collection — not scrobbled or logged. Pick the track in the tracklist if it is yours."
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

                    # Side effects (missing-record log, tracklist/lock, LocalFP, Discord, scrobble) run only
                    # for a confirmed detection that differs from the last confirmed track.
                    if decision.is_new:  # Always a Discogs-matched track (see observe_detection).
                        pressing_info = match["clean_format_str"]
                        art_url = match["cover_image"] or detected["cover"]
                        album_display = match["title"]
                        discogs_status = "In Discogs Collection"

                        self._set_tracklist(match)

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

                        server_line = f"{detected['artist']} - {resolved_track} - Vinyl"
                        self.log(f"{server_line} | {pressing_info} | {discogs_status}")
                        self.emit(
                            "now",
                            self._now_payload(
                                match,
                                detected["artist"],
                                resolved_track,
                                pressing_info,
                                art_url,
                                detected.get("source") or "shazam",
                            ),
                        )

                        rpc_kwargs = vg.build_discord_activity(
                            server_line,
                            pressing_info,
                            album_display,
                            ts_int,
                            art_url,
                            vg.discogs_release_url(match.get("id")),
                        )

                        await rpc.update(**rpc_kwargs)
                        presence_active = True

                        in_cooldown, remaining = vg.is_in_cooldown(track_key, vg.SCROBBLE_COOLDOWN_SEC, now)
                        if in_cooldown:
                            self.log(
                                f"[Cooldown] Skipping duplicate scrobble for '{detected['artist']} - {resolved_track}' ({remaining}s left)."
                            )
                        else:
                            lastfm_enabled = bool(
                                vg.LASTFM_API_KEY and vg.LASTFM_API_SECRET and vg.LASTFM_SESSION_KEY
                            )
                            if lastfm_enabled:
                                await asyncio.to_thread(
                                    vg.scrobble_lastfm,
                                    detected["artist"],
                                    resolved_track,
                                    album_display,
                                    ts_int,
                                    self.log,
                                )
                            submitted_lb = await asyncio.to_thread(
                                vg.submit_listenbrainz, detected["artist"], resolved_track, album_display, self.log
                            )
                            if submitted_lb or lastfm_enabled:
                                vg.record_scrobble_timestamp(track_key, now)
                                tl = self.tracklist["tracks"] if self.tracklist else []
                                self.emit(
                                    "scrobbled",
                                    {
                                        "release_id": match.get("id"),
                                        "track_index": find_track_index(tl, resolved_track),
                                    },
                                )
                else:
                    self.session.observe_miss()  # A miss breaks the "2 consecutive samples" chain.
                    if presence_active and (now - last_detected_ts) > vg.INACTIVITY_TIMEOUT_SEC:
                        await rpc.clear()
                        presence_active = False
                        self.session.reset()
                        self._set_tracklist(None)
                        self.emit("cleared", {})
                        self.log("[Discord] Cleared presence due to inactivity.")

                self.wake_event.clear()
                for _ in range(vg.LISTEN_INTERVAL_SEC):
                    if self.stop_event.is_set() or self.wake_event.is_set():
                        break
                    if await self._flush_queued_rpc(rpc):
                        presence_active = True
                    await asyncio.sleep(1)

        except Exception as e:
            self.log(f"[Error] {e}")
        finally:
            if rpc is not None:
                try:
                    if presence_active:
                        await rpc.clear()
                    await rpc.close()
                except Exception:
                    pass
            self._level_db = FLAT_DB  # Meter goes flat when idle.
            self.discord_state = "idle"
            self.publish_services()
            self._set_status("idle")
