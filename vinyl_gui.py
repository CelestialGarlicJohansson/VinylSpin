import asyncio
import functools
import hashlib
import inspect
import json
import math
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

import numpy as np
import requests
import sounddevice as sd
from dotenv import load_dotenv, set_key
from pypresence import ActivityType, AioPresence, StatusDisplayType
from scipy.io.wavfile import write as write_wav
from shazamio import Shazam

from vinyl_session import SessionState, observe_detection
from vinyl_widgets import (
    DEFAULT_SKIN,
    SKINS,
    GlowButton,
    PillBadge,
    Skin,
    SpinningVinyl,
    WaveformMeter,
    load_art_photo,
)

COFFEE_URL = "https://buymeacoffee.com/CelestialGarlic"
LASTFM_API_URL = "https://ws.audioscrobbler.com/2.0/"
SILENCE_RMS_THRESHOLD = 0.0025  # ~ -52.0 dBFS; preserves quiet line-in passages while skipping dead air
SILENCE_SLEEP_SECONDS = 2.0  # Fast wake-up poll when needle is up / silent
WAKE_PROBE_SECONDS = 0.6     # Quick RMS probe before full capture
LOCAL_FP_SIMILARITY_THRESHOLD = 0.80  # Cosine of MEAN-CENTERED vectors (raw cosine is ~all spectral tilt; 0.92 raw was meaningless)
LOCAL_FP_MARGIN = 0.05  # Best key must beat the second-best distinct key by this much
LOCAL_FP_MIN_KEYS = 5  # Mean-centering needs a few distinct tracks to be meaningful; fewer -> no local match
MANUAL_FP_MAX_AGE_SEC = 20.0  # A manual tracklist click may only learn from a fingerprint this fresh
MAX_LOCAL_FINGERPRINTS = 600
TRACKS_SCHEMA_VERSION = 2  # Bump to force an automatic tracklist refetch (v2 = stores Discogs `position` codes)

APP_DATA_DIR = Path(os.getenv("APPDATA", Path.home())) / "VinylSpin"
APP_DATA_DIR.mkdir(parents=True, exist_ok=True)

_LEGACY_DATA_DIR = Path(os.getenv("APPDATA", Path.home())) / "VinylScrobbler"
for _fname in (
    ".env",
    "collection_cache.json",
    "missing_from_discogs.json",
    "recent_scrobbles.json",
    "local_fingerprints.json",
):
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
LOCAL_FINGERPRINTS_FILE = APP_DATA_DIR / "local_fingerprints.json"

DISCOGS_USERNAME = os.getenv("DISCOGS_USERNAME", "").strip()
DISCOGS_TOKEN = os.getenv("DISCOGS_TOKEN", "").strip()
DISCORD_APP_ID = os.getenv("DISCORD_APP_ID", "1581780939598602252").strip()
LISTENBRAINZ_TOKEN = os.getenv("LISTENBRAINZ_TOKEN", "").strip()

LASTFM_API_KEY = os.getenv("LASTFM_API_KEY", "").strip()
LASTFM_API_SECRET = os.getenv("LASTFM_API_SECRET", "").strip()
LASTFM_SESSION_KEY = os.getenv("LASTFM_SESSION_KEY", "").strip()

LISTEN_INTERVAL_SEC = int(os.getenv("LISTEN_INTERVAL_SEC", "15"))
RECORD_SECONDS = int(os.getenv("RECORD_SECONDS", "12"))
INACTIVITY_TIMEOUT_SEC = int(os.getenv("INACTIVITY_TIMEOUT_SEC", "1500"))
SCROBBLE_COOLDOWN_SEC = int(os.getenv("SCROBBLE_COOLDOWN_SEC", "240"))

USER_AGENT = f"VinylSpin/1.0 +{DISCOGS_USERNAME or 'user'}"

_FP_LOCK = threading.Lock()

# Dark theme palette (Spotify / Discord inspired). UI colours only; no recognition logic reads these.
DARK_BG = "#121212"
DARK_CARD = "#181818"
DARK_INPUT = "#242424"
DARK_BTN = "#2a2a2a"
DARK_BTN_HOVER = "#3a3a3a"
DARK_BORDER = "#2a2a2a"
DARK_TEXT = "#EDEDED"
DARK_MUTED = "#A7A7A7"
DARK_ACCENT = "#1DB954"
DARK_ACCENT_HOVER = "#1ED760"
DARK_DANGER = "#C62D3E"
DARK_DANGER_HOVER = "#E22134"
DARK_LOG_BG = "#0E0E0E"
DARK_LOG_FG = "#B3B3B3"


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

    LISTEN_INTERVAL_SEC = int(os.getenv("LISTEN_INTERVAL_SEC", "15"))
    RECORD_SECONDS = int(os.getenv("RECORD_SECONDS", "12"))
    INACTIVITY_TIMEOUT_SEC = int(os.getenv("INACTIVITY_TIMEOUT_SEC", "1500"))
    SCROBBLE_COOLDOWN_SEC = int(os.getenv("SCROBBLE_COOLDOWN_SEC", "240"))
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


def extract_spectral_fingerprint(samples: np.ndarray, sample_rate: int = 44100, n_bands: int = 24) -> list[float]:
    """Build a compact normalized log-frequency band descriptor for local spin matching."""
    arr = np.asarray(samples, dtype=np.float32).reshape(-1)
    if arr.size < 2048:
        return []
    if float(np.max(np.abs(arr))) > 1.5:
        arr = arr / 32768.0

    frame_len = 2048
    hop_len = 1024
    num_frames = 1 + (arr.size - frame_len) // hop_len
    if num_frames <= 0:
        return []

    if num_frames > 120:
        indices = np.linspace(0, num_frames - 1, 120, dtype=int)
    else:
        indices = np.arange(num_frames, dtype=int)

    window = np.hanning(frame_len).astype(np.float32)
    freqs = np.fft.rfftfreq(frame_len, d=1.0 / sample_rate)
    f_min = 60.0
    f_max = min(sample_rate * 0.45, 16000.0)
    edges = np.geomspace(f_min, f_max, n_bands + 1)

    band_masks = []
    for b in range(n_bands):
        mask = (freqs >= edges[b]) & (freqs < edges[b + 1])
        if not np.any(mask):
            nearest = int(np.argmin(np.abs(freqs - math.sqrt(edges[b] * edges[b + 1]))))
            mask = np.zeros_like(freqs, dtype=bool)
            mask[nearest] = True
        band_masks.append(mask)

    frame_vectors = []
    for idx in indices:
        start = int(idx) * hop_len
        seg = arr[start : start + frame_len] * window
        spec = np.abs(np.fft.rfft(seg))
        energies = np.array(
            [float(np.mean(spec[m] ** 2)) + 1e-12 for m in band_masks],
            dtype=np.float32,
        )
        log_e = np.log10(energies)
        norm = float(np.linalg.norm(log_e))
        if norm > 1e-8:
            log_e = log_e / norm
        frame_vectors.append(log_e)

    mean_vec = np.mean(np.stack(frame_vectors, axis=0), axis=0)
    norm = float(np.linalg.norm(mean_vec))
    if norm <= 1e-8:
        return []
    return [round(float(x), 6) for x in (mean_vec / norm)]


def _unit_vector(vec) -> np.ndarray | None:
    """L2-normalised float64 copy of ``vec``; None if it is not a usable numeric vector."""
    if not isinstance(vec, (list, tuple, np.ndarray)) or len(vec) == 0:
        return None
    try:
        arr = np.asarray(vec, dtype=np.float64).reshape(-1)
    except (TypeError, ValueError):
        return None
    norm = float(np.linalg.norm(arr))
    if not np.isfinite(norm) or norm <= 1e-8:
        return None
    return arr / norm


def _load_fingerprint_entries() -> list[dict]:
    if not LOCAL_FINGERPRINTS_FILE.exists():
        return []
    try:
        with LOCAL_FINGERPRINTS_FILE.open("r", encoding="utf-8") as f:
            loaded = json.load(f)
    except Exception:
        return []
    return [e for e in loaded if isinstance(e, dict)] if isinstance(loaded, list) else []


def upsert_fingerprint_entry(
    entries: list[dict],
    fingerprint: list[float],
    artist: str,
    track: str,
    album: str = "",
    cover: str = "",
    *,
    source: str = "shazam",
    release_id=None,
    now_iso: str = "",
) -> list[dict]:
    """Pure: return ``entries`` with exactly one entry for this track key (merging legacy duplicates).

    The stored vector is a running mean of the unit vectors seen for the key (existing weight capped at
    5 hits so the entry can still adapt). The merged entry moves to the end so the oldest are evicted first.
    """
    new_vec = _unit_vector(fingerprint)
    if new_vec is None or not artist or not track:
        return entries

    t_key = make_track_key(artist, track)
    others = [e for e in entries if e.get("key") != t_key]
    same = [e for e in entries if e.get("key") == t_key]

    total = new_vec.copy()
    hits = 1
    created_at = now_iso
    old_album, old_cover, old_source, old_release = "", "", "", None
    for item in same:
        old_vec = _unit_vector(item.get("vector"))
        item_hits = item.get("hits")
        item_hits = item_hits if isinstance(item_hits, int) and item_hits > 0 else 1
        hits += item_hits
        stamp = item.get("created_at") or item.get("updated_at") or ""
        if stamp and (not created_at or stamp < created_at):
            created_at = stamp
        old_album = item.get("album") or old_album
        old_cover = item.get("cover") or old_cover
        old_source = item.get("source") or old_source
        old_release = item.get("release_id") if item.get("release_id") is not None else old_release
        if old_vec is not None and old_vec.size == new_vec.size:
            total += old_vec * min(item_hits, 5)

    merged_vec = _unit_vector(total)
    if merged_vec is None:
        merged_vec = new_vec
    merged = {
        "key": t_key,
        "artist": artist,
        "track": track,
        "album": album or old_album,
        "cover": cover or old_cover,
        "vector": [round(float(x), 6) for x in merged_vec],
        "confirmed": True,
        "source": old_source or source,
        "release_id": release_id if release_id is not None else old_release,
        "hits": hits,
        "created_at": created_at,
        "updated_at": now_iso,
    }
    result = others + [merged]
    if len(result) > MAX_LOCAL_FINGERPRINTS:
        result = result[-MAX_LOCAL_FINGERPRINTS:]
    return result


def save_local_fingerprint(
    fingerprint: list[float],
    artist: str,
    track: str,
    album: str = "",
    cover: str = "",
    log_fn=print,
    *,
    source: str = "shazam",
    release_id=None,
    confirmed: bool = False,
) -> bool:
    """Upsert one CONFIRMED signature. Returns True if written.

    ``confirmed`` must be passed explicitly as True (a confirmed detection's confirming sample, or a
    manual click on a fresh sample). Signatures learned from LocalFP matches are never stored.
    """
    if not confirmed or source == "local_fp":
        return False
    if not fingerprint or not artist or not track:
        return False

    with _FP_LOCK:
        entries = _load_fingerprint_entries()
        updated = upsert_fingerprint_entry(
            entries,
            fingerprint,
            artist,
            track,
            album,
            cover,
            source=source,
            release_id=release_id,
            now_iso=datetime.now(timezone.utc).isoformat(),
        )
        if updated is entries:
            return False
        tmp_path = LOCAL_FINGERPRINTS_FILE.with_suffix(".json.tmp")
        with tmp_path.open("w", encoding="utf-8") as f:
            json.dump(updated, f, indent=2, ensure_ascii=False)
        os.replace(tmp_path, LOCAL_FINGERPRINTS_FILE)
    log_fn(f"[LocalFP] Learned signature for '{artist} - {track}' ({len(updated)} total, source={source}).")
    return True


def fresh_manual_fingerprint(
    fingerprint: list[float], fingerprint_ts: float, now: float, max_age_sec: float = MANUAL_FP_MAX_AGE_SEC
) -> list[float]:
    """Copy of ``fingerprint`` if it is recent enough to represent a manually clicked track, else []."""
    if not fingerprint or fingerprint_ts <= 0 or (now - fingerprint_ts) > max_age_sec:
        return []
    return list(fingerprint)


def rank_local_fingerprint(
    fingerprint: list[float],
    entries: list[dict],
    threshold: float = LOCAL_FP_SIMILARITY_THRESHOLD,
    margin: float = LOCAL_FP_MARGIN,
    min_keys: int = LOCAL_FP_MIN_KEYS,
) -> tuple[dict | None, float, float]:
    """Pure matcher. Returns (best entry or None, best score, second-best score).

    Entries are grouped by track key (duplicates averaged), vectors are mean-centered across keys so the
    shared spectral tilt cancels, and the best key must reach ``threshold`` AND beat the second-best
    distinct key by ``margin``. Entries explicitly marked ``confirmed: false`` are ignored; legacy entries
    without provenance are still used.
    """
    query = _unit_vector(fingerprint)
    if query is None:
        return None, -1.0, -1.0

    groups: dict[str, list[tuple[dict, np.ndarray]]] = {}
    for item in entries:
        if not isinstance(item, dict) or item.get("confirmed") is False:
            continue
        vec = _unit_vector(item.get("vector"))
        if vec is None or vec.size != query.size:
            continue
        key = item.get("key") or make_track_key(item.get("artist", ""), item.get("track", ""))
        if not key:
            continue
        groups.setdefault(key, []).append((item, vec))
    if len(groups) < max(2, min_keys):
        return None, -1.0, -1.0

    keys = list(groups)
    key_vecs = []
    for key in keys:
        mean_vec = _unit_vector(np.mean([v for _, v in groups[key]], axis=0))
        key_vecs.append(mean_vec if mean_vec is not None else groups[key][-1][1])
    mu = np.mean(np.stack(key_vecs, axis=0), axis=0)

    q_c = query - mu
    q_norm = float(np.linalg.norm(q_c))
    if q_norm <= 1e-8:
        return None, -1.0, -1.0
    q_c = q_c / q_norm

    scored: list[tuple[float, str]] = []
    for key, kv in zip(keys, key_vecs):
        c = kv - mu
        c_norm = float(np.linalg.norm(c))
        if c_norm <= 1e-8:
            continue
        scored.append((float(np.dot(q_c, c / c_norm)), key))
    if len(scored) < 2:
        return None, -1.0, -1.0

    scored.sort(key=lambda s: s[0], reverse=True)
    best_score, best_key = scored[0]
    second_score = scored[1][0]
    if best_score < threshold or (best_score - second_score) < margin:
        return None, best_score, second_score
    return groups[best_key][-1][0], best_score, second_score


def match_local_fingerprint(
    fingerprint: list[float],
    threshold: float = LOCAL_FP_SIMILARITY_THRESHOLD,
    log_fn=print,
    margin: float = LOCAL_FP_MARGIN,
) -> dict | None:
    if not fingerprint:
        return None
    with _FP_LOCK:
        entries = _load_fingerprint_entries()
    if not entries:
        return None

    best_entry, best_score, second_score = rank_local_fingerprint(fingerprint, entries, threshold, margin)
    if best_entry is None:
        return None

    artist = best_entry.get("artist", "")
    track = best_entry.get("track", "")
    log_fn(
        f"[LocalFP] Candidate '{artist} - {track}' (centered similarity {best_score:.3f}, "
        f"margin {best_score - second_score:.3f}); needs 2 consecutive hits."
    )
    return {
        "title": track,
        "artist": artist,
        "album": best_entry.get("album", ""),
        "cover": best_entry.get("cover", ""),
        "source": "local_fp",
        "release_id": best_entry.get("release_id"),
        "score": best_score,
    }

def format_pressing_display(raw_format: str) -> str:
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
    priority = {
        "MME": 0,
        "Windows WASAPI": 1,
        "Windows DirectSound": 2,
        "Windows WDM-KS": 9,
    }
    ranked = []
    for idx, dev in enumerate(devices):
        if dev.get("max_input_channels", 0) > 0:
            api_name = hostapis[dev["hostapi"]]["name"]
            prio = priority.get(api_name, 5)
            label = f"[{idx}] {dev['name']} ({api_name}, {dev['max_input_channels']}ch)"
            ranked.append((prio, idx, label))
    ranked.sort(key=lambda x: (x[0], x[1]))
    return [(idx, label) for _, idx, label in ranked]


def compute_audio_metrics(samples: np.ndarray) -> tuple[float, float, float]:
    """Return (rms_linear, rms_db, peak_db) on normalized [-1.0, 1.0] scale."""
    arr = np.asarray(samples, dtype=np.float32).reshape(-1)
    if arr.size == 0:
        return 0.0, -120.0, -120.0
    max_abs = float(np.max(np.abs(arr)))
    if max_abs > 1.5:
        arr = arr / 32768.0
        max_abs = float(np.max(np.abs(arr)))
    rms = float(np.sqrt(np.mean(np.square(arr))))
    rms_db = 20.0 * math.log10(rms) if rms > 1e-7 else -120.0
    peak_db = 20.0 * math.log10(max_abs) if max_abs > 1e-7 else -120.0
    return rms, rms_db, peak_db


def normalize_for_recognition(samples: np.ndarray, target_peak: float = 0.85) -> np.ndarray:
    """Peak-normalize mono float32 audio in [-1.0, 1.0] with a gain cap."""
    arr = np.asarray(samples, dtype=np.float32).reshape(-1)
    if arr.size == 0:
        return arr
    if float(np.max(np.abs(arr))) > 1.5:
        arr = arr / 32768.0
    peak = float(np.max(np.abs(arr)))
    if peak > 1e-6:
        gain = min(target_peak / peak, 12.0)
        arr = np.clip(arr * gain, -1.0, 1.0)
    return arr


_DISC_POSITION_RE = re.compile(r"^(?:CD|DISC)[\s\-]*(\d*)")
_SIDE_POSITION_RE = re.compile(r"^([A-Z]{1,3})(?=\d|$|[\s.\-/])")
_VINYL_DISC_COUNT_RE = re.compile(r"(\d+)\s*[\u00d7X]\s*(?:VINYL|LP)")


def _parse_explicit_side(pos_raw: str) -> str | None:
    """Return the side/disc label encoded in a Discogs position code, or None if it has none.

    CD/DISC is checked BEFORE the side-letter regex:
      `CD1-1`/`DISC 2` -> Disc N, `A1`/`A`/`A1a`/`A1.1` -> Side A, `AA1` -> Side AA.
    Blank, digits-only (`3`) and unrecognised codes return None.
    """
    pos = (pos_raw or "").strip().upper()
    if not pos:
        return None
    disc_m = _DISC_POSITION_RE.match(pos)
    if disc_m:
        return f"Disc {int(disc_m.group(1))}" if disc_m.group(1) else "Disc"
    side_m = _SIDE_POSITION_RE.match(pos)
    if side_m:
        return f"Side {side_m.group(1)}"
    return None


def _infer_side_label(pos_raw: str, index_zero_based: int, total_tracks: int, format_str: str = "",
                      previous_side: str | None = None) -> str:
    """Infer the side label for one track.

    1. Explicit position code (see `_parse_explicit_side`) always wins.
    2. Blank / digits-only position inherits `previous_side` when the caller has one
       (callers should only pass a side that came from an explicit position).
    3. Otherwise balanced fallback: 2 sides per vinyl disc, disc count from the `N×` prefix in
       `format_str` (none = 1). A single LP is never split into more than 2 sides.
    """
    explicit = _parse_explicit_side(pos_raw)
    if explicit:
        return explicit
    if previous_side:
        return previous_side

    disc_count = 1
    lp_match = _VINYL_DISC_COUNT_RE.search((format_str or "").upper())
    if lp_match:
        disc_count = max(1, int(lp_match.group(1)))

    total = max(1, total_tracks)
    sides_count = max(1, min(disc_count * 2, total, 26))
    idx = min(max(0, index_zero_based), total - 1)
    side_idx = min(sides_count - 1, (idx * sides_count) // total)
    return f"Side {chr(ord('A') + side_idx)}"


def fetch_release_tracks(release_id: int, headers: dict[str, str]) -> list[dict[str, str]] | None:
    """Fetch a release tracklist from Discogs.

    Returns a list of {"title", "norm", "position"} dicts, [] if the release is gone (404)
    or has no usable tracks, or None on a transient failure so the caller can retry later.
    Discogs `heading` rows are skipped; `index` parents are skipped when they have sub_tracks.
    Tracks whose normalized title is empty are kept (for the UI) with norm == "".
    """
    try:
        resp = requests.get(
            f"https://api.discogs.com/releases/{release_id}",
            headers=headers,
            timeout=15,
        )
        if resp.status_code == 404:
            return []
        if resp.status_code != 200:
            return None
        tracklist = resp.json().get("tracklist") or []
        tracks: list[dict[str, str]] = []
        for item in tracklist:
            item_type = (item.get("type_") or "track").strip().lower()
            if item_type == "heading":
                continue
            raw_title = (item.get("title") or "").strip()
            raw_pos = (item.get("position") or "").strip()
            sub_tracks = item.get("sub_tracks") or []

            if raw_title and not (item_type == "index" and sub_tracks):
                tracks.append({"title": raw_title, "norm": normalize(raw_title), "position": raw_pos})

            for sub_idx, sub in enumerate(sub_tracks, start=1):
                if (sub.get("type_") or "track").strip().lower() == "heading":
                    continue
                sub_raw = (sub.get("title") or "").strip()
                if not sub_raw:
                    continue
                sub_pos = (sub.get("position") or (f"{raw_pos}.{sub_idx}" if raw_pos else "")).strip()
                tracks.append({"title": sub_raw, "norm": normalize(sub_raw), "position": sub_pos})
        return tracks
    except Exception:
        return None


def _extract_track_entries(tracks_field: list, matchable_only: bool = False) -> list[dict[str, str]]:
    """Normalize cached track entries. Set matchable_only=True to drop entries with an empty norm."""
    entries: list[dict[str, str]] = []
    for t in tracks_field or []:
        if isinstance(t, dict):
            title = (t.get("title") or "").strip()
            norm = t.get("norm") or normalize(title)
            position = t.get("position") or ""
        elif isinstance(t, str):
            title = t.strip()
            norm = normalize(title)
            position = ""
        else:
            continue
        if not title:
            continue
        if matchable_only and not norm:
            continue
        entries.append({"title": title, "norm": norm, "position": position})
    return entries


def _has_current_tracks(release: dict) -> bool:
    return release.get("tracks_schema") == TRACKS_SCHEMA_VERSION and isinstance(release.get("tracks"), list)


def sync_discogs_collection(force: bool = False, log_fn=print, progress_fn=None) -> list[dict]:
    existing_by_id: dict[int, dict] = {}
    cached_data: list[dict] = []
    if CACHE_FILE.exists():
        try:
            with CACHE_FILE.open("r", encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, list):
                cached_data = [item for item in loaded if isinstance(item, dict)]
            for item in cached_data:
                if isinstance(item.get("id"), int):
                    existing_by_id[item["id"]] = item
            stale_count = sum(1 for item in cached_data if not _has_current_tracks(item))
            age_hours = (time.time() - CACHE_FILE.stat().st_mtime) / 3600
            if not force and age_hours < 24 and cached_data and stale_count == 0:
                log_fn(f"[Discogs] Loaded {len(cached_data)} cached releases.")
                if progress_fn:
                    progress_fn(0, 0, "")
                return cached_data
            if stale_count:
                log_fn(f"[Discogs] {stale_count} cached releases need a tracklist refresh (schema v{TRACKS_SCHEMA_VERSION}).")
        except Exception:
            existing_by_id = {}
            cached_data = []

    if not DISCOGS_TOKEN or not DISCOGS_USERNAME:
        log_fn("[Discogs] Open Settings to enter your Discogs username & token.")
        if progress_fn:
            progress_fn(0, 0, "")
        return cached_data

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
            prev_current = _has_current_tracks(prev)
            # Current-schema tracklists are reused as-is; stale ones are kept only as a fallback
            # (unstamped) in case the refetch below fails, and are refetched on every sync until stamped.
            tracks = _extract_track_entries(prev.get("tracks")) if prev_current else None
            stale_fallback = [] if prev_current else _extract_track_entries(prev.get("tracks"))

            release_entry = {
                "id": rel_id,
                "title": info.get("title", ""),
                "artist": artists,
                "norm_title": normalize(info.get("title", "")),
                "norm_artist": normalize(artists),
                "year": info.get("year"),
                "format_str": " • ".join(formats_list) or "Vinyl",
                "cover_image": info.get("cover_image", ""),
                "tracks": tracks,
                "_stale_tracks": stale_fallback,
            }
            if prev_current:
                release_entry["tracks_schema"] = TRACKS_SCHEMA_VERSION
            releases.append(release_entry)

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
    failed_fetches = 0
    if total_missing > 0:
        log_fn(f"[Discogs] Indexing tracklists for {total_missing} releases (one-time)...")
        if progress_fn:
            progress_fn(0, total_missing, f"Indexing tracklists: 0 / {total_missing} releases...")
        for idx, rel in enumerate(missing_tracklists, start=1):
            fetched = fetch_release_tracks(rel["id"], headers)
            if fetched is None:
                failed_fetches += 1  # Transient failure: keep stale tracks, leave unstamped so it retries next sync.
            else:
                rel["tracks"] = fetched
                rel["tracks_schema"] = TRACKS_SCHEMA_VERSION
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
        stale_tracks = rel.pop("_stale_tracks", [])
        if rel["tracks"] is None:
            rel["tracks"] = stale_tracks
            if not isinstance(rel["id"], int):
                rel["tracks_schema"] = TRACKS_SCHEMA_VERSION  # Nothing to fetch; don't re-sync on every launch.

    tmp_cache = CACHE_FILE.with_suffix(".json.tmp")
    with tmp_cache.open("w", encoding="utf-8") as f:
        json.dump(releases, f, indent=2, ensure_ascii=False)
    os.replace(tmp_cache, CACHE_FILE)

    if progress_fn:
        progress_fn(0, 0, "")
    if failed_fetches:
        log_fn(f"[Discogs] {failed_fetches} tracklist fetches failed; they will be retried on the next sync.")
    log_fn(f"[Discogs] Cached {len(releases)} releases with tracklists.")
    return releases


MIN_LOOSE_TRACK_MATCH_CHARS = 3


def _track_title_matches(n_track: str, n_entry: str) -> bool:
    """Equal titles, or one title contained in the other on WORD boundaries (not raw substrings)."""
    if not n_track or not n_entry:
        return False
    if n_track == n_entry:
        return True
    shorter, longer = sorted((n_track, n_entry), key=len)
    if len(shorter) < MIN_LOOSE_TRACK_MATCH_CHARS:
        return False
    return f" {shorter} " in f" {longer} "


def _find_matched_track(n_track: str, entries: list[dict[str, str]]) -> str:
    """Original title of the best track entry: an exact normalized match beats a loose one."""
    if not n_track:
        return ""
    for entry in entries:
        if entry["norm"] == n_track:
            return entry["title"]
    for entry in entries:
        if _track_title_matches(n_track, entry["norm"]):
            return entry["title"]
    return ""


def match_collection(
    artist: str,
    album: str,
    track: str,
    collection: list[dict],
    prefer_release_id: int | str | None = None,
) -> dict | None:
    """Match a detection against the cached collection.

    ``prefer_release_id`` is the active (locked) release: when it is among the candidates it wins over
    other candidates, and an exact track-title hit inside it beats an album match to another release.
    """
    if not collection:
        return None

    n_album = normalize(album)
    n_track = normalize(track)

    artist_releases = [r for r in collection if artists_match(artist, r.get("artist", ""))]
    if not artist_releases:
        return None

    def is_preferred(r: dict) -> bool:
        return prefer_release_id is not None and str(r.get("id")) == str(prefer_release_id)

    def track_entries(r: dict) -> list[dict[str, str]]:
        return _extract_track_entries(r.get("tracks", []), matchable_only=True)

    matches: list[dict] = []

    if n_album:
        matches = [
            r
            for r in artist_releases
            if r["norm_title"]
            and (n_album == r["norm_title"] or n_album in r["norm_title"] or r["norm_title"] in n_album)
        ]

    # Lock bias: the active release owns an exact-titled track, so keep the match there even if the
    # recognized album name points somewhere else (single/reissue/sample-heavy attribution).
    if n_track and not any(is_preferred(r) for r in matches):
        locked = [r for r in artist_releases if is_preferred(r)]
        if locked and any(e["norm"] == n_track for e in track_entries(locked[0])):
            matches = locked

    if not matches and n_track:
        matches = [
            r
            for r in artist_releases
            if any(_track_title_matches(n_track, entry["norm"]) for entry in track_entries(r))
        ]

    if matches:
        matches = sorted(matches, key=lambda r: 0 if is_preferred(r) else 1)  # Stable: keeps collection order.
        match = matches[0].copy()
        match["clean_format_str"] = format_pressing_display(match["format_str"])
        # "Copies owned" = other releases with the SAME album title, never loose track/album look-alikes.
        copies = [r for r in matches if r.get("norm_title") == match.get("norm_title")]
        if len(copies) > 1:
            match["clean_format_str"] += f" ({len(copies)} copies owned)"

        match["matched_track"] = _find_matched_track(n_track, track_entries(match))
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


def load_missing_records() -> list[dict]:
    """Read missing_from_discogs.json. A missing or corrupt file reads as an empty list."""
    if not MISSING_FILE.exists():
        return []
    try:
        with MISSING_FILE.open("r", encoding="utf-8") as f:
            loaded = json.load(f)
    except Exception:
        return []
    return [e for e in loaded if isinstance(e, dict)] if isinstance(loaded, list) else []


def remove_missing_records(keys_to_remove: set[str]) -> int:
    """Delete entries whose ``key`` is in ``keys_to_remove`` and rewrite the file atomically.

    The file is re-read first, so entries logged by the listen loop while the window was open are kept.
    Entries without a ``key`` cannot be targeted and are never removed. Returns the number removed.
    """
    if not keys_to_remove:
        return 0
    entries = load_missing_records()
    kept = [e for e in entries if e.get("key") not in keys_to_remove]
    removed = len(entries) - len(kept)
    if removed == 0:
        return 0
    tmp_path = MISSING_FILE.with_suffix(".json.tmp")
    with tmp_path.open("w", encoding="utf-8") as f:
        json.dump(kept, f, indent=2, ensure_ascii=False)
    os.replace(tmp_path, MISSING_FILE)
    return removed


DISCOGS_RELEASE_URL_TEMPLATE = "https://www.discogs.com/release/{release_id}"
_RPC_UPDATE_PARAMS = frozenset(inspect.signature(AioPresence.update).parameters)


def discogs_release_url(release_id) -> str | None:
    """Discogs release page for a positive numeric release id, or None when the id is unusable."""
    if release_id is None or isinstance(release_id, bool):
        return None
    try:
        rid = int(str(release_id).strip())
    except (TypeError, ValueError):
        return None
    if rid <= 0:
        return None
    return DISCOGS_RELEASE_URL_TEMPLATE.format(release_id=rid)


def build_discord_activity(
    server_line: str,
    state_text: str,
    album_display: str,
    start_ts: int,
    art_url: str = "",
    release_url: str | None = None,
) -> dict:
    """Pure payload builder: keyword arguments for ``AioPresence.update()``.

    ``buttons`` (View on Discogs) is added only when a Discogs release URL exists. ``details_url`` is added
    only when the installed pypresence supports it, so older versions never receive an unknown keyword.
    """
    kwargs: dict = {
        "activity_type": ActivityType.LISTENING,
        "status_display_type": StatusDisplayType.DETAILS,
        "details": server_line[:128],
        "state": state_text[:128],
        "large_text": album_display[:128],
        "start": start_ts,
    }
    if art_url:
        kwargs["large_image"] = art_url
    if release_url:
        if "buttons" in _RPC_UPDATE_PARAMS:
            kwargs["buttons"] = [{"label": "View on Discogs", "url": release_url}]
        if "details_url" in _RPC_UPDATE_PARAMS:
            kwargs["details_url"] = release_url
    return kwargs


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


def record_audio_snippet(
    device_index: int | None,
    seconds: int = 12,
    sample_rate: int = 44100,
    log_fn=print,
) -> tuple[str | None, list[float], float, float]:
    """Record a snippet, measure signal levels, extract local fingerprint, and write a 16-bit WAV."""
    recording = sd.rec(
        int(seconds * sample_rate),
        samplerate=sample_rate,
        channels=1,
        dtype="float32",
        device=device_index,
    )
    sd.wait()

    rms, rms_db, peak_db = compute_audio_metrics(recording)
    if rms < SILENCE_RMS_THRESHOLD:
        log_fn(f"[Audio] Too quiet / silent (RMS {rms_db:.1f} dB, peak {peak_db:.1f} dB) — skipping lookup.")
        return None, [], rms_db, peak_db

    normalized = normalize_for_recognition(recording, target_peak=0.85)
    fingerprint = extract_spectral_fingerprint(normalized, sample_rate=sample_rate)
    pcm16 = (normalized * 32767.0).astype(np.int16)

    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".wav")
    write_wav(tmp.name, sample_rate, pcm16)
    tmp.close()
    log_fn(f"[Audio] Captured {seconds}s snippet (RMS {rms_db:.1f} dB, peak {peak_db:.1f} dB).")
    return tmp.name, fingerprint, rms_db, peak_db


async def identify_track(shazam: Shazam, wav_path: str, log_fn=print) -> dict | None:
    try:
        out = await shazam.recognize(wav_path)
        track = out.get("track")
        if not track:
            log_fn("[Recognize] No match found.")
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
        return {"title": title, "artist": artist, "album": album, "cover": cover, "source": "shazam"}
    except Exception as e:
        log_fn(f"[Recognize] Error: {e}")
        return None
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
        "Ensure Discord and VinylSpin run at the same privilege level."
    )


class VinylScrobblerGUI:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("VinylSpin — Discogs, ListenBrainz, Last.fm & Discord RPC")
        self.root.geometry("1040x760")
        self.root.minsize(960, 680)

        self.stop_event = threading.Event()
        self.wake_event = threading.Event()
        self.worker_thread: threading.Thread | None = None
        self.sync_in_progress = False
        self.collection: list[dict] = []
        self.device_map: dict[str, int] = {}
        self.active_match: dict | None = None
        self.active_album_tracks: list[str] = []
        self.tracklist_expanded = False
        self.latest_fingerprint: list[float] = []
        self.latest_fingerprint_ts: float = 0.0
        self.session = SessionState(2 * (LISTEN_INTERVAL_SEC + RECORD_SECONDS))
        self._rpc_queue: list[dict] = []
        self._rpc_queue_lock = threading.Lock()
        self.skin: Skin = SKINS[DEFAULT_SKIN]
        self.skin_var = tk.StringVar(value=DEFAULT_SKIN)
        self._art_photo = None  # Keeps the Tk image alive (Tk drops images without a reference).

        self._apply_dark_theme()
        self._build_ui()
        self._refresh_devices()
        self._check_scrobble_config()
        self._initial_sync()

    def _apply_dark_theme(self) -> None:
        """Skin-driven palette on the stdlib 'clam' ttk theme. Colours come from the active vinyl_widgets Skin."""
        s = self.skin
        DARK_BG, DARK_CARD, DARK_INPUT, DARK_BTN = s.bg, s.surface, s.surface, s.surface_hi
        DARK_BTN_HOVER, DARK_BORDER, DARK_TEXT, DARK_MUTED = s.surface_hi, s.border, s.text, s.muted
        DARK_ACCENT, DARK_ACCENT_HOVER = s.accent, s.accent_2
        DARK_DANGER, DARK_DANGER_HOVER = s.danger, s.danger
        self.root.configure(bg=DARK_BG)
        style = ttk.Style(self.root)
        style.theme_use("clam")

        style.configure(".", background=DARK_BG, foreground=DARK_TEXT, font=("Segoe UI", 9))
        style.configure("TFrame", background=DARK_BG)
        style.configure("Bar.TFrame", background=DARK_BG)
        style.configure("Card.TFrame", background=DARK_CARD)
        style.configure("TLabel", background=DARK_BG, foreground=DARK_TEXT)
        style.configure("Card.TLabel", background=DARK_CARD, foreground=DARK_TEXT)
        style.configure("Muted.TLabel", background=DARK_CARD, foreground=DARK_MUTED, font=("Segoe UI", 8))
        style.configure("Badge.TLabel", background=DARK_BG, foreground=DARK_ACCENT, font=("Segoe UI", 10, "bold"))
        style.configure("Side.TLabel", background=DARK_CARD, foreground=DARK_ACCENT, font=("Segoe UI", 8, "bold"))
        style.configure("Title.TLabel", background=DARK_CARD, foreground=DARK_TEXT, font=("Segoe UI", 12, "bold"))

        style.configure("Card.TLabelframe", background=DARK_CARD, bordercolor=DARK_BORDER, relief="flat")
        style.configure(
            "Card.TLabelframe.Label", background=DARK_CARD, foreground=DARK_MUTED, font=("Segoe UI", 9, "bold")
        )

        style.configure(
            "TButton", background=DARK_BTN, foreground=DARK_TEXT, borderwidth=0, focusthickness=0,
            font=("Segoe UI", 9), padding=(12, 6),
        )
        style.map(
            "TButton",
            background=[("active", DARK_BTN_HOVER), ("disabled", DARK_INPUT)],
            foreground=[("disabled", "#666666")],
        )
        style.configure(
            "Accent.TButton", background=DARK_ACCENT, foreground="#000000", font=("Segoe UI", 9, "bold"),
            padding=(12, 6),
        )
        style.map(
            "Accent.TButton",
            background=[("active", DARK_ACCENT_HOVER), ("disabled", DARK_INPUT)],
            foreground=[("disabled", "#666666")],
        )
        style.configure("Danger.TButton", background=DARK_DANGER, foreground="#FFFFFF", padding=(12, 6))
        style.map("Danger.TButton", background=[("active", DARK_DANGER_HOVER), ("disabled", DARK_INPUT)])
        style.configure(
            "Track.TButton", background=DARK_INPUT, foreground=DARK_TEXT, font=("Segoe UI", 8), padding=(8, 4)
        )
        style.map(
            "Track.TButton",
            background=[("active", DARK_ACCENT), ("disabled", DARK_INPUT)],
            foreground=[("active", "#000000")],
        )

        style.configure(
            "TEntry", fieldbackground=DARK_INPUT, foreground=DARK_TEXT, insertcolor=DARK_TEXT, bordercolor=DARK_BORDER
        )
        style.configure(
            "TCombobox", fieldbackground=DARK_INPUT, foreground=DARK_TEXT, background=DARK_BTN,
            arrowcolor=DARK_TEXT, bordercolor=DARK_BORDER,
        )
        style.map(
            "TCombobox", fieldbackground=[("readonly", DARK_INPUT)], foreground=[("readonly", DARK_TEXT)]
        )
        self.root.option_add("*TCombobox*Listbox.background", DARK_INPUT)
        self.root.option_add("*TCombobox*Listbox.foreground", DARK_TEXT)
        self.root.option_add("*TCombobox*Listbox.selectBackground", DARK_ACCENT)

        style.configure("Horizontal.TProgressbar", background=DARK_ACCENT, troughcolor=DARK_INPUT, borderwidth=0)
        style.configure(
            "Vertical.TScrollbar", background=DARK_BTN, troughcolor=DARK_CARD, bordercolor=DARK_CARD,
            arrowcolor=DARK_MUTED,
        )
        style.map("Vertical.TScrollbar", background=[("active", DARK_BTN_HOVER)])

        style.configure(
            "Treeview", background=DARK_INPUT, fieldbackground=DARK_INPUT, foreground=DARK_TEXT, rowheight=24,
            bordercolor=DARK_BORDER,
        )
        style.configure(
            "Treeview.Heading", background=DARK_BTN, foreground=DARK_TEXT, relief="flat", font=("Segoe UI", 9, "bold")
        )
        style.map("Treeview", background=[("selected", DARK_ACCENT)], foreground=[("selected", "#000000")])
        style.map("Treeview.Heading", background=[("active", DARK_BTN_HOVER)])

    def _build_ui(self) -> None:
        pad = {"padx": 12, "pady": 6}

        # ---- Top toolbar: transport + utilities, skin picker, and live status badge ----
        top_frame = ttk.Frame(self.root, style="Bar.TFrame")
        top_frame.pack(fill="x", padx=12, pady=(10, 4))

        self.start_btn = ttk.Button(
            top_frame, text="▶ Start", style="Accent.TButton", command=self.start_listening
        )
        self.start_btn.pack(side="left", padx=(0, 6))

        self.stop_btn = ttk.Button(top_frame, text="■ Stop", style="Danger.TButton", command=self.stop_listening,
                                   state="disabled")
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

        self.status_badge = PillBadge(top_frame, "IDLE", self.skin, tone="muted")
        self.status_badge.pack(side="right", padx=(0, 12))

        # ---- Audio input card: device picker + live level meter ----
        audio_row = ttk.Frame(self.root, style="Bar.TFrame")
        audio_row.pack(fill="x", padx=12, pady=6)

        audio_frame = ttk.LabelFrame(audio_row, text="Audio Input (Mic / Line-In)", style="Card.TLabelframe")
        audio_frame.pack(side="left", fill="both", expand=True, padx=(0, 6))

        self.device_combo = ttk.Combobox(audio_frame, state="readonly")
        self.device_combo.pack(side="left", fill="x", expand=True, padx=(8, 6), pady=8)
        self.device_combo.bind("<<ComboboxSelected>>", self._on_device_selected)

        refresh_btn = ttk.Button(audio_frame, text="Refresh", command=self._refresh_devices)
        refresh_btn.pack(side="right", padx=(0, 8), pady=8)

        meter_frame = ttk.LabelFrame(audio_row, text="Signal", style="Card.TLabelframe")
        meter_frame.pack(side="left", fill="both", expand=True, padx=(6, 0))
        self.meter = WaveformMeter(meter_frame, self.skin, height=52)
        self.meter.pack(fill="both", expand=True, padx=8, pady=6)

        # ---- Hero card: art + record on the left, Now Spinning on the right ----
        now_frame = ttk.Frame(self.root, style="Bar.TFrame")
        now_frame.pack(fill="x", padx=12, pady=6)

        art_card = ttk.Frame(now_frame, style="Card.TFrame", padding=12)
        art_card.pack(side="left", padx=(0, 6))
        self.art_label = tk.Label(art_card, bg=self.skin.surface, bd=0)
        self.art_label.pack()
        self.vinyl = SpinningVinyl(art_card, size=220, skin=self.skin)
        self.vinyl.pack(pady=(6, 0))
        self.discogs_link_var = tk.StringVar(value="")
        self.discogs_link_label = tk.Label(
            art_card, textvariable=self.discogs_link_var, bg=self.skin.surface, fg=self.skin.accent_2, bd=0,
            cursor="hand2", font=("Segoe UI", 8, "underline"),
        )
        self.discogs_link_label.pack(pady=(4, 0))
        self.discogs_link_label.bind("<Button-1>", lambda _e: self._open_discogs_link())
        self._discogs_url: str | None = None

        now_card = ttk.LabelFrame(now_frame, text="Now Spinning", style="Card.TLabelframe", padding=16)
        now_card.pack(side="left", fill="both", expand=True, padx=(6, 0))

        self.track_var = tk.StringVar(value="Nothing detected yet")
        self.pressing_var = tk.StringVar(value="Waiting for audio input...")
        self.discogs_var = tk.StringVar(value=f"Collection: {DISCOGS_USERNAME or 'Not set'}")

        ttk.Label(now_card, textvariable=self.track_var, style="Title.TLabel").pack(anchor="w", pady=(4, 2))
        ttk.Label(now_card, textvariable=self.pressing_var, style="Card.TLabel").pack(anchor="w", pady=1)
        ttk.Label(now_card, textvariable=self.discogs_var, style="Muted.TLabel").pack(anchor="w", pady=(1, 8))

        pill_row = ttk.Frame(now_card, style="Card.TFrame")
        pill_row.pack(anchor="w", pady=(4, 0))
        self.pill_lastfm = PillBadge(pill_row, "Last.fm: Off", self.skin, tone="muted")
        self.pill_lastfm.pack(side="left", padx=(0, 6))
        self.pill_listenbrainz = PillBadge(pill_row, "ListenBrainz: Off", self.skin, tone="muted")
        self.pill_listenbrainz.pack(side="left", padx=(0, 6))
        self.pill_discord = PillBadge(pill_row, "Discord RPC: Off", self.skin, tone="muted")
        self.pill_discord.pack(side="left")

        self.tracklist_frame = ttk.Frame(now_frame, style="Card.TFrame")

        tracklist_header = ttk.Frame(self.tracklist_frame, style="Card.TFrame")
        tracklist_header.pack(fill="x", pady=(2, 2))

        self.tracklist_toggle_btn = ttk.Button(
            tracklist_header,
            text="Show LP Tracklist",
            command=self._toggle_lp_tracklist,
        )
        self.tracklist_toggle_btn.pack(side="left")

        ttk.Label(
            tracklist_header,
            text="Click any track to scrobble & update Discord",
            style="Muted.TLabel",
        ).pack(side="left", padx=(8, 0))

        self.tracklist_buttons_box = ttk.Frame(self.tracklist_frame, style="Card.TFrame")

        self.sync_progress_frame = ttk.Frame(now_frame, style="Card.TFrame")
        self.sync_progress_var = tk.StringVar(value="")
        ttk.Label(self.sync_progress_frame, textvariable=self.sync_progress_var, style="Muted.TLabel").pack(
            anchor="w", pady=(0, 2)
        )
        self.sync_progressbar = ttk.Progressbar(self.sync_progress_frame, mode="determinate")
        self.sync_progressbar.pack(fill="x")

        # ---- Bottom status bar: one-line latest message; [Expand Log] reveals the full activity log ----
        self.status_bar = tk.Frame(self.root, bg=self.skin.surface)
        self.status_bar.pack(side="bottom", fill="x")
        self.log_toggle_btn = ttk.Button(
            self.status_bar, text="Expand Log ▲", command=self._toggle_log
        )
        self.log_toggle_btn.pack(side="right", padx=8, pady=4)
        skin_box = tk.Frame(self.status_bar, bg=self.skin.surface)
        skin_box.pack(side="right", padx=(0, 6), pady=4)
        ttk.Label(skin_box, text="Skin", style="Muted.TLabel").pack(side="left", padx=(0, 6))
        self.skin_combo = ttk.Combobox(
            skin_box, state="readonly", width=16, values=list(SKINS), textvariable=self.skin_var
        )
        self.skin_combo.pack(side="left")
        self.skin_combo.bind("<<ComboboxSelected>>", self._on_skin_selected)
        self.status_line_var = tk.StringVar(value="Ready.")
        ttk.Label(self.status_bar, textvariable=self.status_line_var, style="Muted.TLabel").pack(
            side="left", fill="x", expand=True, padx=12, pady=4
        )

        self.log_frame = ttk.Frame(self.root, style="Card.TFrame")
        self.log_expanded = False
        self.log_box = scrolledtext.ScrolledText(
            self.log_frame,
            height=11,
            state="disabled",
            font=("Consolas", 9),
            bg=self.skin.log_bg,
            fg=self.skin.log_fg,
            insertbackground=self.skin.log_fg,
            selectbackground=self.skin.accent,
            relief="flat",
            borderwidth=0,
            padx=8,
            pady=6,
        )
        self.log_box.pack(fill="both", expand=True, padx=10, pady=8)

        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

    def _toggle_log(self) -> None:
        self.log_expanded = not self.log_expanded
        if self.log_expanded:
            self.log_frame.pack(side="bottom", fill="both", expand=True, before=self.status_bar, padx=12)
            self.log_toggle_btn.configure(text="Collapse Log ▼")
        else:
            self.log_frame.pack_forget()
            self.log_toggle_btn.configure(text="Expand Log ▲")

    def _set_status(self, text: str, tone: str) -> None:
        """Update the top-right status pill and the bottom one-line status bar (UI thread only)."""
        self.status_badge.set_state(text, tone)

    def _on_skin_selected(self, _event=None) -> None:
        name = self.skin_var.get()
        if name in SKINS:
            self._apply_skin(SKINS[name])
            self.log(f"[Skin] Switched to {name}.")

    def _apply_skin(self, skin: Skin) -> None:
        """Re-theme every widget that stores colours. Recognition state is untouched."""
        self.skin = skin
        self._apply_dark_theme()
        self.root.configure(bg=skin.bg)
        self.vinyl.set_skin(skin)
        self.meter.set_skin(skin)
        self.status_badge.set_skin(skin)
        for pill in (self.pill_lastfm, self.pill_listenbrainz, self.pill_discord):
            pill.set_skin(skin)
        self.art_label.configure(bg=skin.surface)
        self.discogs_link_label.configure(bg=skin.surface, fg=skin.accent_2)
        self.log_box.configure(bg=skin.log_bg, fg=skin.log_fg, insertbackground=skin.log_fg)

    def _set_pills(self, lastfm: tuple[str, str], listenbrainz: tuple[str, str], discord: tuple[str, str]) -> None:
        """Each argument is (text, tone) for one service pill."""
        self.pill_lastfm.set_state(*lastfm)
        self.pill_listenbrainz.set_state(*listenbrainz)
        self.pill_discord.set_state(*discord)

    def _set_art(self, url: str) -> None:
        """Show album art: fetch in a background thread, then render rounded on the UI thread (needs Pillow)."""
        size = 150
        if not url:
            self.art_label.configure(image="")
            self._art_photo = None
            return

        def _fetch_and_show() -> None:
            data = None
            try:
                resp = requests.get(url, timeout=10)
                if resp.status_code == 200:
                    data = resp.content
            except Exception:  # noqa: BLE001
                data = None

            def _apply() -> None:
                photo = load_art_photo(data, size, self.skin.surface)
                if photo is None:  # Pillow missing: keep the record placeholder, do not crash.
                    self.art_label.configure(image="")
                    self._art_photo = None
                    return
                self._art_photo = photo
                self.art_label.configure(image=photo)

            self.root.after(0, _apply)

        threading.Thread(target=_fetch_and_show, daemon=True).start()

    def _open_discogs_link(self) -> None:
        if self._discogs_url:
            webbrowser.open(self._discogs_url)

    def _set_discogs_link(self, release_id) -> None:
        """Show a clickable 'View release on Discogs' line for the active release (UI thread only)."""
        self._discogs_url = discogs_release_url(release_id)
        self.discogs_link_var.set(f"↗ View release on Discogs (#{release_id})" if self._discogs_url else "")

    def _queue_rpc_update(self, rpc_kwargs: dict) -> None:
        with self._rpc_queue_lock:
            self._rpc_queue.append(rpc_kwargs)

    def _toggle_lp_tracklist(self) -> None:
        self.tracklist_expanded = not self.tracklist_expanded
        total_btns = len(self.active_album_tracks)
        if self.tracklist_expanded and total_btns > 0:
            self.tracklist_buttons_box.pack(fill="x", pady=(4, 0))
            self.tracklist_toggle_btn.configure(text=f"Hide LP Tracklist ({total_btns})")
        else:
            self.tracklist_buttons_box.pack_forget()
            self.tracklist_toggle_btn.configure(text=f"Show LP Tracklist ({total_btns})")

    def set_active_album_tracklist(self, match: dict | None) -> None:
        self.active_match = match

        def _apply():
            for child in self.tracklist_buttons_box.winfo_children():
                child.destroy()

            raw_tracks = _extract_track_entries((match or {}).get("tracks") or [])
            if not raw_tracks or not match:
                self.active_album_tracks = []
                self.tracklist_expanded = False
                self.tracklist_buttons_box.pack_forget()
                self.tracklist_frame.pack_forget()
                return

            if not self.tracklist_frame.winfo_ismapped():
                self.tracklist_frame.pack(fill="x", padx=10, pady=(2, 8))

            fmt_str = match.get("format_str", "")
            grouped: dict[str, list[tuple[str, str]]] = {}
            total_t = len(raw_tracks)
            previous_side: str | None = None
            for idx, entry in enumerate(raw_tracks):
                title = entry["title"].strip()
                if not title:
                    continue
                side_label = _infer_side_label(entry.get("position", ""), idx, total_t, fmt_str, previous_side)
                if _parse_explicit_side(entry.get("position", "")):
                    previous_side = side_label  # Only explicit positions seed inheritance for blank/digits-only rows.
                pos_label = entry.get("position", "").strip() or str(idx + 1)
                grouped.setdefault(side_label, []).append((pos_label, title))

            self.active_album_tracks = [
                title for side_items in grouped.values() for _, title in side_items
            ]

            max_cols = 3
            row_cursor = 0
            for side_label, side_items in grouped.items():
                ttk.Label(
                    self.tracklist_buttons_box,
                    text=side_label,
                    style="Side.TLabel",
                ).grid(row=row_cursor, column=0, columnspan=max_cols, sticky="w", pady=(4, 1))
                row_cursor += 1

                for i, (pos_label, title) in enumerate(side_items):
                    r = row_cursor + (i // max_cols)
                    c = i % max_cols
                    btn_text = f"{pos_label}. {title[:26]}"
                    btn = ttk.Button(
                        self.tracklist_buttons_box,
                        text=btn_text,
                        style="Track.TButton",
                        command=lambda trk=title, m=match, sd_lbl=side_label: self.manual_scrobble_from_album(
                            m, trk, sd_lbl
                        ),
                    )
                    btn.grid(row=r, column=c, sticky="ew", padx=(0, 4), pady=2)

                row_cursor += (len(side_items) + max_cols - 1) // max_cols

            for col in range(max_cols):
                self.tracklist_buttons_box.columnconfigure(col, weight=1)

            count = len(self.active_album_tracks)
            if self.tracklist_expanded:
                self.tracklist_buttons_box.pack(fill="x", pady=(4, 0))
                self.tracklist_toggle_btn.configure(text=f"Hide LP Tracklist ({count})")
            else:
                self.tracklist_buttons_box.pack_forget()
                self.tracklist_toggle_btn.configure(text=f"Show LP Tracklist ({count})")

        self.root.after(0, _apply)

    def manual_scrobble_from_album(self, match: dict, track_title: str, side_label: str = "") -> None:
        artist = match.get("artist", "").strip()
        album_display = match.get("title", "").strip() or track_title
        pressing_info = match.get("clean_format_str") or format_pressing_display(match.get("format_str", "Vinyl"))
        cover_url = match.get("cover_image", "")
        if not artist or not track_title:
            return

        now = time.time()
        ts_int = int(now)
        track_key = make_track_key(artist, track_title)
        self.session.confirm_manual(track_key, artist, match.get("id"))  # A click is a confirmation and sets the lock.
        server_line = f"{artist} - {track_title} - Vinyl"
        side_tag = f" • {side_label}" if side_label else ""

        self.track_var.set(server_line)
        self.pressing_var.set(f"{pressing_info}{side_tag}")
        self.discogs_var.set(f"{album_display} • In Discogs Collection (Manual Track)")
        self.log(f"[Manual LP] Selected '{server_line}' from '{album_display}'{side_tag}.")

        release_id = match.get("id")
        rpc_kwargs = build_discord_activity(
            server_line,
            f"{pressing_info}{side_tag}",
            album_display,
            ts_int,
            cover_url,
            discogs_release_url(release_id),
        )
        self._queue_rpc_update(rpc_kwargs)

        fp_copy = fresh_manual_fingerprint(self.latest_fingerprint, self.latest_fingerprint_ts, now)

        def _send():
            if fp_copy:
                save_local_fingerprint(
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

            in_cooldown, remaining = is_in_cooldown(track_key, SCROBBLE_COOLDOWN_SEC, now)
            if in_cooldown:
                self.log(
                    f"[Cooldown] Skipping duplicate scrobble for '{artist} - {track_title}' ({remaining}s left)."
                )
                return
            lastfm_enabled = bool(LASTFM_API_KEY and LASTFM_API_SECRET and LASTFM_SESSION_KEY)
            if lastfm_enabled:
                scrobble_lastfm(artist, track_title, album_display, ts_int, log_fn=self.log)
            submitted_lb = submit_listenbrainz(artist, track_title, album_display, log_fn=self.log)
            if submitted_lb or lastfm_enabled:
                record_scrobble_timestamp(track_key, now)

        threading.Thread(target=_send, daemon=True).start()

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

    def _refresh_service_pills(self, discord_state: tuple[str, str] | None = None) -> None:
        """Pills reflect configuration; discord_state overrides the Discord pill once RPC connects or fails."""
        lastfm_on = bool(LASTFM_API_KEY and LASTFM_API_SECRET and LASTFM_SESSION_KEY)
        self.pill_lastfm.set_state(
            "Last.fm: Scrobbling ✓" if lastfm_on else "Last.fm: Off", "success" if lastfm_on else "muted"
        )
        lb_on = bool(LISTENBRAINZ_TOKEN)
        self.pill_listenbrainz.set_state(
            "ListenBrainz: Scrobbling ✓" if lb_on else "ListenBrainz: Off", "success" if lb_on else "muted"
        )
        if discord_state is not None:
            self.pill_discord.set_state(*discord_state)

    def _check_scrobble_config(self) -> None:
        self._refresh_service_pills()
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
        win.title("VinylSpin Settings")
        win.geometry("610x505")
        win.resizable(False, False)
        win.transient(self.root)
        win.grab_set()
        win.configure(bg=DARK_BG)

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
            ("Sample Length (sec):", "RECORD_SECONDS", str(RECORD_SECONDS), False),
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
                if key in ("RECORD_SECONDS", "LISTEN_INTERVAL_SEC", "SCROBBLE_COOLDOWN_SEC"):
                    if not val.isdigit() or int(val) <= 0:
                        messagebox.showerror("Invalid Value", f"{key} must be a positive whole number.", parent=win)
                        return
                set_key(str(ENV_PATH), key, val)

            reload_config()
            self.discogs_var.set(f"Discogs ({DISCOGS_USERNAME or 'Not set'}): {len(self.collection)} releases")
            self.log(f"[Settings] Saved configuration (sample length: {RECORD_SECONDS}s).")
            self._check_scrobble_config()
            win.destroy()

        btn_row = ttk.Frame(frame)
        btn_row.grid(row=len(fields) + 1, column=0, columnspan=2, sticky="e", pady=(14, 0))
        ttk.Button(btn_row, text="Cancel", command=win.destroy).pack(side="right", padx=(6, 0))
        ttk.Button(btn_row, text="Save Settings", style="Accent.TButton", command=_save).pack(side="right")

    def log(self, message: str) -> None:
        def _append():
            ts = datetime.now().strftime("%H:%M:%S")
            self.log_box.configure(state="normal")
            self.log_box.insert("end", f"[{ts}] {message}\n")
            self.log_box.see("end")
            self.log_box.configure(state="disabled")
            self.status_line_var.set(f"[{ts}] {message}"[:160])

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
        selected = None

        if saved_idx.isdigit():
            target = int(saved_idx)
            for label, idx in self.device_map.items():
                if idx == target:
                    selected = label
                    break

        if not selected and items:
            selected = items[0][1]
            self.device_map[selected] = items[0][0]
            os.environ["AUDIO_DEVICE_INDEX"] = str(items[0][0])
            set_key(str(ENV_PATH), "AUDIO_DEVICE_INDEX", str(items[0][0]))

        self.device_combo.set(selected or "Default Input (System)")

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
        """Missing Records manager: multi-select, delete with confirmation, atomic save via remove_missing_records."""
        data = load_missing_records()
        if not data:
            messagebox.showinfo("Missing Records", "No uncataloged records logged yet.")
            return

        win = tk.Toplevel(self.root)
        win.title("Not in Discogs Collection")
        win.geometry("760x420")
        win.minsize(560, 300)
        win.configure(bg=DARK_BG)
        win.transient(self.root)

        frame = ttk.Frame(win, style="Card.TFrame", padding=12)
        frame.pack(fill="both", expand=True, padx=12, pady=12)

        ttk.Label(
            frame,
            text="Select one or more entries (Ctrl/Shift-click), then remove them from Missing Records.",
            style="Muted.TLabel",
        ).pack(anchor="w", pady=(0, 8))

        table_box = ttk.Frame(frame, style="Card.TFrame")
        table_box.pack(fill="both", expand=True)
        columns = ("artist", "album", "track", "first_spun")
        tree = ttk.Treeview(table_box, columns=columns, show="headings", selectmode="extended")
        headings = {"artist": "Artist", "album": "Album", "track": "Detected Track", "first_spun": "First Spun"}
        widths = {"artist": 170, "album": 220, "track": 200, "first_spun": 140}
        for col in columns:
            tree.heading(col, text=headings[col])
            tree.column(col, width=widths[col], anchor="w", stretch=True)
        scroll = ttk.Scrollbar(table_box, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=scroll.set)
        tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")

        state = {"entries": data}

        def _populate(entries: list[dict]) -> None:
            tree.delete(*tree.get_children())
            for idx, item in enumerate(entries):
                first = (item.get("first_spun") or "")[:19].replace("T", " ")
                tree.insert(
                    "",
                    "end",
                    iid=str(idx),
                    values=(item.get("artist", ""), item.get("album", ""), item.get("detected_track", ""), first),
                )
            state["entries"] = entries
            count_var.set(f"{len(entries)} entries")

        def _remove_selected() -> None:
            selection = tree.selection()
            if not selection:
                messagebox.showinfo("Missing Records", "Select at least one entry to remove.", parent=win)
                return
            entries = state["entries"]
            chosen = [entries[int(iid)] for iid in selection if int(iid) < len(entries)]
            keys = {item["key"] for item in chosen if item.get("key")}
            if not keys:
                messagebox.showwarning(
                    "Missing Records", "The selected entries have no key and cannot be removed.", parent=win
                )
                return
            preview = "\n".join(f"• {i.get('artist')} — {i.get('album')}" for i in chosen[:8])
            if len(chosen) > 8:
                preview += f"\n…and {len(chosen) - 8} more"
            confirmed = messagebox.askyesno(
                "Confirm Removal",
                f"Remove {len(keys)} selected entr{'y' if len(keys) == 1 else 'ies'} from Missing Records?\n\n"
                f"{preview}\n\nThis cannot be undone.",
                parent=win,
            )
            if not confirmed:
                return
            removed = remove_missing_records(keys)
            self.log(f"[Missing Records] Removed {removed} entr{'y' if removed == 1 else 'ies'}.")
            remaining = load_missing_records()
            _populate(remaining)
            if not remaining:
                messagebox.showinfo("Missing Records", "No uncataloged records logged yet.", parent=win)

        def _select_all() -> None:
            tree.selection_set(tree.get_children())

        count_var = tk.StringVar(value="")
        btn_row = ttk.Frame(frame, style="Card.TFrame")
        btn_row.pack(fill="x", pady=(10, 0))
        ttk.Label(btn_row, textvariable=count_var, style="Muted.TLabel").pack(side="left")
        ttk.Button(btn_row, text="Close", command=win.destroy).pack(side="right")
        ttk.Button(btn_row, text="Remove Selected", style="Danger.TButton", command=_remove_selected).pack(
            side="right", padx=(0, 6)
        )
        ttk.Button(btn_row, text="Select All", command=_select_all).pack(
            side="right", padx=(0, 6)
        )

        _populate(data)

    def start_listening(self) -> None:
        if self.worker_thread and self.worker_thread.is_alive():
            return
        self.stop_event.clear()
        self.wake_event.clear()
        self.start_btn.configure(state="disabled")
        self.stop_btn.configure(state="normal")
        self.sample_now_btn.configure(state="normal")
        self._set_status("LISTENING", "success")
        self.vinyl.set_spinning(True)
        self.meter.set_active(True)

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
        self._set_status("STOPPING", "warning")

    def trigger_sample_now(self) -> None:
        if self.worker_thread and self.worker_thread.is_alive() and not self.stop_event.is_set():
            self.log("[Audio] Manual sample requested...")
            self.wake_event.set()

    async def _flush_queued_rpc(self, rpc: AioPresence) -> bool:
        queued: list[dict] = []
        with self._rpc_queue_lock:
            if self._rpc_queue:
                queued = list(self._rpc_queue)
                self._rpc_queue.clear()
        if not queued:
            return False
        await rpc.update(**queued[-1])
        return True

    async def _listen_loop(self, dev_idx: int | None) -> None:
        shazam = Shazam()
        rpc = None
        last_detected_ts = 0.0
        presence_active = False
        self.session.reset()  # Every Start begins a fresh session.

        try:
            rpc = await connect_discord_rpc(DISCORD_APP_ID, log_fn=self.log)
            self.root.after(0, lambda: self._refresh_service_pills(("Discord RPC: Active", "accent")))

            while not self.stop_event.is_set():
                if await self._flush_queued_rpc(rpc):
                    presence_active = True
                    last_detected_ts = time.time()

                self.log(f"[Audio] Sampling {RECORD_SECONDS}s snippet...")
                wav_path, fingerprint, capture_rms_db, _ = await asyncio.to_thread(
                    record_audio_snippet, dev_idx, RECORD_SECONDS, 44100, self.log
                )
                self.root.after(0, functools.partial(self.meter.push_level_db, capture_rms_db))  # UI-only display.
                if self.stop_event.is_set():
                    if wav_path and os.path.exists(wav_path):
                        os.remove(wav_path)
                    break

                if fingerprint:
                    self.latest_fingerprint = fingerprint
                    self.latest_fingerprint_ts = time.time()

                detected = await identify_track(shazam, wav_path, self.log) if wav_path else None
                if not detected and fingerprint:
                    detected = await asyncio.to_thread(
                        match_local_fingerprint,
                        fingerprint,
                        LOCAL_FP_SIMILARITY_THRESHOLD,
                        self.log,
                    )

                now = time.time()
                ts_int = int(now)

                if detected and detected["title"]:
                    last_detected_ts = now
                    match = match_collection(
                        detected["artist"],
                        detected["album"],
                        detected["title"],
                        self.collection,
                        prefer_release_id=self.session.lock_release_id,
                    )
                    resolved_track = (match.get("matched_track") if match else "") or detected["title"]
                    track_key = make_track_key(detected["artist"], resolved_track)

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
                            self.root.after(
                                0,
                                lambda t=f"{detected['artist']} - {resolved_track}": (
                                    self.track_var.set(t),
                                    self.pressing_var.set("Unmatched"),
                                    self.discogs_var.set("Not in Discogs collection (pending)"),
                                ),
                            )
                    elif not decision.confirmed:
                        self.log(
                            f"[Recognize] Unconfirmed '{detected['artist']} - {resolved_track}' "
                            f"({detected.get('source', 'unknown')}) — {decision.hits}/{decision.required} "
                            f"matching samples"
                            + (" (leaving the active album)." if self.session.is_leaving_lock(
                                match.get("id") if match else None
                            ) else ".")
                        )

                    # Side effects (missing-record log, tracklist/lock, LocalFP, Discord, scrobble) run only
                    # for a confirmed detection that differs from the last confirmed track.
                    if decision.is_new:  # Always a Discogs-matched track (see observe_detection).
                        pressing_info = match["clean_format_str"]
                        art_url = match["cover_image"] or detected["cover"]
                        album_display = match["title"]
                        discogs_status = "In Discogs Collection"

                        self.set_active_album_tracklist(match)

                        # decision.is_new is the CONFIRMING sample: the only one LocalFP may learn from.
                        if fingerprint and detected.get("source") != "local_fp":
                            await asyncio.to_thread(
                                functools.partial(
                                    save_local_fingerprint,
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
                        self.root.after(
                            0,
                            lambda t=server_line,
                            p=pressing_info,
                            d=f"{album_display} • {discogs_status}",
                            rid=match.get("id"),
                            art=art_url: (
                                self.track_var.set(t),
                                self.pressing_var.set(p),
                                self.discogs_var.set(d),
                                self._set_discogs_link(rid),
                                self._set_art(art),
                            ),
                        )

                        rpc_kwargs = build_discord_activity(
                            server_line,
                            pressing_info,
                            album_display,
                            ts_int,
                            art_url,
                            discogs_release_url(match.get("id")),
                        )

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
                    self.session.observe_miss()  # A miss breaks the "2 consecutive samples" chain.
                    if presence_active and (now - last_detected_ts) > INACTIVITY_TIMEOUT_SEC:
                        await rpc.clear()
                        presence_active = False
                        self.session.reset()
                        self.set_active_album_tracklist(None)
                        self.log("[Discord] Cleared presence due to inactivity.")

                self.wake_event.clear()
                for _ in range(LISTEN_INTERVAL_SEC):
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
            self.root.after(
                0,
                lambda: (
                    self.start_btn.configure(state="normal"),
                    self.stop_btn.configure(state="disabled"),
                    self.sample_now_btn.configure(state="disabled"),
                    self._set_status("IDLE", "muted"),
                    self.vinyl.set_spinning(False),
                    self.meter.set_active(False),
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