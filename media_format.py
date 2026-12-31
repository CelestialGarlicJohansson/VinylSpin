"""The physical formats VinylSpin knows about. This list is the only place a format is defined.

``format_str`` is the cached Discogs text, e.g. ``"2\u00d7Vinyl, LP, Album \u2022 CD, Album"``: one part per
format in the package, each starting with an optional quantity and the Discogs format name.
"""
from __future__ import annotations

import re

DEFAULT = "vinyl"
FILES = "files"  # Music files on this PC. The app plays them itself, so there is nothing to listen to or recognize.
# (key, label, Discogs format names that count as this format)
FORMATS = (
    ("vinyl", "Vinyl", ("vinyl", "shellac", "flexi-disc", "lathe cut", "acetate")),
    ("cd", "CD", ("cd", "cdr", "cdv", "sacd")),
    ("cassette", "Cassette", ("cassette", "microcassette")),
)
_LABELS = {key: label for key, label, _ in FORMATS} | {FILES: "Files"}
_KEY_BY_NAME = {name: key for key, _, names in FORMATS for name in names}
_QTY_RE = re.compile(r"^(\d+)\s*[\u00d7x]\s*", re.IGNORECASE)


def clean_key(value) -> str:
    """A known format key, or the default for anything else."""
    key = str(value or "").strip().lower()
    return key if key in _LABELS else DEFAULT


def is_known(value) -> bool:
    return value in _LABELS


def label(key: str) -> str:
    return _LABELS[clean_key(key)]


def options() -> list[dict]:
    return [{"key": key, "label": text} for key, text in _LABELS.items()]


def disc_counts(format_str: str) -> dict[str, int]:
    """How many of each known format the release contains. Box Set, DVD, File and so on are skipped."""
    counts: dict[str, int] = {}
    for part in (format_str or "").split("\u2022"):
        name = part.split(",")[0].strip()
        qty = _QTY_RE.match(name)
        key = _KEY_BY_NAME.get(_QTY_RE.sub("", name).strip().lower())
        if key:
            counts[key] = counts.get(key, 0) + (int(qty.group(1)) if qty else 1)
    return counts


def release_media(format_str: str) -> set[str]:
    return set(disc_counts(format_str))


def is_other_format(format_str: str, key: str) -> bool:
    """True when the release is known to be in other formats only. Unknown formats are not a mismatch."""
    media = release_media(format_str)
    return bool(media) and key not in media


def same_media(a: str, b: str) -> bool:
    """True when two releases share a format, or either format is unknown."""
    media_a, media_b = release_media(a), release_media(b)
    return not media_a or not media_b or bool(media_a & media_b)


def rank(format_str: str, key: str) -> int:
    """Sort key for matching: 0 = has this format, 1 = format unknown, 2 = another format."""
    media = release_media(format_str)
    return 0 if key in media else 2 if media else 1


def for_release(format_str: str, current: str) -> str:
    """The format to show for a release picked by hand: ``current`` when it fits, else the release's own."""
    if current == FILES:
        current = DEFAULT
    if not is_other_format(format_str, current):
        return current
    media = release_media(format_str)
    return next(key for key, _, _ in FORMATS if key in media)
