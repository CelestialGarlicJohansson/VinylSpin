"""Backend helpers for VinylSpin (Discogs cache/matching, Last.fm/ListenBrainz, audio capture, fingerprints).

UI-free: the desktop UI is ui/ (pywebview) driven by vinyl_api.VinylApi and vinyl_engine.VinylEngine.
The old Tkinter window lived here as VinylScrobblerGUI; it is in git history (commit df021c1).
"""
import asyncio
import errno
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
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import requests
import sounddevice as sd
from dotenv import load_dotenv
from pypresence import ActivityType, AioPresence, StatusDisplayType
from pypresence.exceptions import DiscordNotFound, InvalidPipe
from scipy.io.wavfile import write as write_wav
from shazamio import Shazam

import media_format
from discord_link import close_connection

COFFEE_URL = "https://buymeacoffee.com/CelestialGarlic"
LASTFM_API_URL = "https://ws.audioscrobbler.com/2.0/"
SILENCE_RMS_THRESHOLD = 0.0025  # ~ -52.0 dBFS; preserves quiet line-in passages while skipping dead air
CAPTURE_STALL_SEC = 10.0  # No audio blocks for this long: the input is gone or blocked.
SILENCE_SLEEP_SECONDS = 2.0  # Fast wake-up poll when needle is up / silent
WAKE_PROBE_SECONDS = 0.6     # Quick RMS probe before full capture
# The LocalFP code (one average tone per track) is no longer used: album_prints.py replaced it.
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
DEFAULT_PRINTS_DIR = APP_DATA_DIR / "album_prints"
MB_OVERRIDES_FILE = APP_DATA_DIR / "mbid_overrides.json"  # {"<discogs_release_id>": "<mbid or musicbrainz.org/release URL>"}; separate from the Discogs cache so re-syncs never wipe it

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
MEDIA_FORMAT = media_format.clean_key(os.getenv("MEDIA_FORMAT"))  # What is playing: vinyl | cd | cassette | files
ALBUM_PRINTS_DIR = os.getenv("ALBUM_PRINTS_DIR", "").strip()  # Folder of the learned albums; empty = DEFAULT_PRINTS_DIR
UI_SKIN = os.getenv("UI_SKIN", "").strip()  # Colors of the window. ui/app.js knows the names and has the default.
BPM_COUNT = os.getenv("BPM_COUNT", "").strip()  # How to count when 87 and 174 BPM both fit: slow | fast | empty = guess
SHOW_GUIDE = os.getenv("SHOW_GUIDE", "1").strip() != "0"  # Tutorial on the main screen while nothing is playing
LISTENBRAINZ_TIMEOUT_SEC = 20  # Submits timed out at 10 s during live spins.
LISTENBRAINZ_MAX_ATTEMPTS = 2  # One retry for timeouts, connection errors, and 5xx only.
LISTENBRAINZ_RETRY_BACKOFF_SEC = 2
DISCORD_CONNECT_SEC = 10  # pypresence itself waits forever for the answer to its first message.
DISCORD_BUSY_WAITS = (0.1, 0.3, 1.0)  # Pauses before trying a busy pipe again.

USER_AGENT = "VinylSpin/1.0 ( https://github.com/CelestialGarlicJohansson/VinylSpin )"  # MusicBrainz asks for a contact URL.

_FP_LOCK = threading.Lock()
_MISSING_LOCK = threading.Lock()  # The listen loop adds entries while the page may be removing some.

def reload_config() -> None:
    global DISCOGS_USERNAME, DISCOGS_TOKEN, DISCORD_APP_ID, LISTENBRAINZ_TOKEN
    global LASTFM_API_KEY, LASTFM_API_SECRET, LASTFM_SESSION_KEY
    global LISTEN_INTERVAL_SEC, RECORD_SECONDS, INACTIVITY_TIMEOUT_SEC, SCROBBLE_COOLDOWN_SEC, USER_AGENT
    global MEDIA_FORMAT, ALBUM_PRINTS_DIR, UI_SKIN, SHOW_GUIDE, BPM_COUNT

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
    MEDIA_FORMAT = media_format.clean_key(os.getenv("MEDIA_FORMAT"))
    ALBUM_PRINTS_DIR = os.getenv("ALBUM_PRINTS_DIR", "").strip()
    UI_SKIN = os.getenv("UI_SKIN", "").strip()
    BPM_COUNT = os.getenv("BPM_COUNT", "").strip()
    SHOW_GUIDE = os.getenv("SHOW_GUIDE", "1").strip() != "0"
    USER_AGENT = "VinylSpin/1.0 ( https://github.com/CelestialGarlicJohansson/VinylSpin )"


def normalize(text: str) -> str:
    text = text.lower().strip()
    text = re.sub(r"\(.*?\)|\[.*?\]", "", text)
    text = re.sub(r"[^a-z0-9\s]", "", text)
    return re.sub(r"\s+", " ", text).strip()


def key_part(text: str) -> str:
    """``normalize``, falling back to the raw text when nothing survives it (names without Latin letters)."""
    return normalize(text) or text.strip().casefold()


def split_artist_tokens(artist: str) -> set[str]:
    parts = re.split(r"\s*(?:,|&|\+|\band\b|\bwith\b|\bfeat\.?\b|\bft\.?\b|/)\s*", artist, flags=re.IGNORECASE)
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


def is_short_name(a: str, b: str) -> bool:
    """True for one name written two ways: "Tech Itch" and "Technical Itch". Only safe next to an exact title."""
    def same(x: str, y: str) -> bool:
        xs, ys = x.split(), y.split()
        return (
            len(xs) == len(ys)
            and bool(set(xs) & set(ys))
            and all(p == q or (min(len(p), len(q)) >= 3 and (p.startswith(q) or q.startswith(p))) for p, q in zip(xs, ys))
        )

    return any(same(x, y) for x in split_artist_tokens(a) for y in split_artist_tokens(b))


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
        for p in re.split(r"[,\u2022]", raw_format)
        if p.strip() and p.strip() not in skip_tags
    ]
    return " \u2022 ".join(clean_parts) or "Vinyl"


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


def scrobble_lastfm(
    artist: str, track: str, album: str, timestamp: int, log_fn=print, album_artist: str = ""
) -> None:
    if not (LASTFM_API_KEY and LASTFM_API_SECRET and LASTFM_SESSION_KEY):
        return

    scrobble_payload = {
        "artist": artist,
        "track": track,
        "timestamp": str(timestamp),
    }
    if album:
        scrobble_payload["album"] = album
    # Discogs artist of the release, so Last.fm files the scrobble under the right album (not the Shazam spelling).
    if album_artist:
        scrobble_payload["albumArtist"] = album_artist

    data = lastfm_post("track.scrobble", scrobble_payload, log_fn=log_fn)
    if data is not None:
        attr = (data.get("scrobbles") or {}).get("@attr") or {}
        accepted = int(attr.get("accepted", 0) or 0)
        ignored = int(attr.get("ignored", 0) or 0)
        if accepted > 0:
            log_fn(f"[Last.fm] Scrobbled: {artist} - {track} (accepted={accepted}, ignored={ignored})")
        else:
            log_fn(f"[Last.fm] Ignored scrobble for '{artist} - {track}': {data}")


def get_input_devices() -> list[tuple[int, str, str]]:
    """(number, sound system, name) of each input PortAudio knows. It lists the same input for several systems."""
    systems = [api["name"].removeprefix("Windows ") for api in sd.query_hostapis()]
    return [(i, systems[d["hostapi"]], d["name"]) for i, d in enumerate(sd.query_devices()) if d["max_input_channels"] > 0]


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
_CD_TRACK_POSITION_RE = re.compile(r"^CD-[A-Z0-9]+$")  # CD-1, CD-IV: a track number, not a disc number.
_DVD_POSITION_RE = re.compile(r"^DVD")
_DISC_DASH_RE = re.compile(r"^(\d+)-\d")  # 1-1, 2-03
_DISC_DOT_RE = re.compile(r"^(\d+)\.\d")  # 1.1: a disc only on multi-CD sets, otherwise a sub-track.
_SIDE_POSITION_RE = re.compile(r"^([A-Z]{1,3})(?=\d|$|[\s.\-/])")
_VINYL_DISC_COUNT_RE = re.compile(r"(\d+)\s*[\u00d7X]\s*(?:VINYL|LP|CASSETTE)")


def _parse_explicit_side(pos_raw: str) -> str | None:
    """Return the side/disc label encoded in a Discogs position code, or None if it has none.

    CD/DISC is checked BEFORE the side-letter regex:
      `CD1-1`/`DISC 2` -> Disc N, `CD-1` -> CD, `DVD-1` -> DVD, `A1`/`A`/`A1a`/`A1.1` -> Side A, `AA1` -> Side AA.
    Blank, digits-only (`3`) and unrecognised codes return None.
    """
    pos = (pos_raw or "").strip().upper()
    if not pos:
        return None
    if _CD_TRACK_POSITION_RE.match(pos):
        return "CD"
    if _DVD_POSITION_RE.match(pos):
        return "DVD"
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
    3. A release that is only on CD has no sides: `1-1` (and `1.1` on a multi-CD set) -> Disc N, else CD.
    4. Otherwise balanced fallback: 2 sides per record or cassette, disc count from the `N\u00d7` prefix in
       `format_str` (none = 1). A single LP is never split into more than 2 sides.
    """
    explicit = _parse_explicit_side(pos_raw)
    if explicit:
        return explicit
    counts = media_format.disc_counts(format_str)
    cd_only = set(counts) == {"cd"}
    if cd_only:
        pos = (pos_raw or "").strip()
        disc_m = _DISC_DASH_RE.match(pos) or (_DISC_DOT_RE.match(pos) if counts["cd"] > 1 else None)
        if disc_m:
            return f"Disc {int(disc_m.group(1))}"
    if previous_side:
        return previous_side
    if cd_only:
        return "CD"

    disc_count = 1
    lp_match = _VINYL_DISC_COUNT_RE.search((format_str or "").upper())
    if lp_match:
        disc_count = max(1, int(lp_match.group(1)))

    total = max(1, total_tracks)
    sides_count = max(1, min(disc_count * 2, total, 26))
    idx = min(max(0, index_zero_based), total - 1)
    side_idx = min(sides_count - 1, (idx * sides_count) // total)
    return f"Side {chr(ord('A') + side_idx)}"


def _is_compilation(release: dict) -> bool:
    """DJ mixes and compilations: tracks are by other artists than the one the release is filed under."""
    tags = {t.strip().lower() for t in re.split(r"[,\u2022]", release.get("format_str") or "")}
    return bool(tags & {"compilation", "mixed"}) or normalize(release.get("artist") or "") == "various"


def _credit(item: dict) -> dict[str, str]:
    """{"artist": ..., "duration": ...}: the track's own artists and its length, when Discogs has them."""
    names = [re.sub(r"\s*\(\d+\)$", "", a.get("name", "")) for a in item.get("artists") or []]
    text = ", ".join(n for n in names if n)
    length = (item.get("duration") or "").strip()
    return {**({"artist": text} if text else {}), **({"duration": length} if length else {})}


def format_text(formats: list[dict]) -> str:
    """Discogs ``formats`` as cached text, e.g. ``2\u00d7Vinyl, LP, Album \u2022 CD``."""
    parts_list = []
    for fmt in formats or []:
        qty = fmt.get("qty", "1")
        prefix = f"{qty}\u00d7" if str(qty) != "1" else ""
        parts = [f"{prefix}{fmt.get('name', '')}"] + (fmt.get("descriptions") or [])
        parts_list.append(", ".join(p for p in parts if p))
    return " \u2022 ".join(parts_list)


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
                tracks.append({"title": raw_title, "norm": normalize(raw_title), "position": raw_pos, **_credit(item)})

            for sub_idx, sub in enumerate(sub_tracks, start=1):
                if (sub.get("type_") or "track").strip().lower() == "heading":
                    continue
                sub_raw = (sub.get("title") or "").strip()
                if not sub_raw:
                    continue
                sub_pos = (sub.get("position") or (f"{raw_pos}.{sub_idx}" if raw_pos else "")).strip()
                tracks.append({"title": sub_raw, "norm": normalize(sub_raw), "position": sub_pos, **_credit(sub)})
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
        entry = {"title": title, "norm": norm, "position": position}
        for key in ("artist", "duration"):
            if isinstance(t, dict) and t.get(key):
                entry[key] = t[key]
        entries.append(entry)
    return entries


def _has_current_tracks(release: dict) -> bool:
    if release.get("tracks_schema") != TRACKS_SCHEMA_VERSION or not isinstance(release.get("tracks"), list):
        return False
    return bool(release.get("track_artists")) or not _is_compilation(release)  # Only these need track artists.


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
                "format_str": format_text(info.get("formats", [])) or "Vinyl",
                "cover_image": info.get("cover_image", ""),
                "tracks": tracks,
                "_stale_tracks": stale_fallback,
            }
            if prev_current:
                release_entry["tracks_schema"] = TRACKS_SCHEMA_VERSION
                for flag in ("track_artists", "track_lengths"):
                    if prev.get(flag):
                        release_entry[flag] = True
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
                rel["track_artists"] = rel["track_lengths"] = True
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


def load_track_lengths(release: dict) -> bool:
    """Add the Discogs track lengths to a cached release, once. Returns False when they could not be fetched.

    Lengths came later than the cache, so they are fetched when an album is first locked, not for all of them.
    """
    if release.get("track_lengths"):
        return True
    if not DISCOGS_TOKEN:
        return False
    headers = {"Authorization": f"Discogs token={DISCOGS_TOKEN}", "User-Agent": USER_AGENT}
    fetched = fetch_release_tracks(release["id"], headers)
    if fetched is None:
        return False
    lengths = {(t["position"], t["norm"]): t["duration"] for t in fetched if t.get("duration")}
    tracks = _extract_track_entries(release.get("tracks"))
    for t in tracks:
        length = lengths.get((t["position"], t["norm"]))
        if length:
            t["duration"] = length
    release["tracks"] = tracks
    release["track_lengths"] = True
    _update_cached_release(release)
    return True


def _update_cached_release(release: dict) -> None:
    """Write one release back to the collection cache, keeping the file's date (it decides the daily sync)."""
    try:
        stat = CACHE_FILE.stat()
        with CACHE_FILE.open("r", encoding="utf-8") as f:
            cached = json.load(f)
        for item in cached:
            if item.get("id") == release["id"]:
                item["tracks"], item["track_lengths"] = release["tracks"], True
        tmp_cache = CACHE_FILE.with_suffix(".json.lengths.tmp")
        with tmp_cache.open("w", encoding="utf-8") as f:
            json.dump(cached, f, indent=2, ensure_ascii=False)
        os.replace(tmp_cache, CACHE_FILE)
        os.utime(CACHE_FILE, (stat.st_atime, stat.st_mtime))
    except (OSError, ValueError, AttributeError, TypeError):
        pass  # Only a cache: the lengths are fetched again next time.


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


def _is_credited(entry: dict[str, str], artist: str, n_track: str) -> bool:
    """Does this tracklist entry credit the track to the artist (its own credit, as on mixes and compilations)?"""
    credit = entry.get("artist") or ""
    if not credit or not n_track:
        return False
    if artists_match(artist, credit):
        return _track_title_matches(n_track, entry["norm"])
    return n_track == entry["norm"] and is_short_name(artist, credit)


def match_collection(
    artist: str,
    album: str,
    track: str,
    collection: list[dict],
    prefer_release_id: int | str | None = None,
    prefer_format: str | None = None,
) -> dict | None:
    """Match a detection against the cached collection.

    ``prefer_release_id`` is the active (locked) release: when it is among the candidates it wins over
    other candidates, and an exact track-title hit inside it beats an album match to another release.
    ``prefer_format`` (a ``media_format`` key) then decides between copies; it never rules a release out.
    """
    if not collection:
        return None

    n_album = normalize(album)
    n_track = normalize(track)

    artist_releases = [r for r in collection if artists_match(artist, r.get("artist", ""))]
    # Mixes and compilations: the release credits this very track to the detected artist.
    credited = [
        r
        for r in collection
        if any(_is_credited(e, artist, n_track) for e in _extract_track_entries(r.get("tracks", []), matchable_only=True))
    ]
    if not artist_releases and not credited:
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
        else:
            matches = [r for r in credited if is_preferred(r)] or matches

    if not matches and n_track:
        matches = [
            r
            for r in artist_releases
            if any(_track_title_matches(n_track, entry["norm"]) for entry in track_entries(r))
        ] or credited

    if matches:
        matches = sorted(  # Stable: keeps collection order.
            matches,
            key=lambda r: (
                0 if is_preferred(r) else 1,
                media_format.rank(r.get("format_str", ""), prefer_format) if prefer_format else 0,
            ),
        )
        match = matches[0].copy()
        match["clean_format_str"] = format_pressing_display(match["format_str"])
        # "Copies owned" = other releases with the SAME album title, never loose track/album look-alikes.
        copies = [
            r
            for r in matches
            if r.get("norm_title") == match.get("norm_title")
            and media_format.same_media(r.get("format_str", ""), match["format_str"])  # An LP is not a copy of a CD.
        ]
        if len(copies) > 1:
            match["clean_format_str"] += f" ({len(copies)} copies owned)"

        match["matched_track"] = _find_matched_track(n_track, track_entries(match))
        return match
    return None


def has_track(release: dict, track: str) -> bool:
    return bool(_find_matched_track(normalize(track), _extract_track_entries(release.get("tracks"), True)))


def credited_index(release: dict, artist: str, track: str) -> int:
    """Position of this artist's track in the release's tracklist, or -1."""
    n_track = normalize(track)
    for i, entry in enumerate(_extract_track_entries(release.get("tracks"), True)):
        if _is_credited({"artist": release.get("artist") or "", **entry}, artist, n_track):
            return i
    return -1


DISCOGS_SEARCH_URL = "https://api.discogs.com/database/search"
TRACKLIST_LOOKUP_MAX_RELEASES = 4  # Release pages fetched per lookup, across all searches.


def find_release_for_tracklist(artist: str, album: str, track: str, medium: str, log_fn=print) -> dict | None:
    """Search all of Discogs for an album that is not in the collection, to show its tracklist.

    Returns a collection-shaped release marked ``off_collection``, in the ``medium`` format when there is one.
    Only a release that contains the heard track is accepted. It is the closest match, not a known pressing,
    so its id must never be attached to a scrobble.
    """
    title = re.sub(r"\s+-\s+(?:EP|Single)$", "", (album or "").strip(), flags=re.IGNORECASE)
    title = re.sub(r"\s*[(\[].*?[)\]]", "", title).strip() or title  # "(Deluxe Edition)", "[Remastered]"
    if not DISCOGS_TOKEN or not title:
        return None
    main_artist = re.split(r"\s+(?:feat\.?|ft\.?)\s+", artist, flags=re.IGNORECASE)[0]
    headers = {"Authorization": f"Discogs token={DISCOGS_TOKEN}", "User-Agent": USER_AGENT}
    fmt = media_format.label(medium)
    seen: set[int] = set()
    try:
        # Last try is without the artist: compilations are filed under Various or the DJ.
        for extra in ({"artist": main_artist, "format": fmt}, {"artist": main_artist}, {"format": fmt}):
            params = {"type": "release", "release_title": title, "per_page": 10, **extra}
            resp = requests.get(DISCOGS_SEARCH_URL, headers=headers, params=params, timeout=15)
            if resp.status_code != 200:
                log_fn(f"[Discogs] Tracklist lookup failed: HTTP {resp.status_code}")
                return None
            for row in resp.json().get("results") or []:
                rid = row.get("id")
                if not isinstance(rid, int) or rid in seen:
                    continue
                if len(seen) >= TRACKLIST_LOOKUP_MAX_RELEASES:
                    return None
                seen.add(rid)
                release = {
                    "id": rid,
                    "artist": artist,
                    "title": (row.get("title") or "").split(" - ", 1)[-1],
                    "year": row.get("year"),
                    "format_str": format_text(row.get("formats")),
                    "cover_image": row.get("cover_image") or "",
                    "tracks": fetch_release_tracks(rid, headers) or [],
                    "off_collection": True,
                }
                if has_track(release, track):
                    return release
    except Exception as e:  # noqa: BLE001 - a missing tracklist must never disturb listening.
        log_fn(f"[Discogs] Tracklist lookup failed: {e}")
    return None


def search_track_releases(artist: str, track: str, medium: str, log_fn=print) -> dict[int, dict] | None:
    """Every release on Discogs, in the ``medium`` format, that mentions this artist and track (best first)."""
    if not DISCOGS_TOKEN or not normalize(track):
        return None
    main_artist = re.split(r"\s+(?:feat\.?|ft\.?)\s+", artist, flags=re.IGNORECASE)[0]
    title = re.sub(r"\s*[(\[].*?[)\]]", "", track).strip()
    headers = {"Authorization": f"Discogs token={DISCOGS_TOKEN}", "User-Agent": USER_AGENT}
    params = {"type": "release", "format": media_format.label(medium), "per_page": 100}
    found: dict[int, dict] = {}
    try:
        # Few hits can mean another spelling ("Tech Itch" for "Technical Itch"), so also try the last word alone.
        # Loose hits do no harm: find_release_by_tracks checks the real tracklists.
        for name in dict.fromkeys((main_artist, main_artist.split()[-1] if main_artist.split() else "")):
            resp = requests.get(
                DISCOGS_SEARCH_URL, headers=headers, params={**params, "q": f"{name} {title}".strip()}, timeout=15
            )
            if resp.status_code != 200:
                log_fn(f"[Discogs] Album lookup failed: HTTP {resp.status_code}")
                return found or None
            for row in resp.json().get("results") or []:
                if isinstance(row.get("id"), int):
                    found.setdefault(row["id"], row)
            if len(found) >= 10:
                break
        return found
    except Exception as e:  # noqa: BLE001 - a failed lookup must never disturb listening.
        log_fn(f"[Discogs] Album lookup failed: {e}")
        return None


def find_release_by_tracks(heard: list[tuple[str, str]], results: list[dict[int, dict]], log_fn=print) -> dict | None:
    """The one album that holds several heard tracks: how a DJ mix is recognized, since no track names it.

    ``heard`` is (artist, track), oldest first, and ``results`` the ``search_track_releases`` answer for each.
    The album must hold the newest track and at least one other. Pressings of one title count as one album.
    When two albums fit equally well the answer is None: the next track will tell them apart.
    """
    found: dict[str, tuple[int, int, dict]] = {}  # "artist - title" -> (tracks found, best search rank, row)
    for place, (rid, row) in enumerate(results[-1].items()):
        count = sum(rid in r for r in results)
        name = normalize(row.get("title") or "")
        if count >= 2 and (name not in found or count > found[name][0]):
            found[name] = (count, place, row)
    best = sorted(found.values(), key=lambda f: (-f[0], f[1]))[:TRACKLIST_LOOKUP_MAX_RELEASES]
    headers = {"Authorization": f"Discogs token={DISCOGS_TOKEN}", "User-Agent": USER_AGENT}
    scored = []
    for _count, _place, row in best:
        artist, _, title = (row.get("title") or "").partition(" - ")
        release = {
            "id": row["id"],
            "artist": re.sub(r"\s*\(\d+\)$|\*$", "", artist).strip(),
            "title": title or artist,
            "year": row.get("year"),
            "format_str": format_text(row.get("formats")),
            "cover_image": row.get("cover_image") or "",
            "tracks": fetch_release_tracks(row["id"], headers) or [],
            "off_collection": True,
            "by_tracks": True,
        }
        at = [credited_index(release, a, t) for a, t in heard]
        if at[-1] < 0 or sum(i >= 0 for i in at) < 2:
            continue
        in_a_row = sum(a >= 0 and b == a + 1 for a, b in zip(at, at[1:]))
        scored.append(((sum(i >= 0 for i in at), in_a_row), release))
    if not scored:
        return None
    top = max(score for score, _ in scored)
    winners = [release for score, release in scored if score == top]
    if len(winners) > 1:
        names = " or ".join(f"'{r['title']}'" for r in winners)
        log_fn(f"[Discogs] These tracks are on {names}. The next track should tell which one it is.")
        return None
    return winners[0]


def _write_missing_records(entries: list[dict]) -> None:
    tmp_path = MISSING_FILE.with_suffix(".json.tmp")
    with tmp_path.open("w", encoding="utf-8") as f:
        json.dump(entries, f, indent=2, ensure_ascii=False)
    os.replace(tmp_path, MISSING_FILE)


def log_missing_record(artist: str, album: str, track: str, log_fn=print) -> str:
    """Add an album to Missing from Collection. Returns the new entry's key, or "" when it was already listed."""
    key = f"{key_part(artist)}::{key_part(album or track)}"
    with _MISSING_LOCK:
        existing = load_missing_records()
        if not existing and MISSING_FILE.exists() and MISSING_FILE.stat().st_size > 2:
            shutil.copy2(MISSING_FILE, MISSING_FILE.with_suffix(".json.bak"))  # Unreadable: keep a copy, start over.
        if any(item.get("key") == key for item in existing):
            return ""
        existing.append(
            {
                "key": key,
                "artist": artist,
                "album": album or "(Unknown Album)",
                "detected_track": track,
                "first_spun": datetime.now(timezone.utc).isoformat(),
            }
        )
        _write_missing_records(existing)

    log_fn(f"[!] NOT IN DISCOGS: '{artist} - {album or track}' added to Missing from Collection.")
    return key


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
    with _MISSING_LOCK:
        entries = load_missing_records()
        kept = [e for e in entries if e.get("key") not in keys_to_remove]
        removed = len(entries) - len(kept)
        if removed:
            _write_missing_records(kept)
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


MUSICBRAINZ_URL_LOOKUP = "https://musicbrainz.org/ws/2/url"
MB_NOT_FOUND_TTL_SEC = 3600  # Unlinked bootlegs stay unlinked; re-check hourly instead of on every track.
_MB_RELEASE_CACHE: dict[str, str | None] = {}
_MB_NOT_FOUND_UNTIL: dict[str, float] = {}  # Discogs URL -> time.monotonic() deadline for a cached 404.
_MB_CACHE_LOCK = threading.Lock()
_MB_UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE)
_MB_RELEASE_URL_RE = re.compile(r"musicbrainz\.org/release/([0-9a-f-]{36})(?:[/?#]|$)", re.IGNORECASE)


def parse_musicbrainz_release_mbid(value) -> str | None:
    """Lowercase release MBID from a raw UUID or a musicbrainz.org/release/<uuid> URL, or None when invalid."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    url_match = _MB_RELEASE_URL_RE.search(text)
    candidate = url_match.group(1) if url_match else text
    if _MB_UUID_RE.fullmatch(candidate):
        return candidate.lower()
    return None


def _local_override_mbid(release_id, log_fn=print) -> str | None:
    """MBID pinned for this Discogs release in mbid_overrides.json, or None.

    The file is read on each call, so edits apply without restarting the app.
    """
    key = str(release_id)
    try:
        overrides = json.loads(MB_OVERRIDES_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as e:
        log_fn(f"[MusicBrainz] Could not read {MB_OVERRIDES_FILE.name}: {e}")
        return None
    if not isinstance(overrides, dict) or key not in overrides:
        return None
    mbid = parse_musicbrainz_release_mbid(overrides[key])
    if mbid is None:
        log_fn(f"[MusicBrainz] Ignoring invalid override for Discogs {key}: {overrides[key]!r}")
    return mbid


def lookup_musicbrainz_release_mbid(release_id, log_fn=print) -> str | None:
    """MusicBrainz release MBID for a Discogs release id, or None when none is linked or the lookup fails.

    Order: local override file, then the in-process cache, then the MusicBrainz URL lookup.
    Successful lookups are cached per process. A 404 is cached for MB_NOT_FOUND_TTL_SEC.
    Other network or HTTP failures are not cached, so a later spin retries.
    """
    url = discogs_release_url(release_id)
    if not url:
        return None
    override = _local_override_mbid(release_id, log_fn=log_fn)
    if override:
        return override
    with _MB_CACHE_LOCK:
        if url in _MB_RELEASE_CACHE:
            return _MB_RELEASE_CACHE[url]
        if _MB_NOT_FOUND_UNTIL.get(url, 0.0) > time.monotonic():
            return None
    try:
        resp = requests.get(
            MUSICBRAINZ_URL_LOOKUP,
            params={"resource": url, "inc": "release-rels", "fmt": "json"},
            headers={"User-Agent": USER_AGENT},
            timeout=10,
        )
        if resp.status_code == 404:
            with _MB_CACHE_LOCK:
                _MB_NOT_FOUND_UNTIL[url] = time.monotonic() + MB_NOT_FOUND_TTL_SEC
            log_fn(f"[MusicBrainz] No release linked to {url}; not re-checking for {MB_NOT_FOUND_TTL_SEC // 60} min")
            return None
        if resp.status_code != 200:
            log_fn(f"[MusicBrainz] HTTP {resp.status_code} looking up {url}")
            return None
        mbid = None
        for rel in resp.json().get("relations") or []:
            release = rel.get("release") or {}
            if release.get("id"):
                mbid = str(release["id"])
                break
    except Exception as e:
        log_fn(f"[MusicBrainz] Lookup failed for {url}: {e}")
        return None
    with _MB_CACHE_LOCK:
        _MB_RELEASE_CACHE[url] = mbid
    return mbid


def submit_listenbrainz(
    artist: str,
    track: str,
    album: str,
    log_fn=print,
    album_artist: str = "",
    release_id=None,
    listened_at: int | None = None,
    file_info: dict | None = None,
) -> bool:
    """Submit one listen. ``listened_at`` is when the track was heard (default: now). ``file_info`` is for a music file
    that this app played: more about the track, in ListenBrainz' own terms."""
    if not LISTENBRAINZ_TOKEN:
        return False
    track_metadata = {
        "artist_name": artist,
        "track_name": track,
        "release_name": album,
    }
    if file_info is None:
        additional_info = {"music_service": "discogs.com", "submission_client": "VinylSpin"}
    else:
        additional_info = {"media_player": "VinylSpin", "submission_client": "VinylSpin", **file_info}
    if album_artist:
        additional_info["release_artist_name"] = album_artist  # ListenBrainz matches releases on artist context.
    release_mbid = None
    if release_id:
        additional_info["discogs_release_id"] = str(release_id)
        additional_info["origin_url"] = discogs_release_url(release_id)
        # ListenBrainz links a listen to a release by MusicBrainz ID, not by name. Without this it guesses.
        release_mbid = lookup_musicbrainz_release_mbid(release_id, log_fn=log_fn)
        if release_mbid:
            additional_info["release_mbid"] = release_mbid
    track_metadata["additional_info"] = additional_info
    if file_info is None:
        log_fn(
            f"[ListenBrainz] Release context for '{artist} - {track}': "
            f"discogs_release_id={release_id or 'none'}, release_mbid={release_mbid or 'none'}"
        )
    # One listened_at for every attempt, so a retry never shifts the timestamp.
    listened_at = int(time.time()) if listened_at is None else int(listened_at)
    payload = {
        "listen_type": "single",
        "payload": [{"listened_at": listened_at, "track_metadata": track_metadata}],
    }
    last_error = ""
    for attempt in range(1, LISTENBRAINZ_MAX_ATTEMPTS + 1):
        try:
            resp = requests.post(
                "https://api.listenbrainz.org/1/submit-listens",
                headers={
                    "Authorization": f"Token {LISTENBRAINZ_TOKEN}",
                    "User-Agent": USER_AGENT,
                },
                json=payload,
                timeout=LISTENBRAINZ_TIMEOUT_SEC,
            )
            if resp.status_code in (200, 202):
                log_fn(f"[ListenBrainz] Logged: {artist} - {track}")
                return True
            snippet = resp.text.strip().replace("\n", " ")[:140]
            last_error = f"HTTP {resp.status_code}: {snippet}"
            if resp.status_code < 500:
                # Client errors (bad token, bad payload) will not succeed on retry.
                log_fn(f"[ListenBrainz] {last_error}")
                return False
        except requests.RequestException as e:
            # Timeouts and connection errors are retryable.
            last_error = str(e)
        except Exception as e:
            log_fn(f"[ListenBrainz] Failed: {e}")
            return False
        if attempt < LISTENBRAINZ_MAX_ATTEMPTS:
            log_fn(f"[ListenBrainz] Attempt {attempt} failed ({last_error}); retrying in {LISTENBRAINZ_RETRY_BACKOFF_SEC}s.")
            time.sleep(LISTENBRAINZ_RETRY_BACKOFF_SEC)
    log_fn(
        f"[ListenBrainz] Lost spin: {artist} - {track} "
        f"(release Discogs id {release_id or 'none'}) after {LISTENBRAINZ_MAX_ATTEMPTS} attempts: {last_error}"
    )
    return False


def is_loud(samples: np.ndarray) -> bool:
    return compute_audio_metrics(samples)[0] >= SILENCE_RMS_THRESHOLD


class InputError(Exception):
    """An audio input cannot be used. The text says why."""


def open_capture(device_index: int | None, on_block, level_fn=None, sample_rate: int = 44100):
    """A continuous mono input stream (a context manager). ``on_block`` gets each ~50 ms block."""

    def _callback(indata, _frames, _time, _status) -> None:
        on_block(indata[:, 0].copy())
        if level_fn is not None:
            level_fn(compute_audio_metrics(indata)[1])

    extra = None
    if device_index is not None:
        api = sd.query_hostapis(sd.query_devices(device_index)["hostapi"])["name"]
        if api == "Windows WASAPI":  # Takes only the rate set in Windows, often 48 kHz, unless Windows may convert.
            extra = sd.WasapiSettings(auto_convert=True)
    return sd.InputStream(
        samplerate=sample_rate, channels=1, dtype="float32", device=device_index,
        blocksize=int(sample_rate * 0.05), callback=_callback, extra_settings=extra,
    )


def write_snippet(samples: np.ndarray, sample_rate: int = 44100) -> str:
    """Write already normalized audio to a temporary 16-bit WAV for Shazam. The caller deletes it."""
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".wav")
    write_wav(tmp.name, sample_rate, (samples * 32767.0).astype(np.int16))
    tmp.close()
    return tmp.name


def record_audio_snippet(
    device_index: int | None,
    seconds: int = 12,
    sample_rate: int = 44100,
    log_fn=print,
    level_fn=None,
    should_abort=None,
    on_sound=None,
) -> tuple[str | None, np.ndarray | None, float, float]:
    """Record a snippet, measure signal levels, normalize it, and write a 16-bit WAV.

    ``level_fn(rms_db)`` (optional) is called ~20x/s during capture for a live meter; ``should_abort()``
    (optional) ends the capture early (returns the silent result). ``on_sound(block)`` (optional) gets the sound as it
    comes in. Raises InputError if no sound data arrives.
    """
    total = int(seconds * sample_rate)
    blocks: list[np.ndarray] = []

    def keep(block: np.ndarray) -> None:
        blocks.append(block)
        if on_sound is not None:
            on_sound(block)

    with open_capture(device_index, keep, level_fn, sample_rate):
        count, since = 0, time.monotonic()
        while sum(map(len, blocks)) < total:
            if should_abort is not None and should_abort():
                return None, None, -120.0, -120.0
            if len(blocks) != count:
                count, since = len(blocks), time.monotonic()
            elif time.monotonic() - since > CAPTURE_STALL_SEC:
                raise InputError("it sends no sound data")
            time.sleep(0.05)
    recording = np.concatenate(blocks)[:total] if blocks else np.zeros(0, dtype=np.float32)

    rms, rms_db, peak_db = compute_audio_metrics(recording)
    if rms < SILENCE_RMS_THRESHOLD:
        log_fn(f"[Audio] Too quiet / silent (RMS {rms_db:.1f} dB, peak {peak_db:.1f} dB) \u2014 skipping lookup.")
        return None, None, rms_db, peak_db

    normalized = normalize_for_recognition(recording, target_peak=0.85)
    wav_path = write_snippet(normalized, sample_rate)
    log_fn(f"[Audio] Captured {seconds}s snippet (RMS {rms_db:.1f} dB, peak {peak_db:.1f} dB).")
    return wav_path, normalized.reshape(-1), rms_db, peak_db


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


def discord_pipes() -> list[int]:
    """Numbers of the pipes a running Discord listens on. pypresence opens a pipe to see if it is there, which can
    make it busy and then "not found"; Windows' own list is always right."""
    return sorted(int(name[-1]) for name in os.listdir(r"\\.\pipe") if re.fullmatch(r"discord-ipc-\d", name))


async def _connect_discord_pipe(app_id: str, pipe: int) -> AioPresence:
    for wait in (*DISCORD_BUSY_WAITS, None):
        client = AioPresence(app_id, pipe=pipe)
        try:
            await asyncio.wait_for(client.connect(), DISCORD_CONNECT_SEC)
            return client
        except Exception as e:  # noqa: BLE001 - only a busy pipe is tried again.
            close_connection(client)
            if not isinstance(e, (DiscordNotFound, InvalidPipe)) and getattr(e, "errno", None) != errno.EINVAL:
                raise
            if wait is None:
                raise ConnectionError("it is busy") from e
        await asyncio.sleep(wait)


async def connect_discord_rpc(app_id: str, log_fn=print) -> AioPresence:
    """Connect to a running Discord.

    Raises DiscordNotFound when there is none, PermissionError when Windows refuses the connection (only one of the
    two runs as administrator), or whatever else went wrong. ``DiscordLink`` turns that into a log line.
    """
    problem: Exception | None = None
    for pipe in discord_pipes():  # More than one when Discord PTB or Canary runs too.
        try:
            client = await _connect_discord_pipe(app_id, pipe)
        except Exception as e:  # noqa: BLE001 - raised below, if no other pipe works.
            problem = problem or e
            continue
        log_fn(f"[Discord] Connected to RPC on pipe {pipe} (App ID: {app_id})")
        return client
    raise problem or DiscordNotFound()
