import asyncio
import hashlib
import json
import os
import re
import shutil
import tempfile
import threading
import time
import tkinter as tk
import webbrowser
from datetime import datetime, timezone
from pathlib import Path
from tkinter import messagebox, scrolledtext, ttk

import requests
import sounddevice as sd
from dotenv import load_dotenv, set_key
from pypresence import ActivityType, AioPresence, StatusDisplayType
from scipy.io.wavfile import write as write_wav
from shazamio import Shazam

COFFEE_URL = "https://buymeacoffee.com/CelestialGarlic"
LASTFM_API_URL = "https://ws.audioscrobbler.com/2.0/"

APP_DATA_DIR = Path(os.getenv("APPDATA", Path.home())) / "VinylSpin"
APP_DATA_DIR.mkdir(parents=True, exist_ok=True)

_LEGACY_DATA_DIR = Path(os.getenv("APPDATA", Path.home())) / "VinylScrobbler"
for _fname in (".env", "collection_cache.json", "missing_from_discogs.json", "recent_scrobbles.json"):
    _target_f = APP_DATA_DIR / _fname
    if not _target_f.exists():
        for _src_dir in (Path("."), _LEGACY_DATA_DIR):
            _candidate = _src_dir / _fname
            if _candidate.exists():
                shutil.copy2(_candidate, _target_f)
                break

ENV_PATH = APP_DATA_DIR / ".env"
if not ENV_PATH.exists():
    ENV_PATH.touch()

load_dotenv(ENV_PATH, override=True)

CACHE_FILE = APP_DATA_DIR / "collection_cache.json"
MISSING_FILE = APP_DATA_DIR / "missing_from_discogs.json"
RECENT_SCROBBLES_FILE = APP_DATA_DIR / "recent_scrobbles.json"

DISCOGS_USERNAME = os.getenv("DISCOGS_USERNAME", "").strip()
DISCOGS_TOKEN = os.getenv("DISCOGS_TOKEN", "").strip()
DISCORD_APP_ID = os.getenv("DISCORD_APP_ID", "1581780939598602252").strip()
LISTENBRAINZ_TOKEN = os.getenv("LISTENBRAINZ_TOKEN", "").strip()

LASTFM_API_KEY = os.getenv("LASTFM_API_KEY", "").strip()
LASTFM_API_SECRET = os.getenv("LASTFM_API_SECRET", "").strip()
LASTFM_SESSION_KEY = os.getenv("LASTFM_SESSION_KEY", "").strip()

LISTEN_INTERVAL_SEC = int(os.getenv("LISTEN_INTERVAL_SEC", "25"))
RECORD_SECONDS = int(os.getenv("RECORD_SECONDS", "8"))
INACTIVITY_TIMEOUT_SEC = int(os.getenv("INACTIVITY_TIMEOUT_SEC", "1500"))
SCROBBLE_COOLDOWN_SEC = int(os.getenv("SCROBBLE_COOLDOWN_SEC", "120"))

USER_AGENT = f"VinylSpin/1.0 +{DISCOGS_USERNAME or 'user'}"


def reload_config() -> None:
    global DISCOGS_USERNAME, DISCOGS_TOKEN, DISCORD_APP_ID, LISTENBRAINZ_TOKEN
    global LASTFM_API_KEY, LASTFM_API_SECRET, LASTFM_SESSION_KEY
    global LISTEN_INTERVAL_SEC, RECORD_SECONDS, INACTIVITY_TIMEOUT_SEC, SCROBBLE_COOLDOWN_SEC, USER_AGENT

    load_dotenv(ENV_PATH, override=True)
    DISCOGS_USERNAME = os.getenv("DISCOGS_USERNAME", "").strip()
    DISCOGS_TOKEN = os.getenv("DISCOGS_TOKEN", "").strip()
    DISCORD_APP_ID = os.getenv("DISCORD_APP_ID", "1581780939598602252").strip()
    LISTENBRAINZ_TOKEN = os.getenv("LISTENBRAINZ_TOKEN", "").strip()

    LASTFM_API_KEY = os.getenv("LASTFM_API_KEY", "").strip()
    LASTFM_API_SECRET = os.getenv("LASTFM_API_SECRET", "").strip()
    LASTFM_SESSION_KEY = os.getenv("LASTFM_SESSION_KEY", "").strip()

    LISTEN_INTERVAL_SEC = int(os.getenv("LISTEN_INTERVAL_SEC", "25"))
    RECORD_SECONDS = int(os.getenv("RECORD_SECONDS", "8"))
    INACTIVITY_TIMEOUT_SEC = int(os.getenv("INACTIVITY_TIMEOUT_SEC", "1500"))
    SCROBBLE_COOLDOWN_SEC = int(os.getenv("SCROBBLE_COOLDOWN_SEC", "120"))
    USER_AGENT = f"VinylSpin/1.0 +{DISCOGS_USERNAME or 'user'}"


def normalize(text: str) -> str:
    text = text.lower().strip()
    text = re.sub(r"\(.*?\)|\[.*?\]", "", text)
    text = re.sub(r"[^a-z0-9\s]", "", text)
    return re.sub(r"\s+", " ", text).strip()


def split_artist_tokens(artist: str) -> set[str]:
    parts = re.split(r"\s*(?:,|&|\band\b|\bwith\b|\bfeat\.?\b|\bft\.?\b|/)\s*", artist, flags=re.IGNORECASE)
    return {normalize(p) for p in parts if normalize(p)}


def artists_match(detected_artist: str, discogs_artist: str) -> bool:
    n_det = normalize(detected_artist)
    n_disc = normalize(discogs_artist)
    if not n_det or not n_disc:
        return False
    if n_det in n_disc or n_disc in n_det:
        return True
    det_tokens = split_artist_tokens(detected_artist)
    disc_tokens = split_artist_tokens(discogs_artist)
    return bool(det_tokens & disc_tokens)


def make_track_key(artist: str, track: str) -> str:
    return f"{normalize(artist)}::{normalize(track)}"


def is_in_cooldown(
    track_key: str, cooldown_sec: int = SCROBBLE_COOLDOWN_SEC, now_ts: float | None = None
) -> tuple[bool, int]:
    """Return (in_cooldown, remaining_seconds) based on recent scrobble timestamps."""
    if cooldown_sec <= 0 or not RECENT_SCROBBLES_FILE.exists():
        return False, 0

    now = now_ts if now_ts is not None else time.time()
    try:
        with RECENT_SCROBBLES_FILE.open("r", encoding="utf-8") as f:
            history = json.load(f)
    except Exception:
        return False, 0

    last_ts = history.get(track_key)
    if not isinstance(last_ts, (int, float)):
        return False, 0

    elapsed = now - float(last_ts)
    if elapsed < cooldown_sec:
        return True, max(1, int(cooldown_sec - elapsed))
    return False, 0


def record_scrobble_timestamp(track_key: str, ts: float | None = None) -> None:
    """Persist the timestamp for a track and prune stale entries."""
    now = ts if ts is not None else time.time()
    max_age = max(SCROBBLE_COOLDOWN_SEC * 4, 3600)
    history: dict[str, float] = {}

    if RECENT_SCROBBLES_FILE.exists():
        try:
            with RECENT_SCROBBLES_FILE.open("r", encoding="utf-8") as f:
                loaded = json.load(f)
                if isinstance(loaded, dict):
                    history = {
                        k: float(v)
                        for k, v in loaded.items()
                        if isinstance(v, (int, float)) and (now - float(v)) <= max_age
                    }
        except Exception:
            history = {}

    history[track_key] = now
    with RECENT_SCROBBLES_FILE.open("w", encoding="utf-8") as f:
        json.dump(history, f, indent=2)


def format_pressing_display(raw_format: str) -> str:
    """Strip generic Discogs descriptors so pressing details fit cleanly on Discord."""
    skip_tags = {"Album", "Reissue", "Repress", "Stereo", "Single Sided"}
    clean_parts = [
        p.strip()
        for p in re.split(r"[,•]", raw_format)
        if p.strip() and p.strip() not in skip_tags
    ]
    return " • ".join(clean_parts) or "Vinyl"


def lastfm_sign(params: dict[str, str], secret: str) -> str:
    parts = [f"{k}{params[k]}" for k in sorted(params.keys())]
    raw = "".join(parts) + secret
    return hashlib.md5(raw.encode("utf-8")).hexdigest()


def lastfm_post(method: str, extra_params: dict[str, str], log_fn=print) -> dict | None:
    if not (LASTFM_API_KEY and LASTFM_API_SECRET and LASTFM_SESSION_KEY):
        return None

    params: dict[str, str] = {
        "method": method,
        "api_key": LASTFM_API_KEY,
        "sk": LASTFM_SESSION_KEY,
    }
    params.update(extra_params)
    params["api_sig"] = lastfm_sign(params, LASTFM_API_SECRET)
    params["format"] = "json"

    try:
        resp = requests.post(LASTFM_API_URL, data=params, timeout=10)
        data = resp.json()
        if "error" in data:
            log_fn(f"[Last.fm] {method} error {data.get('error')}: {data.get('message')}")
            return None
        return data
    except Exception as e:
        log_fn(f"[Last.fm] {method} failed: {e}")
        return None


def scrobble_lastfm(artist: str, track: str, album: str, timestamp: int, log_fn=print) -> None:
    if not (LASTFM_API_KEY and LASTFM_API_SECRET and LASTFM_SESSION_KEY):
        return

    now_payload = {"artist": artist, "track": track}
    if album:
        now_payload["album"] = album
    lastfm_post("track.updateNowPlaying", now_payload, log_fn=log_fn)

    scrobble_payload = {
        "artist": artist,
        "track": track,
        "timestamp": str(timestamp),
    }
    if album:
        scrobble_payload["album"] = album

    data = lastfm_post("track.scrobble", scrobble_payload, log_fn=log_fn)
    if data is not None:
        attr = (data.get("scrobbles") or {}).get("@attr") or {}
        accepted = int(attr.get("accepted", 0) or 0)
        ignored = int(attr.get("ignored", 0) or 0)
        if accepted > 0:
            log_fn(f"[Last.fm] Scrobbled: {artist} - {track} (accepted={accepted}, ignored={ignored})")
        else:
            log_fn(f"[Last.fm] Ignored scrobble for '{artist} - {track}': {data}")


def get_input_devices() -> list[tuple[int, str]]:
    devices = sd.query_devices()
    hostapis = sd.query_hostapis()
    result = []
    for idx, dev in enumerate(devices):
        if dev.get("max_input_channels", 0) > 0:
            api_name = hostapis[dev["hostapi"]]["name"]
            label = f"[{idx}] {dev['name']} ({api_name}, {dev['max_input_channels']}ch)"
            result.append((idx, label))
    return result


def fetch_release_tracks(release_id: int, headers: dict[str, str]) -> list[dict[str, str]]:
    try:
        resp = requests.get(
            f"https://api.discogs.com/releases/{release_id}",
            headers=headers,
            timeout=15,
        )
        if resp.status_code != 200:
            return []
        tracklist = resp.json().get("tracklist", [])
        tracks: list[dict[str, str]] = []
        for item in tracklist:
            raw_title = item.get("title", "").strip()
            norm = normalize(raw_title)
            if norm:
                tracks.append({"title": raw_title, "norm": norm})
            for sub in item.get("sub_tracks", []):
                sub_raw = sub.get("title", "").strip()
                sub_norm = normalize(sub_raw)
                if sub_norm:
                    tracks.append({"title": sub_raw, "norm": sub_norm})
        return tracks
    except Exception:
        return []


def _extract_track_entries(tracks_field: list) -> list[dict[str, str]]:
    entries: list[dict[str, str]] = []
    for t in tracks_field or []:
        if isinstance(t, dict) and t.get("norm"):
            entries.append({"title": t.get("title", t["norm"]), "norm": t["norm"]})
        elif isinstance(t, str) and normalize(t):
            entries.append({"title": t, "norm": normalize(t)})
    return entries


def sync_discogs_collection(force: bool = False, log_fn=print, progress_fn=None) -> list[dict]:
    existing_by_id: dict[int, dict] = {}
    has_rich_tracks = True
    if CACHE_FILE.exists():
        try:
            with CACHE_FILE.open("r", encoding="utf-8") as f:
                cached_data = json.load(f)
                for item in cached_data:
                    if isinstance(item.get("id"), int):
                        existing_by_id[item["id"]] = item
                has_rich_tracks = all(
                    isinstance(item.get("tracks"), list)
                    and (not item.get("tracks") or isinstance(item["tracks"][0], dict))
                    for item in cached_data
                )
                age_hours = (time.time() - CACHE_FILE.stat().st_mtime) / 3600
                if not force and age_hours < 24 and has_rich_tracks:
                    log_fn(f"[Discogs] Loaded {len(cached_data)} cached releases.")
                    if progress_fn:
                        progress_fn(0, 0, "")
                    return cached_data
        except Exception:
            existing_by_id = {}
            has_rich_tracks = False

    if not DISCOGS_TOKEN or not DISCOGS_USERNAME:
        log_fn("[Discogs] Open Settings to enter your Discogs username & token.")
        if progress_fn:
            progress_fn(0, 0, "")
        return []

    log_fn(f"[Discogs] Syncing collection & tracklists for {DISCOGS_USERNAME}...")
    if progress_fn:
        progress_fn(0, 0, "Fetching Discogs collection pages...")

    headers = {
        "Authorization": f"Discogs token={DISCOGS_TOKEN}",
        "User-Agent": USER_AGENT,
    }
    url = f"https://api.discogs.com/users/{DISCOGS_USERNAME}/collection/folders/0/releases"
    params = {"page": 1, "per_page": 100}
    releases = []

    while True:
        resp = requests.get(url, headers=headers, params=params, timeout=15)
        resp.raise_for_status()
        payload = resp.json()

        for item in payload.get("releases", []):
            info = item.get("basic_information", {})
            rel_id = info.get("id")
            artists = ", ".join(
                re.sub(r"\s*\(\d+\)$", "", a.get("name", ""))
                for a in info.get("artists", [])
            )
            formats_list = []
            for fmt in info.get("formats", []):
                qty = fmt.get("qty", "1")
                name = fmt.get("name", "")
                descs = fmt.get("descriptions", [])
                prefix = f"{qty}×" if str(qty) != "1" else ""
                parts = [f"{prefix}{name}"] + descs
                formats_list.append(", ".join(p for p in parts if p))

            prev = existing_by_id.get(rel_id, {})
            prev_entries = _extract_track_entries(prev.get("tracks", [])) if has_rich_tracks else []
            tracks = prev_entries if prev_entries else None

            releases.append(
                {
                    "id": rel_id,
                    "title": info.get("title", ""),
                    "artist": artists,
                    "norm_title": normalize(info.get("title", "")),
                    "norm_artist": normalize(artists),
                    "year": info.get("year"),
                    "format_str": " • ".join(formats_list) or "Vinyl",
                    "cover_image": info.get("cover_image", ""),
                    "tracks": tracks,
                }
            )

        pagination = payload.get("pagination", {})
        total_pages = pagination.get("pages", 1)
        if progress_fn:
            progress_fn(0, 0, f"Fetched page {params['page']}/{total_pages} ({len(releases)} releases)...")
        if params["page"] >= total_pages:
            break
        params["page"] += 1
        time.sleep(1.1)

    missing_tracklists = [r for r in releases if r["tracks"] is None and isinstance(r["id"], int)]
    total_missing = len(missing_tracklists)
    if total_missing > 0:
        log_fn(f"[Discogs] Indexing tracklists for {total_missing} releases (one-time)...")
        if progress_fn:
            progress_fn(0, total_missing, f"Indexing tracklists: 0 / {total_missing} releases...")
        for idx, rel in enumerate(missing_tracklists, start=1):
            rel["tracks"] = fetch_release_tracks(rel["id"], headers)
            if progress_fn:
                progress_fn(
                    idx,
                    total_missing,
                    f"Indexing tracklists: {idx} / {total_missing} ({rel['artist']} - {rel['title']})",
                )
            if idx % 25 == 0:
                log_fn(f"[Discogs] Indexed {idx}/{total_missing} tracklists...")
            time.sleep(1.05)

    for rel in releases:
        if rel["tracks"] is None:
            rel["tracks"] = []

    with CACHE_FILE.open("w", encoding="utf-8") as f:
        json.dump(releases, f, indent=2, ensure_ascii=False)

    if progress_fn:
        progress_fn(0, 0, "")
    log_fn(f"[Discogs] Cached {len(releases)} releases with tracklists.")
    return releases


def match_collection(artist: str, album: str, track: str, collection: list[dict]) -> dict | None:
    if not collection:
        return None

    n_album = normalize(album)
    n_track = normalize(track)

    artist_releases = [r for r in collection if artists_match(artist, r.get("artist", ""))]
    if not artist_releases:
        return None

    matches: list[dict] = []

    if n_album:
        matches = [
            r
            for r in artist_releases
            if n_album == r["norm_title"] or n_album in r["norm_title"] or r["norm_title"] in n_album
        ]

    if not matches and n_track:
        matches = [
            r
            for r in artist_releases
            if any(
                n_track == entry["norm"] or n_track in entry["norm"] or entry["norm"] in n_track
                for entry in _extract_track_entries(r.get("tracks", []))
            )
        ]

    if matches:
        match = matches[0].copy()
        match["clean_format_str"] = format_pressing_display(match["format_str"])
        if len(matches) > 1:
            match["clean_format_str"] += f" ({len(matches)} copies owned)"

        matched_track_title = ""
        if n_track:
            for entry in _extract_track_entries(match.get("tracks", [])):
                if n_track == entry["norm"] or n_track in entry["norm"] or entry["norm"] in n_track:
                    matched_track_title = entry["title"]
                    break
        match["matched_track"] = matched_track_title
        return match
    return None


def log_missing_record(artist: str, album: str, track: str, log_fn=print) -> None:
    existing = []
    if MISSING_FILE.exists():
        with MISSING_FILE.open("r", encoding="utf-8") as f:
            existing = json.load(f)

    key = f"{normalize(artist)}::{normalize(album or track)}"
    if any(item.get("key") == key for item in existing):
        return

    existing.append(
        {
            "key": key,
            "artist": artist,
            "album": album or "(Unknown Album)",
            "detected_track": track,
            "first_spun": datetime.now(timezone.utc).isoformat(),
        }
    )
    with MISSING_FILE.open("w", encoding="utf-8") as f:
        json.dump(existing, f, indent=2, ensure_ascii=False)

    log_fn(f"[!] NOT IN DISCOGS: '{artist} - {album or track}' logged to Missing Records.")


def submit_listenbrainz(artist: str, track: str, album: str, log_fn=print) -> bool:
    if not LISTENBRAINZ_TOKEN:
        return False
    try:
        resp = requests.post(
            "https://api.listenbrainz.org/1/submit-listens",
            headers={
                "Authorization": f"Token {LISTENBRAINZ_TOKEN}",
                "User-Agent": USER_AGENT,
            },
            json={
                "listen_type": "single",
                "payload": [
                    {
                        "listened_at": int(time.time()),
                        "track_metadata": {
                            "artist_name": artist,
                            "track_name": track,
                            "release_name": album,
                        },
                    }
                ],
            },
            timeout=10,
        )
        if resp.status_code in (200, 202):
            log_fn(f"[ListenBrainz] Logged: {artist} - {track}")
            return True
        snippet = resp.text.strip().replace("\n", " ")[:140]
        log_fn(f"[ListenBrainz] HTTP {resp.status_code}: {snippet}")
        return False
    except Exception as e:
        log_fn(f"[ListenBrainz] Failed: {e}")
        return False


def record_audio_snippet(device_index: int | None, seconds: int = 8, sample_rate: int = 44100) -> str:
    recording = sd.rec(
        int(seconds * sample_rate),
        samplerate=sample_rate,
        channels=1,
        dtype="int16",
        device=device_index,
    )
    sd.wait()
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".wav")
    write_wav(tmp.name, sample_rate, recording)
    tmp.close()
    return tmp.name


async def identify_track(shazam: Shazam, wav_path: str) -> dict | None:
    try:
        out = await shazam.recognize(wav_path)
        track = out.get("track")
        if not track:
            return None

        title = track.get("title", "")
        artist = track.get("subtitle", "")
        album = ""
        for section in track.get("sections", []):
            for meta in section.get("metadata", []):
                if meta.get("title", "").lower() == "album":
                    album = meta.get("text", "")
                    break

        cover = track.get("images", {}).get("coverarthq") or track.get("images", {}).get("coverart", "")
        return {"title": title, "artist": artist, "album": album, "cover": cover}
    finally:
        if os.path.exists(wav_path):
            os.remove(wav_path)


async def connect_discord_rpc(app_id: str, log_fn=print) -> AioPresence:
    for pipe_idx in range(10):
        candidate = AioPresence(app_id, pipe=pipe_idx)
        try:
            await candidate.connect()
            log_fn(f"[Discord] Connected to RPC on pipe {pipe_idx} (App ID: {app_id})")
            return candidate
        except PermissionError:
            try:
                if getattr(candidate, "sock_writer", None) is not None:
                    await candidate.close()
            except Exception:
                pass
            continue
        except Exception as e:
            try:
                if getattr(candidate, "sock_writer", None) is not None:
                    await candidate.close()
            except Exception:
                pass
            log_fn(f"[Discord] Pipe {pipe_idx} unavailable ({e})")
            break

    raise RuntimeError(
        "Could not connect to Discord RPC (Access is denied). "
        "Ensure Discord and VinylScrobbler run at the same privilege level."
    )


class VinylScrobblerGUI:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("VinylSpin — Discogs, ListenBrainz, Last.fm & Discord RPC")
        self.root.geometry("780x560")
        self.root.minsize(700, 480)

        self.stop_event = threading.Event()
        self.wake_event = threading.Event()
        self.worker_thread: threading.Thread | None = None
        self.sync_in_progress = False
        self.collection: list[dict] = []
        self.device_map: dict[str, int] = {}

        self._build_ui()
        self._refresh_devices()
        self._check_scrobble_config()
        self._initial_sync()

    def _build_ui(self) -> None:
        pad = {"padx": 12, "pady": 6}

        top_frame = ttk.Frame(self.root)
        top_frame.pack(fill="x", **pad)

        self.start_btn = ttk.Button(top_frame, text="Start Listening", command=self.start_listening)
        self.start_btn.pack(side="left", padx=(0, 6))

        self.stop_btn = ttk.Button(top_frame, text="Stop", command=self.stop_listening, state="disabled")
        self.stop_btn.pack(side="left", padx=(0, 6))

        self.sample_now_btn = ttk.Button(
            top_frame, text="Sample Now", command=self.trigger_sample_now, state="disabled"
        )
        self.sample_now_btn.pack(side="left", padx=(0, 12))

        self.sync_btn = ttk.Button(top_frame, text="Sync Discogs", command=self.force_sync_discogs)
        self.sync_btn.pack(side="left", padx=(0, 6))

        self.missing_btn = ttk.Button(top_frame, text="Missing Records", command=self.show_missing_records)
        self.missing_btn.pack(side="left", padx=(0, 6))

        self.settings_btn = ttk.Button(top_frame, text="Settings", command=self.open_settings)
        self.settings_btn.pack(side="left", padx=(0, 6))

        self.coffee_btn = ttk.Button(
            top_frame,
            text="Buy Me a Coffee",
            command=lambda: webbrowser.open(COFFEE_URL),
        )
        self.coffee_btn.pack(side="left")

        self.status_badge = ttk.Label(top_frame, text="Idle", font=("Segoe UI", 10, "bold"))
        self.status_badge.pack(side="right")

        audio_frame = ttk.LabelFrame(self.root, text="Audio Input (Mic / Line-In)")
        audio_frame.pack(fill="x", **pad)

        self.device_combo = ttk.Combobox(audio_frame, state="readonly")
        self.device_combo.pack(side="left", fill="x", expand=True, padx=(8, 6), pady=8)
        self.device_combo.bind("<<ComboboxSelected>>", self._on_device_selected)

        refresh_btn = ttk.Button(audio_frame, text="Refresh", command=self._refresh_devices)
        refresh_btn.pack(side="right", padx=(0, 8), pady=8)

        now_frame = ttk.LabelFrame(self.root, text="Now Spinning")
        now_frame.pack(fill="x", **pad)

        self.track_var = tk.StringVar(value="Nothing detected yet")
        self.pressing_var = tk.StringVar(value="Waiting for audio input...")
        self.discogs_var = tk.StringVar(value=f"Collection: {DISCOGS_USERNAME or 'Not set'}")

        ttk.Label(now_frame, textvariable=self.track_var, font=("Segoe UI", 11, "bold")).pack(
            anchor="w", padx=10, pady=(6, 2)
        )
        ttk.Label(now_frame, textvariable=self.pressing_var).pack(anchor="w", padx=10, pady=1)
        ttk.Label(now_frame, textvariable=self.discogs_var).pack(anchor="w", padx=10, pady=(1, 6))

        self.sync_progress_frame = ttk.Frame(now_frame)
        self.sync_progress_var = tk.StringVar(value="")
        ttk.Label(self.sync_progress_frame, textvariable=self.sync_progress_var, font=("Segoe UI", 8)).pack(
            anchor="w", pady=(0, 2)
        )
        self.sync_progressbar = ttk.Progressbar(self.sync_progress_frame, mode="determinate")
        self.sync_progressbar.pack(fill="x")

        log_frame = ttk.LabelFrame(self.root, text="Activity Log")
        log_frame.pack(fill="both", expand=True, **pad)

        self.log_box = scrolledtext.ScrolledText(log_frame, height=12, state="disabled", font=("Consolas", 9))
        self.log_box.pack(fill="both", expand=True, padx=8, pady=8)

        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

    def _update_sync_progress(self, current: int, total: int, label: str) -> None:
        def _apply():
            if not label:
                if str(self.sync_progressbar["mode"]) == "indeterminate":
                    self.sync_progressbar.stop()
                self.sync_progress_frame.pack_forget()
                return

            if not self.sync_progress_frame.winfo_ismapped():
                self.sync_progress_frame.pack(fill="x", padx=10, pady=(0, 8))

            self.sync_progress_var.set(label[:95])
            if total > 0:
                if str(self.sync_progressbar["mode"]) == "indeterminate":
                    self.sync_progressbar.stop()
                self.sync_progressbar.configure(mode="determinate", maximum=total, value=current)
            else:
                if str(self.sync_progressbar["mode"]) != "indeterminate":
                    self.sync_progressbar.configure(mode="indeterminate")
                    self.sync_progressbar.start(12)

        self.root.after(0, _apply)

    def _check_scrobble_config(self) -> None:
        if LISTENBRAINZ_TOKEN:
            self.log(f"[ListenBrainz] Scrobbling enabled (cooldown: {SCROBBLE_COOLDOWN_SEC}s).")
        else:
            self.log("[ListenBrainz] Open Settings to add your ListenBrainz User Token.")
        if LASTFM_API_KEY and LASTFM_API_SECRET and LASTFM_SESSION_KEY:
            self.log("[Last.fm] Direct scrobbling enabled.")

    def fetch_lastfm_session_key(
        self, api_key: str, api_secret: str, parent: tk.Toplevel
    ) -> str | None:
        api_key = api_key.strip()
        api_secret = api_secret.strip()
        if not api_key or not api_secret:
            messagebox.showerror(
                "Missing Credentials",
                "Enter your Last.fm API Key and Last.fm API Secret first.",
                parent=parent,
            )
            return None

        try:
            token_resp = requests.get(
                LASTFM_API_URL,
                params={"method": "auth.getToken", "api_key": api_key, "format": "json"},
                timeout=10,
            ).json()
        except Exception as e:
            messagebox.showerror("Last.fm Error", f"Could not request auth token:\n{e}", parent=parent)
            return None

        token = token_resp.get("token")
        if not token:
            msg = token_resp.get("message") or str(token_resp)
            messagebox.showerror("Last.fm Token Error", f"Failed to get token: {msg}", parent=parent)
            return None

        auth_url = f"https://www.last.fm/api/auth/?api_key={api_key}&token={token}"
        webbrowser.open(auth_url)

        approved = messagebox.askokcancel(
            "Authorize on Last.fm",
            "A browser window opened to Last.fm.\n\n"
            "1. Click 'Yes, allow access' on Last.fm.\n"
            "2. Click OK here to fetch your Session Key.",
            parent=parent,
        )
        if not approved:
            return None

        session_params = {
            "method": "auth.getSession",
            "api_key": api_key,
            "token": token,
        }
        session_params["api_sig"] = lastfm_sign(session_params, api_secret)
        session_params["format"] = "json"

        try:
            sess_resp = requests.get(LASTFM_API_URL, params=session_params, timeout=10).json()
        except Exception as e:
            messagebox.showerror("Last.fm Error", f"Could not exchange token:\n{e}", parent=parent)
            return None

        session_key = (sess_resp.get("session") or {}).get("key", "").strip()
        if not session_key:
            msg = sess_resp.get("message") or str(sess_resp)
            messagebox.showerror("Last.fm Session Error", f"Failed to get session key: {msg}", parent=parent)
            return None

        self.log("[Last.fm] Fetched Session Key.")
        return session_key

    def open_settings(self) -> None:
        win = tk.Toplevel(self.root)
        win.title("VinylScrobbler Settings")
        win.geometry("610x475")
        win.resizable(False, False)
        win.transient(self.root)
        win.grab_set()

        frame = ttk.Frame(win, padding=14)
        frame.pack(fill="both", expand=True)

        fields = [
            ("Discogs Username:", "DISCOGS_USERNAME", DISCOGS_USERNAME, False),
            ("Discogs Token:", "DISCOGS_TOKEN", DISCOGS_TOKEN, True),
            ("ListenBrainz Token:", "LISTENBRAINZ_TOKEN", LISTENBRAINZ_TOKEN, True),
            ("Last.fm API Key (Opt.):", "LASTFM_API_KEY", LASTFM_API_KEY, False),
            ("Last.fm API Secret (Opt.):", "LASTFM_API_SECRET", LASTFM_API_SECRET, True),
            ("Last.fm Session Key (Opt.):", "LASTFM_SESSION_KEY", LASTFM_SESSION_KEY, True),
            ("Discord App ID:", "DISCORD_APP_ID", DISCORD_APP_ID, False),
            ("Listen Interval (sec):", "LISTEN_INTERVAL_SEC", str(LISTEN_INTERVAL_SEC), False),
            ("Cooldown Guard (sec):", "SCROBBLE_COOLDOWN_SEC", str(SCROBBLE_COOLDOWN_SEC), False),
        ]

        vars_map: dict[str, tk.StringVar] = {}
        for row_idx, (label_text, key, initial_val, is_secret) in enumerate(fields):
            ttk.Label(frame, text=label_text).grid(row=row_idx, column=0, sticky="w", pady=4, padx=(0, 10))
            var = tk.StringVar(value=initial_val)
            vars_map[key] = var

            if key == "LASTFM_SESSION_KEY":
                sk_row = ttk.Frame(frame)
                sk_row.grid(row=row_idx, column=1, sticky="ew", pady=4)
                entry = ttk.Entry(sk_row, textvariable=var, width=26, show="*" if is_secret else "")
                entry.pack(side="left", fill="x", expand=True, padx=(0, 6))

                def _on_get_sk(v=var) -> None:
                    sk = self.fetch_lastfm_session_key(
                        vars_map["LASTFM_API_KEY"].get(),
                        vars_map["LASTFM_API_SECRET"].get(),
                        win,
                    )
                    if sk:
                        v.set(sk)

                ttk.Button(sk_row, text="Get Last.FM Session Key", command=_on_get_sk).pack(side="left")
            else:
                entry = ttk.Entry(frame, textvariable=var, width=44, show="*" if is_secret else "")
                entry.grid(row=row_idx, column=1, sticky="ew", pady=4)

        links_row = ttk.Frame(frame)
        links_row.grid(row=len(fields), column=0, columnspan=2, sticky="w", pady=(10, 4))

        ttk.Button(
            links_row,
            text="Get ListenBrainz Token",
            command=lambda: webbrowser.open("https://listenbrainz.org/settings/"),
        ).pack(side="left", padx=(0, 6))

        ttk.Button(
            links_row,
            text="Get Discogs Token",
            command=lambda: webbrowser.open("https://www.discogs.com/settings/developers"),
        ).pack(side="left", padx=(0, 6))

        ttk.Button(
            links_row,
            text="Open Data Folder",
            command=lambda: os.startfile(str(APP_DATA_DIR)),
        ).pack(side="left")

        def _save():
            for key, var in vars_map.items():
                val = var.get().strip()
                if key in ("LISTEN_INTERVAL_SEC", "SCROBBLE_COOLDOWN_SEC") and not val.isdigit():
                    messagebox.showerror("Invalid Value", f"{key} must be a whole number.", parent=win)
                    return
                set_key(str(ENV_PATH), key, val)

            reload_config()
            self.discogs_var.set(f"Discogs ({DISCOGS_USERNAME or 'Not set'}): {len(self.collection)} releases")
            self.log("[Settings] Saved configuration.")
            self._check_scrobble_config()
            win.destroy()

        btn_row = ttk.Frame(frame)
        btn_row.grid(row=len(fields) + 1, column=0, columnspan=2, sticky="e", pady=(14, 0))
        ttk.Button(btn_row, text="Cancel", command=win.destroy).pack(side="right", padx=(6, 0))
        ttk.Button(btn_row, text="Save Settings", command=_save).pack(side="right")

    def log(self, message: str) -> None:
        def _append():
            ts = datetime.now().strftime("%H:%M:%S")
            self.log_box.configure(state="normal")
            self.log_box.insert("end", f"[{ts}] {message}\n")
            self.log_box.see("end")
            self.log_box.configure(state="disabled")

        self.root.after(0, _append)

    def _refresh_devices(self) -> None:
        self.device_map.clear()
        items = get_input_devices()
        labels = ["Default Input (System)"]
        for idx, label in items:
            self.device_map[label] = idx
            labels.append(label)

        self.device_combo["values"] = labels
        saved_idx = os.getenv("AUDIO_DEVICE_INDEX", "").strip()
        selected = "Default Input (System)"
        if saved_idx.isdigit():
            target = int(saved_idx)
            for label, idx in self.device_map.items():
                if idx == target:
                    selected = label
                    break
        self.device_combo.set(selected)

    def _on_device_selected(self, _event=None) -> None:
        choice = self.device_combo.get()
        idx_str = str(self.device_map[choice]) if choice in self.device_map else ""
        os.environ["AUDIO_DEVICE_INDEX"] = idx_str
        set_key(str(ENV_PATH), "AUDIO_DEVICE_INDEX", idx_str)
        self.log(f"[Audio] Selected input: {choice}")

    def _initial_sync(self) -> None:
        if self.sync_in_progress:
            return
        self.sync_in_progress = True
        self.sync_btn.configure(state="disabled")

        def _run():
            try:
                self.collection = sync_discogs_collection(
                    force=False, log_fn=self.log, progress_fn=self._update_sync_progress
                )
                self.root.after(
                    0,
                    lambda: self.discogs_var.set(
                        f"Discogs ({DISCOGS_USERNAME or 'Not set'}): {len(self.collection)} releases"
                    ),
                )
            except Exception as e:
                self.log(f"[Discogs] Sync error: {e}")
                self._update_sync_progress(0, 0, "")
            finally:
                self.sync_in_progress = False
                self.root.after(0, lambda: self.sync_btn.configure(state="normal"))

        threading.Thread(target=_run, daemon=True).start()

    def force_sync_discogs(self) -> None:
        if self.sync_in_progress:
            return
        self.sync_in_progress = True
        self.sync_btn.configure(state="disabled")

        def _run():
            try:
                self.collection = sync_discogs_collection(
                    force=True, log_fn=self.log, progress_fn=self._update_sync_progress
                )
                self.root.after(
                    0,
                    lambda: self.discogs_var.set(
                        f"Discogs ({DISCOGS_USERNAME or 'Not set'}): {len(self.collection)} releases"
                    ),
                )
            except Exception as e:
                self.log(f"[Discogs] Force sync failed: {e}")
                self._update_sync_progress(0, 0, "")
            finally:
                self.sync_in_progress = False
                self.root.after(0, lambda: self.sync_btn.configure(state="normal"))

        threading.Thread(target=_run, daemon=True).start()

    def show_missing_records(self) -> None:
        if not MISSING_FILE.exists():
            messagebox.showinfo("Missing Records", "No uncataloged records logged yet.")
            return
        with MISSING_FILE.open("r", encoding="utf-8") as f:
            data = json.load(f)
        if not data:
            messagebox.showinfo("Missing Records", "No uncataloged records logged yet.")
            return
        lines = [f"• {item.get('artist')} — {item.get('album')} (track: {item.get('detected_track')})" for item in data]
        messagebox.showinfo("Not in Discogs Collection", "\n".join(lines))

    def start_listening(self) -> None:
        if self.worker_thread and self.worker_thread.is_alive():
            return
        self.stop_event.clear()
        self.wake_event.clear()
        self.start_btn.configure(state="disabled")
        self.stop_btn.configure(state="normal")
        self.sample_now_btn.configure(state="normal")
        self.status_badge.configure(text="Listening")

        choice = self.device_combo.get()
        dev_idx = self.device_map.get(choice)

        self.worker_thread = threading.Thread(
            target=self._run_async_worker,
            args=(dev_idx,),
            daemon=True,
        )
        self.worker_thread.start()

    def stop_listening(self) -> None:
        self.stop_event.set()
        self.wake_event.set()
        self.stop_btn.configure(state="disabled")
        self.sample_now_btn.configure(state="disabled")
        self.status_badge.configure(text="Stopping...")

    def trigger_sample_now(self) -> None:
        if self.worker_thread and self.worker_thread.is_alive() and not self.stop_event.is_set():
            self.log("[Audio] Manual sample requested...")
            self.wake_event.set()

    async def _listen_loop(self, dev_idx: int | None) -> None:
        shazam = Shazam()
        rpc = None
        last_track_key = ""
        last_detected_ts = 0.0
        presence_active = False

        try:
            rpc = await connect_discord_rpc(DISCORD_APP_ID, log_fn=self.log)

            while not self.stop_event.is_set():
                self.log("[Audio] Sampling snippet...")
                wav_path = await asyncio.to_thread(
                    record_audio_snippet, dev_idx, RECORD_SECONDS, 44100
                )
                if self.stop_event.is_set():
                    if os.path.exists(wav_path):
                        os.remove(wav_path)
                    break

                detected = await identify_track(shazam, wav_path)
                now = time.time()
                ts_int = int(now)

                if detected and detected["title"]:
                    last_detected_ts = now
                    match = match_collection(
                        detected["artist"], detected["album"], detected["title"], self.collection
                    )
                    resolved_track = (match.get("matched_track") if match else "") or detected["title"]
                    track_key = make_track_key(detected["artist"], resolved_track)

                    if track_key != last_track_key:
                        last_track_key = track_key

                        if match:
                            pressing_info = match["clean_format_str"]
                            art_url = match["cover_image"] or detected["cover"]
                            album_display = match["title"]
                            discogs_status = "In Discogs Collection"
                        else:
                            pressing_info = "Uncataloged Vinyl"
                            art_url = detected["cover"]
                            album_display = detected["album"] or resolved_track
                            discogs_status = "Not in Discogs (Logged)"
                            log_missing_record(
                                detected["artist"], detected["album"], resolved_track, log_fn=self.log
                            )

                        server_line = f"{detected['artist']} - {resolved_track} - Vinyl"
                        self.log(f"{server_line} | {pressing_info} | {discogs_status}")
                        self.root.after(
                            0,
                            lambda t=server_line,
                            p=pressing_info,
                            d=f"{album_display} • {discogs_status}": (
                                self.track_var.set(t),
                                self.pressing_var.set(p),
                                self.discogs_var.set(d),
                            ),
                        )

                        rpc_kwargs = {
                            "activity_type": ActivityType.LISTENING,
                            "status_display_type": StatusDisplayType.DETAILS,
                            "details": server_line[:128],
                            "state": pressing_info[:128],
                            "large_text": album_display[:128],
                            "start": ts_int,
                        }
                        if art_url:
                            rpc_kwargs["large_image"] = art_url

                        await rpc.update(**rpc_kwargs)
                        presence_active = True

                        in_cooldown, remaining = is_in_cooldown(track_key, SCROBBLE_COOLDOWN_SEC, now)
                        if in_cooldown:
                            self.log(
                                f"[Cooldown] Skipping duplicate scrobble for '{detected['artist']} - {resolved_track}' ({remaining}s left)."
                            )
                        else:
                            lastfm_enabled = bool(LASTFM_API_KEY and LASTFM_API_SECRET and LASTFM_SESSION_KEY)
                            if lastfm_enabled:
                                await asyncio.to_thread(
                                    scrobble_lastfm,
                                    detected["artist"],
                                    resolved_track,
                                    album_display,
                                    ts_int,
                                    self.log,
                                )
                            submitted_lb = await asyncio.to_thread(
                                submit_listenbrainz, detected["artist"], resolved_track, album_display, self.log
                            )
                            if submitted_lb or lastfm_enabled:
                                record_scrobble_timestamp(track_key, now)
                else:
                    if presence_active and (now - last_detected_ts) > INACTIVITY_TIMEOUT_SEC:
                        await rpc.clear()
                        presence_active = False
                        last_track_key = ""
                        self.log("[Discord] Cleared presence due to inactivity.")

                self.wake_event.clear()
                for _ in range(LISTEN_INTERVAL_SEC):
                    if self.stop_event.is_set() or self.wake_event.is_set():
                        break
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
            self.root.after(
                0,
                lambda: (
                    self.start_btn.configure(state="normal"),
                    self.stop_btn.configure(state="disabled"),
                    self.sample_now_btn.configure(state="disabled"),
                    self.status_badge.configure(text="Idle"),
                ),
            )

    def _run_async_worker(self, dev_idx: int | None) -> None:
        asyncio.run(self._listen_loop(dev_idx))

    def _on_close(self) -> None:
        self.stop_event.set()
        self.wake_event.set()
        self.root.destroy()


if __name__ == "__main__":
    root = tk.Tk()
    app = VinylScrobblerGUI(root)
    root.mainloop()