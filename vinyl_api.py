"""pywebview ``js_api`` bridge between ``ui/`` and the headless ``VinylEngine``.

Every public method is callable from JS as ``pywebview.api.<name>(...)`` and returns plain JSON.
Anything that must NOT be exposed (engine, window, caches) lives in underscore-prefixed attributes,
because pywebview exposes all public attributes. Config is read as ``vg.X`` at call time
(``reload_config()`` rebinds those globals).
"""
from __future__ import annotations

import json
import os
import threading
import webbrowser
from pathlib import Path
from urllib.parse import quote_plus, urlparse

import requests
from dotenv import set_key

import media_format
import vinyl_gui as vg
from vinyl_engine import VinylEngine

ALLOWED_HOSTS = {"www.discogs.com", "discogs.com", "www.last.fm", "listenbrainz.org", "buymeacoffee.com"}
LOG_RING = 200
INT_KEYS = ("RECORD_SECONDS", "LISTEN_INTERVAL_SEC", "SCROBBLE_COOLDOWN_SEC")
PLAIN_KEYS = ("DISCOGS_USERNAME", "LASTFM_API_KEY", "LASTFM_USERNAME", "DISCORD_APP_ID", "UI_SKIN") + INT_KEYS
SECRET_KEYS = ("DISCOGS_TOKEN", "LISTENBRAINZ_TOKEN", "LASTFM_API_SECRET", "LASTFM_SESSION_KEY")


def is_allowed_url(url: str) -> bool:
    try:
        p = urlparse(url)
    except ValueError:
        return False
    return p.scheme == "https" and (p.hostname or "").lower() in ALLOWED_HOSTS


def validate_settings(values: dict) -> str | None:
    """Return an error message, or None when the submitted settings are acceptable."""
    for key in INT_KEYS:
        if key in values:
            val = str(values[key]).strip()
            if not val.isdigit() or int(val) <= 0:
                return f"{key} must be a positive whole number."
    return None


class VinylApi:
    def __init__(self, engine_factory=VinylEngine):
        self._window = None
        self._ready = False
        self._lock = threading.Lock()
        self._log_ring: list[dict] = []
        self._now: dict | None = None
        self._sync: dict = {"running": False}
        self._lfm_pending: tuple[str, str, str] | None = None
        self._engine = engine_factory(self._on_event)

    # ---- Python -> JS ---------------------------------------------------------------------------
    def _attach(self, window) -> None:
        self._window = window
        window.events.closing += self._on_closing
        window.events.loaded += self._accept_files

    def _on_closing(self) -> None:
        self._engine.shutdown()

    def _on_event(self, event: str, data: dict) -> None:
        with self._lock:
            if event == "log":
                self._log_ring.append(data)
                del self._log_ring[:-LOG_RING]
            elif event == "now":
                self._now = data
            elif event == "cleared":
                self._now = None
            elif event == "sync":
                self._sync = data
        window = self._window
        if window is None or not self._ready:
            return
        try:
            payload = json.dumps({"event": event, "data": data}, ensure_ascii=True, default=str)
            window.evaluate_js(f"window.VinylBridge && window.VinylBridge.onEvent({payload})")
        except Exception:  # noqa: BLE001 - the window may be closing.
            pass

    # ---- startup --------------------------------------------------------------------------------
    def ready(self) -> dict:
        """Called once by the page after load; returns the full snapshot and starts the Discogs sync."""
        first = not self._ready
        self._ready = True
        if first:
            threading.Thread(target=self._engine.startup, daemon=True).start()
        return self.get_state()

    def get_state(self) -> dict:
        eng = self._engine
        with self._lock:
            log_ring = list(self._log_ring)
            now = self._now
            sync = dict(self._sync)
        return {
            "inputs": eng.list_inputs(),
            "status": eng.status,
            "media": media_format.options(),
            "medium": vg.MEDIA_FORMAT,
            "services": eng.services(),
            "tracklist": eng.tracklist,
            "locked": eng.locked_release(),
            "follow": eng.follow_state(),
            "now": now,
            "off_collection": eng.off_collection_prompt(),
            "sync": sync,
            "collection_count": len(eng.collection),
            "discogs_username": vg.DISCOGS_USERNAME,
            "missing_count": len(vg.load_missing_records()),
            "log": log_ring,
            "coffee_url": vg.COFFEE_URL,
            "skin": vg.UI_SKIN,
            "show_guide": vg.SHOW_GUIDE,
            "files": eng.files.state(),
            "volume": os.getenv("PLAYER_VOLUME") or "100",
        }

    # ---- audio / listening ----------------------------------------------------------------------
    def refresh_inputs(self) -> dict:
        result = self._engine.list_inputs(rescan=True)
        found = sum(not i.get("missing") for i in result["items"])
        self._engine.log(f"[Audio] Devices refreshed: {found} inputs found.")
        return result

    def select_input(self, dev_id) -> dict:
        return self._engine.select_input(dev_id)

    def set_medium(self, key) -> dict:
        return self._engine.set_medium(key)

    def start_listening(self) -> dict:
        return self._engine.start_listening()

    def stop_listening(self) -> dict:
        return self._engine.stop_listening()

    def sample_now(self) -> dict:
        return self._engine.sample_now()

    def get_level(self) -> dict:
        """{db: input level in dBFS (-120 = flat/idle), signal: active|silent|none|idle, bpm, bpm_flip}; polled ~20x/s while listening."""
        return self._engine.get_level()

    def flip_bpm(self) -> dict:
        return self._engine.flip_bpm()

    def sync_discogs(self) -> dict:
        if not self._engine.sync_discogs(force=True):
            return {"ok": False, "error": "A sync is already running."}
        return {"ok": True}

    def manual_match(self, index) -> dict:
        return self._engine.manual_match(index)

    # ---- records not in the Discogs collection ---------------------------------------------------
    def scrobble_off_collection(self, record_id) -> dict:
        return self._engine.scrobble_off_collection(record_id)

    def ignore_off_collection(self, record_id) -> dict:
        return self._engine.ignore_off_collection(record_id)

    # ---- collection picker (Phase 1) -----------------------------------------------------------
    def search_collection(self, query) -> list[dict]:
        return self._engine.search_collection(str(query or ""))

    def preview_release(self, release_id) -> dict | None:
        return self._engine.preview_release(release_id)

    def lock_release(self, release_id, track_index=None) -> dict:
        idx = None if track_index is None else track_index
        return self._engine.lock_release(release_id, idx)

    def unlock_release(self) -> dict:
        return self._engine.unlock()

    def forget_album(self, release_id) -> dict:
        return self._engine.forget_album(release_id)

    def choose_prints_folder(self) -> dict:
        """Ask for a folder with the Windows dialog. Nothing changes until the settings are saved."""
        import webview  # Only needed here, and the tests run without it.

        try:
            info = self._engine.prints_info()
            picked = self._window.create_file_dialog(
                webview.FileDialog.FOLDER, directory=info["folder"] if info["available"] else ""
            )
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": f"Could not open the folder window: {e}"}
        return {"ok": True, "folder": str(picked[0]) if picked else ""}

    # ---- music files -----------------------------------------------------------------------------
    def _accept_files(self) -> None:
        """Only Python learns the full path of a file that is dropped on the window."""
        from webview.dom import DOMEventHandler  # Only needed here, and the tests run without it.

        self._window.dom.document.events.drop += DOMEventHandler(self._on_drop, prevent_default=True)

    def _on_drop(self, event) -> None:
        dropped = (event.get("dataTransfer") or {}).get("files") or []
        paths = [f["pywebviewFullPath"] for f in dropped if f.get("pywebviewFullPath")]
        if paths:
            result = self._engine.files.open(paths)
            if not result["ok"]:
                self._engine.log(f"[!] {result['error']}")

    def open_music_folder(self) -> dict:
        """Ask for a folder with the Windows dialog, and play what is in it."""
        import webview  # As above.

        last = os.getenv("MUSIC_FOLDER", "")
        start = last if last and os.path.isdir(last) else str(Path.home() / "Music")
        try:
            picked = self._window.create_file_dialog(webview.FileDialog.FOLDER, directory=start)
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": f"Could not open the folder window: {e}"}
        if not picked:
            return {"ok": True, "opened": False}
        folder = Path(str(picked[0]))
        result = self._engine.files.open([folder])
        if result["ok"]:
            os.environ["MUSIC_FOLDER"] = folder.parent.as_posix()  # The next album is probably beside this one.
            set_key(str(vg.ENV_PATH), "MUSIC_FOLDER", os.environ["MUSIC_FOLDER"])
        return {**result, "opened": result["ok"]}

    def set_volume(self, percent) -> dict:
        """The page sets the loudness itself. Here it is only kept for the next time."""
        os.environ["PLAYER_VOLUME"] = str(min(100, max(0, int(percent))))
        set_key(str(vg.ENV_PATH), "PLAYER_VOLUME", os.environ["PLAYER_VOLUME"])
        return {"ok": True}

    def report_playing(self, kind, index, position=0, length=0) -> dict:
        """The page plays a file: started, tick, moved, paused, resumed, or failed."""
        try:
            return self._engine.files.report(str(kind), int(index), float(position or 0), float(length or 0))
        except (TypeError, ValueError):
            return {"ok": False}

    def send_sound(self, data, rate) -> None:
        """What is playing, as 16-bit mono samples in Base64, for the tempo."""
        self._engine.files.sound(str(data), float(rate))

    # ---- links ----------------------------------------------------------------------------------
    def open_url(self, url) -> dict:
        url = str(url or "")
        if not is_allowed_url(url):
            return {"ok": False, "error": "That link is not allowed."}
        webbrowser.open(url)
        return {"ok": True}

    def open_data_folder(self) -> dict:
        try:
            os.startfile(str(vg.APP_DATA_DIR))
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": str(e)}
        return {"ok": True}

    def open_set_list(self) -> dict:
        path = self._engine.set_list.path()
        if path is None:
            return {"ok": False, "error": "The set list is still empty. It starts with the first track that is scrobbled."}
        try:
            os.startfile(str(path))
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": str(e)}
        return {"ok": True}

    def open_lastfm_profile(self) -> dict:
        name = os.getenv("LASTFM_USERNAME", "").strip()
        if not name:
            return {"ok": False, "error": "Add your Last.fm username in Settings first."}
        return self.open_url(f"https://www.last.fm/user/{quote_plus(name)}")

    # ---- Missing from Collection ------------------------------------------------------------------------
    def _missing_rows(self) -> list[dict]:
        return [
            {
                "key": e.get("key", ""),
                "artist": e.get("artist", ""),
                "album": e.get("album", ""),
                "track": e.get("detected_track", ""),
                "first_spun": e.get("first_spun", ""),
            }
            for e in vg.load_missing_records()
        ]

    def get_missing_records(self) -> list[dict]:
        return self._missing_rows()

    def remove_missing_records(self, keys) -> dict:
        removed = vg.remove_missing_records({str(k) for k in (keys or []) if k})
        if removed:
            self._engine.log(f"[Missing] Removed {removed} record(s).")
        return {"ok": True, "removed": removed, "rows": self._missing_rows()}

    def search_discogs(self, artist, title) -> dict:
        q = quote_plus(f"{artist or ''} {title or ''}".strip())
        return self.open_url(f"https://www.discogs.com/search/?q={q}&type=release")

    # ---- Settings -------------------------------------------------------------------------------
    def set_show_guide(self, on) -> dict:
        """Show or hide the tutorial on the main screen. Kept here because the page's own storage ends with the app."""
        set_key(str(vg.ENV_PATH), "SHOW_GUIDE", "1" if on else "0")
        vg.SHOW_GUIDE = bool(on)
        return {"ok": True}

    def get_settings(self) -> dict:
        """Plain values for non-secret fields; secrets are never sent, only whether they are set."""
        values = {
            "DISCOGS_USERNAME": vg.DISCOGS_USERNAME,
            "LASTFM_API_KEY": vg.LASTFM_API_KEY,
            "LASTFM_USERNAME": os.getenv("LASTFM_USERNAME", ""),
            "DISCORD_APP_ID": vg.DISCORD_APP_ID,
            "RECORD_SECONDS": str(vg.RECORD_SECONDS),
            "LISTEN_INTERVAL_SEC": str(vg.LISTEN_INTERVAL_SEC),
            "SCROBBLE_COOLDOWN_SEC": str(vg.SCROBBLE_COOLDOWN_SEC),
        }
        secrets = {
            "DISCOGS_TOKEN": bool(vg.DISCOGS_TOKEN),
            "LISTENBRAINZ_TOKEN": bool(vg.LISTENBRAINZ_TOKEN),
            "LASTFM_API_SECRET": bool(vg.LASTFM_API_SECRET),
            "LASTFM_SESSION_KEY": bool(vg.LASTFM_SESSION_KEY),
        }
        return {"values": values, "secrets": secrets, "prints": self._engine.prints_info()}

    def save_settings(self, payload) -> dict:
        payload = payload if isinstance(payload, dict) else {}
        raw_values = payload.get("values") or {}
        raw_secrets = payload.get("secrets") or {}
        values = {k: str(raw_values[k]).strip() for k in PLAIN_KEYS if k in raw_values}
        secrets = {k: str(raw_secrets.get(k, "")).strip() for k in SECRET_KEYS}
        error = validate_settings(values)
        if error:
            return {"ok": False, "error": error}
        if "prints_folder" in payload:  # First, because it is the only part that can still fail.
            moved = self._engine.set_prints_folder(payload["prints_folder"])
            if not moved["ok"]:
                return moved
        for key, val in values.items():
            set_key(str(vg.ENV_PATH), key, val)
        for key, val in secrets.items():
            if val:  # Empty secret = keep the stored value.
                set_key(str(vg.ENV_PATH), key, val)
        vg.reload_config()
        self._engine.log(f"[Settings] Saved configuration (sample length: {vg.RECORD_SECONDS}s).")
        self._engine.publish_services()
        self._engine.log_config_status()
        return {"ok": True}

    def lastfm_begin_auth(self, api_key, api_secret) -> dict:
        key = str(api_key or "").strip() or vg.LASTFM_API_KEY
        secret = str(api_secret or "").strip() or vg.LASTFM_API_SECRET
        if not key or not secret:
            return {"ok": False, "error": "Enter your Last.fm API Key and API Secret first."}
        try:
            resp = requests.get(
                vg.LASTFM_API_URL,
                params={"method": "auth.getToken", "api_key": key, "format": "json"},
                timeout=10,
            ).json()
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": f"Could not request auth token: {e}"}
        token = resp.get("token")
        if not token:
            return {"ok": False, "error": f"Failed to get token: {resp.get('message') or resp}"}
        self._lfm_pending = (key, secret, token)
        webbrowser.open(f"https://www.last.fm/api/auth/?api_key={key}&token={token}")
        return {"ok": True}

    def lastfm_finish_auth(self) -> dict:
        """Second step, after the user approved access in the browser: exchange the token for a session key."""
        if not self._lfm_pending:
            return {"ok": False, "error": "Start the Last.fm authorization first."}
        key, secret, token = self._lfm_pending
        params = {"method": "auth.getSession", "api_key": key, "token": token}
        params["api_sig"] = vg.lastfm_sign(params, secret)
        params["format"] = "json"
        try:
            resp = requests.get(vg.LASTFM_API_URL, params=params, timeout=10).json()
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": f"Could not exchange token: {e}"}
        session_key = (resp.get("session") or {}).get("key", "").strip()
        if not session_key:
            return {"ok": False, "error": f"Failed to get session key: {resp.get('message') or resp}"}
        self._lfm_pending = None
        self._engine.log("[Last.fm] Fetched Session Key.")
        return {"ok": True, "session_key": session_key}
