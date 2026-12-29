"""Pure helpers for the pywebview bridge (no threads, no network, no UI).

Kept separate from ``vinyl_engine`` so they are trivially unit-testable.
"""
from __future__ import annotations

import re
from collections import Counter

import media_format
import vinyl_gui as vg

LINE_IN_HINTS = ("line", "uca202", "behringer", "usb audio codec")
UCA202_HINTS = ("uca202", "behringer")
LINE_IN, OTHER_INPUTS = "Line-In", "Microphones and other inputs"  # Groups in the list of inputs.
DEFAULT_INPUT = "Windows default input"
# Windows' sound systems. PortAudio lists an input once for each; they are tried in this order. Its fourth, WDM-KS, is
# left out: it adds only inputs that are turned off in Windows, and can lock an input for other programs.
INPUT_APIS = ("MME", "DirectSound", "WASAPI")
_PORT_NUMBER_RE = re.compile(r"\(\d+- ?")
_NAME_IN_BRACKETS_RE = re.compile(r"\([^()]*[^\W\d_]{3}")


def _input_group(name: str) -> str:
    return LINE_IN if any(h in name.lower() for h in LINE_IN_HINTS) else OTHER_INPUTS


def _clean(name: str) -> str:
    """Some drivers have line breaks and backslashes in a name, which do not survive in the .env file."""
    return " ".join(name.replace("\\", "/").split())


def _mme_name(name: str) -> str:
    """MME cuts names to 31 characters."""
    return _clean(name[:31])


def _short_name(name: str) -> str:
    """Without the device at the end, if the name says it already: "Line In (Turntable) (USB Audio CODEC)"."""
    head, _, device = name.rpartition(" (")
    if not name.endswith(")") or head.count("(") != head.count(")"):
        return name
    words = device.lower().split()[:2]
    said = _NAME_IN_BRACKETS_RE.search(head) or len(words) == 2 and " ".join(words) in head.lower()
    return head if said else name


def group_inputs(devices: list[tuple[int, str, str]]) -> list[dict]:
    """Turn ``get_input_devices()`` output into one row per input, with every way to open it: (sound system, number).

    The id is the name, which stays the same when Windows numbers the inputs anew. Of inputs with the same name, the
    second one is "name #2".
    """
    found = {api: [(number, name) for number, a, name in devices if a == api] for api in INPUT_APIS}
    real = {n for _, name in found["WASAPI"] for n in (_clean(name), _mme_name(name))}
    # The first entry of the two older systems stands for whatever input is the default in Windows.
    default = [
        (api, found[api].pop(0)[0]) for api in ("MME", "DirectSound") if found[api] and _clean(found[api][0][1]) not in real
    ]
    names: dict[str, str] = {}  # Complete names, by the name without odd characters.
    for _, name in found["WASAPI"] + found["DirectSound"]:
        names.setdefault(_clean(name), name)
    cut = Counter(map(_mme_name, names.values()))

    inputs: list[tuple[str, list]] = []
    for clean, name in names.items():
        numbers = {api: [i for i, n in found[api] if _clean(n) == clean] for api in ("DirectSound", "WASAPI")}
        copies = max(map(len, numbers.values()))
        short = _mme_name(name)
        numbers["MME"] = [i for i, n in found["MME"] if _clean(n) == short] if cut[short] == 1 else []
        ways = [(api, numbers[api]) for api in INPUT_APIS if len(numbers[api]) == copies]
        if copies > 1:  # The systems may list two inputs of the same name in a different order: stay with one system.
            ways = ways[:1]
        inputs += [(clean, [(api, n[copy]) for api, n in ways]) for copy in range(copies)]
    inputs += [(_clean(name), [("MME", i)]) for i, name in found["MME"] if _clean(name) not in cut]
    if default:
        inputs.append((DEFAULT_INPUT, default))

    rows, seen = [], Counter()
    for name, ways in inputs:
        seen[name] += 1
        input_id = name if seen[name] == 1 else f"{name} #{seen[name]}"
        rows.append({"id": input_id, "label": _short_name(input_id), "group": _input_group(name), "ways": ways})
    labels = Counter(r["label"] for r in rows)
    for row in rows:
        if labels[row["label"]] > 1:
            row["label"] = row["id"]
    return rows


def missing_input(saved_id: str) -> dict:
    """The row of an input that was chosen but is not connected."""
    name = _short_name(saved_id)
    return {"id": saved_id, "name": name, "label": f"{name} (not connected)", "group": _input_group(saved_id), "missing": True}


def _same_input(a: str, b: str) -> bool:
    """In another USB port, "Line (USB Audio CODEC)" becomes "Line (2- USB Audio CODEC)"."""
    return _PORT_NUMBER_RE.sub("(", a) == _PORT_NUMBER_RE.sub("(", b)


def same_device(a: str, b: str) -> bool:
    """Do two inputs belong to the same kind of device? "Mic (USB Audio CODEC)" and "Line (2- USB Audio CODEC)" do."""
    a, b = (_PORT_NUMBER_RE.sub("(", name).rpartition(" (")[2] for name in (a, b))
    return a == b and a.endswith(")")


def find_input(items: list[dict], saved_id: str) -> dict | None:
    """The row of the saved input, or None if it is not connected."""
    for item in items:
        if item["id"] == saved_id:
            return item
    renamed = [i for i in items if _same_input(i["id"], saved_id)]
    return renamed[0] if len(renamed) == 1 else None


def choose_input(items: list[dict]) -> dict | None:
    """What to use until the user chooses: a Behringer/UCA202, else the first Line-In, else the default in Windows."""
    for item in items:
        if any(h in item["id"].lower() for h in UCA202_HINTS):
            return item
    for item in items:
        if item["group"] == LINE_IN:
            return item
    return items[-1] if items else None  # group_inputs puts the default last.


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


RECOGNIZED_BY = {"shazam": "Shazam", "local_fp": "learned fingerprint"}


def recognized_by_text(source: str | None) -> str:
    """Human label for how a track was recognised, so each confirmation line says which method matched."""
    return f"Recognized by {RECOGNIZED_BY.get(source or '', 'Shazam')}"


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
