"""One-off cleanup for VinylSpin runtime data in %APPDATA%\\VinylSpin.

Dry run by default: nothing is written unless --apply is passed.
Before any write, the files that will change are copied to backups\\cleanup-<timestamp>\\.

What it does:
  * local_fingerprints.json   - removes Project Baby Pop entries, merges duplicate keys
                                (one entry per track key), and LISTS (never deletes) entries
                                whose album is not in the cached Discogs collection.
  * missing_from_discogs.json - removes Project Baby Pop entries.

Refuses to write while VinylSpin.exe is running.

Standard library only. Does NOT import vinyl_gui (that import creates files and copies data).
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

PURGE_ARTIST_NORM = "project baby pop"
FINGERPRINTS_FILE = "local_fingerprints.json"
MISSING_FILE = "missing_from_discogs.json"
CACHE_FILE = "collection_cache.json"
BACKUP_DIRNAME = "backups"
APP_EXE = "VinylSpin.exe"


def normalize(text: str | None) -> str:
    """Mirrors vinyl_gui.normalize. Kept in sync by hand because vinyl_gui cannot be imported here."""
    text = (text or "").lower().strip()
    text = re.sub(r"\(.*?\)|\[.*?\]", "", text)
    text = re.sub(r"[^a-z0-9\s]", "", text)
    return re.sub(r"\s+", " ", text).strip()


def _unit(vec) -> list[float] | None:
    """L2-normalised float copy of a numeric list, or None if it is not a usable vector."""
    if not isinstance(vec, list) or not vec:
        return None
    try:
        values = [float(x) for x in vec]
    except (TypeError, ValueError):
        return None
    norm = math.sqrt(sum(x * x for x in values))
    if not math.isfinite(norm) or norm <= 1e-8:
        return None
    return [x / norm for x in values]


def is_purged(item: dict) -> bool:
    """True for entries by Project Baby Pop (falls back to the key prefix when artist is missing)."""
    artist = item.get("artist") or str(item.get("key") or "").split("::", 1)[0]
    return normalize(artist) == PURGE_ARTIST_NORM


def in_discogs(entry: dict, releases: list[dict]) -> bool:
    """True if a cached release has the same normalized album title and an overlapping artist."""
    album_n = normalize(entry.get("album"))
    artist_n = normalize(entry.get("artist"))
    if not album_n or not artist_n:
        return False
    for rel in releases:
        if not isinstance(rel, dict):
            continue
        rel_title = rel.get("norm_title") or normalize(rel.get("title"))
        rel_artist = rel.get("norm_artist") or normalize(rel.get("artist"))
        if rel_title != album_n or not rel_artist:
            continue
        if _shares_artist_word(rel_artist, artist_n):
            return True
    return False


def _shares_artist_word(rel_artist: str, artist_n: str) -> bool:
    """True if the artists share a word of 3+ letters (e.g. 'westside gunn' within a collab credit)."""
    rel_words = {w for w in rel_artist.split() if len(w) >= 3}
    return any(w in rel_words for w in artist_n.split() if len(w) >= 3)

def merge_group(key: str, group: list[dict]) -> dict:
    """Merge duplicate entries for one track key, mirroring upsert_fingerprint_entry.

    Vectors are hit-weighted and re-normalised, hits are summed, the earliest created_at is kept,
    and the newest entry supplies the other fields.
    """
    newest = max(group, key=lambda e: str(e.get("updated_at") or ""))
    merged = dict(newest)
    merged["key"] = key

    hits_total = 0
    total: list[float] | None = None
    for e in group:
        hits = e.get("hits") if isinstance(e.get("hits"), int) and e.get("hits") > 0 else 1
        hits_total += hits
        vec = _unit(e.get("vector"))
        if vec is None:
            continue
        if total is None:
            total = [0.0] * len(vec)
        if len(vec) != len(total):
            continue
        for i, x in enumerate(vec):
            total[i] += x * hits
    if total is not None:
        unit = _unit(total)
        if unit is not None:
            merged["vector"] = [round(x, 6) for x in unit]
    merged["hits"] = hits_total

    stamps = [str(e.get("created_at") or e.get("updated_at") or "") for e in group]
    stamps = [s for s in stamps if s]
    if stamps:
        merged["created_at"] = min(stamps)

    ordered = sorted(group, key=lambda e: str(e.get("updated_at") or ""), reverse=True)
    for field in ("album", "cover"):
        if not merged.get(field):
            merged[field] = next((e.get(field) for e in ordered if e.get(field)), "")
    return merged


def dedupe_fingerprints(entries: list[dict]) -> tuple[list[dict], list[tuple[str, int]]]:
    """One entry per track key, in first-seen order. Returns (entries, [(key, copies), ...])."""
    groups: dict[str, list[dict]] = {}
    for e in entries:
        key = e.get("key") or f"{normalize(e.get('artist'))}::{normalize(e.get('track'))}"
        groups.setdefault(key, []).append(e)

    out: list[dict] = []
    merged_report: list[tuple[str, int]] = []
    for key, group in groups.items():
        if len(group) == 1:
            out.append(group[0])
        else:
            out.append(merge_group(key, group))
            merged_report.append((key, len(group)))
    return out, merged_report


def plan_fingerprints(entries: list, releases: list) -> dict:
    """Pure planning for local_fingerprints.json: returns the new list plus a report."""
    dict_entries = [e for e in entries if isinstance(e, dict)]
    invalid_count = len(entries) - len(dict_entries)

    purged = [e for e in dict_entries if is_purged(e)]
    remaining = [e for e in dict_entries if not is_purged(e)]
    deduped, merged_report = dedupe_fingerprints(remaining)
    unmatched = [e for e in deduped if not in_discogs(e, releases)]

    return {
        "new_entries": deduped,
        "changed": bool(purged) or invalid_count > 0 or bool(merged_report),
        "purged": purged,
        "invalid_count": invalid_count,
        "merged": merged_report,
        "unmatched": unmatched,
    }


def plan_missing(entries: list) -> dict:
    """Pure planning for missing_from_discogs.json: Project Baby Pop removed."""
    dict_entries = [e for e in entries if isinstance(e, dict)]
    purged = [e for e in dict_entries if is_purged(e)]
    kept = [e for e in dict_entries if not is_purged(e)]
    return {
        "new_entries": kept,
        "changed": len(kept) != len(entries),
        "purged": purged,
    }

def app_running() -> bool:
    """True if VinylSpin.exe is running. Windows only; other platforms report False."""
    if sys.platform != "win32":
        return False
    try:
        result = subprocess.run(
            ["tasklist", "/FI", f"IMAGENAME eq {APP_EXE}", "/NH"],
            capture_output=True,
            text=True,
            timeout=15,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return APP_EXE.lower() in result.stdout.lower()


def _load_json(path: Path, default):
    if not path.exists():
        return default
    # Corrupt JSON raises here on purpose: the script aborts before writing anything.
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def _write_json_atomic(path: Path, data) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    os.replace(tmp, path)


def _backup(data_dir: Path, names: list[str]) -> Path:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup_dir = data_dir / BACKUP_DIRNAME / f"cleanup-{stamp}"
    backup_dir.mkdir(parents=True, exist_ok=True)
    for name in names:
        src = data_dir / name
        if src.exists():
            shutil.copy2(src, backup_dir / name)
    return backup_dir


def _print_report(fp_plan: dict, missing_plan: dict) -> None:
    print("== local_fingerprints.json ==")
    print(f"  Project Baby Pop removed:  {len(fp_plan['purged'])}")
    for e in fp_plan["purged"]:
        print(f"    - {e.get('key')} (album: {e.get('album')})")
    print(f"  non-object entries dropped: {fp_plan['invalid_count']}")
    print(f"  duplicate keys merged:     {len(fp_plan['merged'])}")
    for key, n in fp_plan["merged"]:
        print(f"    - {key} ({n} copies -> 1)")
    print(f"  entries after cleanup:     {len(fp_plan['new_entries'])}")
    print(f"  NOT in cached Discogs collection (listed only, NOT removed): {len(fp_plan['unmatched'])}")
    for e in fp_plan["unmatched"]:
        print(f"    ? {e.get('key')} | album: {e.get('album')} | hits: {e.get('hits', 'legacy')}")

    print("== missing_from_discogs.json ==")
    print(f"  Project Baby Pop removed:  {len(missing_plan['purged'])}")
    for e in missing_plan["purged"]:
        print(f"    - {e.get('key')} (detected: {e.get('detected_track')})")
    print(f"  entries after cleanup:     {len(missing_plan['new_entries'])}")


def run(data_dir: Path, apply: bool) -> int:
    if not data_dir.is_dir():
        print(f"Data folder not found: {data_dir}")
        return 1

    running = app_running()
    if apply and running:
        print(f"Refusing to write: {APP_EXE} is running. Close VinylSpin and re-run.")
        return 2
    if running:
        print(f"Note: {APP_EXE} is running. A dry run is safe; close it before using --apply.")

    try:
        fingerprints = _load_json(data_dir / FINGERPRINTS_FILE, [])
        missing = _load_json(data_dir / MISSING_FILE, [])
        cache = _load_json(data_dir / CACHE_FILE, [])
    except (OSError, ValueError) as exc:
        print(f"Aborted: could not read a data file ({exc}). Nothing was written.")
        return 1
    if not isinstance(fingerprints, list) or not isinstance(missing, list) or not isinstance(cache, list):
        print("Aborted: unexpected JSON structure. Nothing was written.")
        return 1

    fp_plan = plan_fingerprints(fingerprints, cache)
    missing_plan = plan_missing(missing)
    _print_report(fp_plan, missing_plan)

    if not apply:
        print("\nDry run: nothing written. Re-run with --apply to write (a backup is made first).")
        return 0

    to_write = []
    if fp_plan["changed"]:
        to_write.append((FINGERPRINTS_FILE, fp_plan["new_entries"]))
    if missing_plan["changed"]:
        to_write.append((MISSING_FILE, missing_plan["new_entries"]))
    if not to_write:
        print("\nNothing to change. No backup made, nothing written.")
        return 0

    backup_dir = _backup(data_dir, [name for name, _ in to_write])
    print(f"\nBackup written to: {backup_dir}")
    for name, data in to_write:
        _write_json_atomic(data_dir / name, data)
        print(f"Wrote {data_dir / name}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="VinylSpin AppData cleanup (dry run by default).")
    parser.add_argument("--apply", action="store_true", help="write changes (default is a dry run)")
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=None,
        help="data folder (default: %%APPDATA%%\\VinylSpin)",
    )
    args = parser.parse_args(argv)

    data_dir = args.data_dir or (Path(os.environ.get("APPDATA", Path.home())) / "VinylSpin")
    return run(data_dir, apply=args.apply)


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    sys.exit(main())
