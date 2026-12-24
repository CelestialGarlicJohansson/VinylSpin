"""Pure helpers for the pywebview bridge (no threads, no network, no UI).

Kept separate from ``vinyl_engine`` so they are trivially unit-testable.
"""
from __future__ import annotations

import media_format
import vinyl_gui as vg

LINE_IN_HINTS = ("line", "uca202", "behringer", "usb audio codec")
UCA202_HINTS = ("uca202", "behringer")


def group_inputs(devices: list[tuple[int, str]]) -> list[dict]:
    """Turn ``get_input_devices()`` output into UI rows grouped as Line-In or Microphone."""
    rows = []
    for idx, label in devices:
        low = label.lower()
        group = "Line-In" if any(h in low for h in LINE_IN_HINTS) else "Microphone"
        rows.append({"id": str(idx), "label": label, "group": group})
    return rows


def choose_input(items: list[dict], saved_idx: str) -> str:
    """Saved device if still present, else a Behringer/UCA202, else the first Line-In, else the first device."""
    saved_idx = (saved_idx or "").strip()
    if saved_idx and any(i["id"] == saved_idx for i in items):
        return saved_idx
    for item in items:
        if any(h in item["label"].lower() for h in UCA202_HINTS):
            return item["id"]
    for item in items:
        if item["group"] == "Line-In":
            return item["id"]
    return items[0]["id"] if items else ""


def classify_log(message: str) -> str:
    """Map a log line to a UI level: ok | warn | bad | info."""
    low = message.lower()
    if message.startswith("[Error]") or "error" in low or "failed" in low:
        return "bad"
    if message.startswith(("[Pending]", "[Cooldown]", "[Not in Discogs]", "[!]")) or "unconfirmed" in low or "too quiet" in low:
        return "warn"
    if "in discogs collection" in low or "scrobbl" in low or "connected" in low or "saved" in low:
        return "ok"
    return "info"


def build_tracklist(match: dict | None) -> dict | None:
    """Tracklist payload (tracks tagged with a side label) for a matched release, or None when it has none."""
    if not match:
        return None
    raw = vg._extract_track_entries(match.get("tracks") or [])
    fmt = match.get("format_str", "")
    tracks: list[dict] = []
    sides: list[str] = []
    previous_side: str | None = None
    for idx, entry in enumerate(raw):
        title = entry["title"].strip()
        if not title:
            continue
        pos = entry.get("position", "")
        side = vg._infer_side_label(pos, idx, len(raw), fmt, previous_side)
        if vg._parse_explicit_side(pos) or side.startswith("Disc"):
            previous_side = side  # Only explicit positions seed inheritance (same rule as the Tk tracklist).
        if side not in sides:
            sides.append(side)
        track = {"i": len(tracks), "side": side, "pos": pos.strip() or str(idx + 1), "title": title}
        if entry.get("artist") and (match.get("by_tracks") or vg._is_compilation(match)):
            track["artist"] = entry["artist"]
        tracks.append(track)
    if not tracks:
        return None
    return {
        "release_id": match.get("id"),
        "artist": match.get("artist", ""),
        "title": match.get("title", ""),
        "year": match.get("year"),
        "sides": sides,
        "tracks": tracks,
    }


def search_collection(collection: list[dict], query: str, limit: int = 50) -> list[dict]:
    """Releases whose artist or title contains every word of ``query`` (case-insensitive), in collection order.

    Each row carries what the picker needs to tell pressings apart (label, catalog number, format, year).
    Empty collections and blank queries return [].
    """
    words = [w for w in vg.normalize(query or "").split() if w]
    if not words or not collection:
        return []
    rows: list[dict] = []
    for r in collection:
        hay_words = set(f"{r.get('norm_artist', '')} {r.get('norm_title', '')}".split())
        if not all(w in hay_words for w in words):  # Whole words only: "hall" must not match "challenge".
            continue
        rows.append(
            {
                "id": r.get("id"),
                "artist": r.get("artist", ""),
                "title": r.get("title", ""),
                "year": r.get("year"),
                "format": r.get("format_str", ""),
                "label": r.get("label", ""),
                "catno": r.get("catno", ""),
                "cover": r.get("cover_image", ""),
            }
        )
        if len(rows) >= limit:
            break
    return rows


def pending_message(
    artist: str, track: str, match: dict | None, locked_release_id, source: str | None = None
) -> str:
    """Log text for a detection that is not confirmed.

    A candidate that points at the locked release is reported as matched but not yet confirmed,
    so it does not read as "not in your collection" when the release is in fact the one you picked.
    A learned-fingerprint match whose release is not in the cache says so, instead of the generic text.
    """
    if match is not None and locked_release_id is not None and str(match.get("id")) == str(locked_release_id):
        return (
            f"[Pending] '{artist} - {track}' matches your locked release but is not confirmed yet. "
            "It will not be scrobbled or shown on Discord until it is confirmed or you pick it."
        )
    if (source or "") == "local_fp":
        return (
            f"[Pending] Recognised '{artist} - {track}' from your learned fingerprint, but its release is not "
            "in your collection cache. Not scrobbled or shown on Discord."
        )
    return (
        f"[Pending] '{artist} - {track}' is not in your Discogs collection \u2014 not scrobbled or logged. "
        "Pick the track in the tracklist if it is yours."
    )


LEARN_SAMPLES_PER_TRACK = 3  # The confirming sample counts as 1; the rest are learned while the track plays.


def should_recognize(hard_lock: bool, track_confirmed: bool, forced: bool) -> bool:
    """Run Shazam/LocalFP this cycle? Skipped while a picker lock already has a confirmed track.

    ``forced`` is set by Sample Now, which always runs one recognition cycle.
    """
    return forced or not (hard_lock and track_confirmed)


def should_learn(hard_lock: bool, has_target: bool, learned: int, fingerprint) -> bool:
    """Save this snippet as a learned sample of the locked track? Only under a picker lock, capped per track."""
    return bool(hard_lock and has_target and fingerprint and learned < LEARN_SAMPLES_PER_TRACK)


def should_idle(hard_lock: bool, track_confirmed: bool, learned: int, cap: int, forced: bool) -> bool:
    """Stop capturing audio? True when a locked track is known, its learning is finished, and nothing forced a cycle.

    While idle the loop waits (no capture, no Shazam) until a double-click, Sample Now, Unlock, or Stop wakes it.
    """
    return bool(hard_lock and track_confirmed and learned >= cap and not forced)


RECOGNIZED_BY = {"shazam": "Shazam", "local_fp": "learned fingerprint"}


def recognized_by_text(source: str | None) -> str:
    """Human label for how a track was recognised, so each confirmation line says which method matched."""
    return f"Recognized by {RECOGNIZED_BY.get(source or '', 'Shazam')}"


def learn_progress_message(learned: int, cap: int = LEARN_SAMPLES_PER_TRACK) -> str:
    """Per-cycle log line while a locked track is known. Says 'learned' once the cap is reached."""
    if learned >= cap:
        return f"[Audio] Locked track learned ({learned}/{cap} samples). Listening only; no more samples saved."
    return f"[Audio] Learning the locked track ({learned}/{cap} samples)..."


def gate_message(hard_lock: bool, confirmed: bool, recognize: bool, forced: bool, seeking: bool = False) -> str:
    """Per-cycle log line that shows why this cycle recognizes or learns."""
    if forced:
        why = "Sample Now forced one recognition cycle"
    elif hard_lock and confirmed and seeking:
        why = "locked, listening for the next track"
    elif hard_lock and confirmed:
        why = "locked track is known, so recognition is skipped"
    elif hard_lock:
        why = "locked, no track confirmed yet"
    else:
        why = "automatic detection"
    return (
        f"[Gate] lock={'on' if hard_lock else 'off'}, confirmed={'yes' if confirmed else 'no'}, "
        f"recognize={'yes' if recognize else 'no'} ({why})"
    )


def pressing_text(match: dict, medium: str) -> str:
    """Pressing details for a release, or just the format's name when the owned copy is in another format."""
    fmt = match.get("format_str", "")
    if media_format.is_other_format(fmt, medium):
        return media_format.label(medium)
    return match.get("clean_format_str") or vg.format_pressing_display(fmt or media_format.label(medium))


def app_format_text(match: dict, medium: str) -> str:
    """``pressing_text`` for the window, which also explains why the tracklist belongs to another format."""
    text = pressing_text(match, medium)
    fmt = match.get("format_str", "")
    if media_format.is_other_format(fmt, medium):
        text += f" (your Discogs copy: {match.get('clean_format_str') or vg.format_pressing_display(fmt)})"
    return text


def scrobble_release_id(match: dict, medium: str):
    """Release id to attach to a scrobble or Discord, or None when the owned copy is not what is playing."""
    return None if media_format.is_other_format(match.get("format_str", ""), medium) else match.get("id")


def find_locked_track(tracks: list[dict], title: str) -> int:
    """Under a picker lock: index of the track whose normalized title equals ``title`` exactly, else -1.

    Unlike ``find_track_index``, there is no containment fallback, so "Schism" never resolves to "Schism Intro".
    """
    wanted = vg.normalize(title or "")
    if not wanted:
        return -1
    for t in tracks:
        if vg.normalize(t["title"]) == wanted:
            return t["i"]
    return -1


def find_track_index(tracks: list[dict], title: str) -> int:
    """Index of the tracklist entry with this title (exact, then normalized), or -1."""
    if not title:
        return -1
    for t in tracks:
        if t["title"] == title:
            return t["i"]
    wanted = vg.normalize(title)
    for t in tracks:
        if vg.normalize(t["title"]) == wanted:
            return t["i"]
    return -1
