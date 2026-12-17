"""Pure helpers for the pywebview bridge (no threads, no network, no UI).

Kept separate from ``vinyl_engine`` so they are trivially unit-testable.
"""
from __future__ import annotations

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
    if message.startswith(("[Pending]", "[Cooldown]", "[!]")) or "unconfirmed" in low or "too quiet" in low:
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
        if vg._parse_explicit_side(pos):
            previous_side = side  # Only explicit positions seed inheritance (same rule as the Tk tracklist).
        if side not in sides:
            sides.append(side)
        tracks.append({"i": len(tracks), "side": side, "pos": pos.strip() or str(idx + 1), "title": title})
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
