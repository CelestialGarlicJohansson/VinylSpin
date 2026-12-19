"""Per-run session log: every status log line is also appended to a UTF-8 text file on disk.

One file is created per app start under ``%APPDATA%\\VinylSpin\\logs``. Writing is best effort:
a failed write must never stop the listen loop.
"""
from __future__ import annotations

import os
import threading
from datetime import datetime
from pathlib import Path

_lock = threading.RLock()
_path: Path | None = None


def logs_dir() -> Path:
    return Path(os.getenv("APPDATA", Path.home())) / "VinylSpin" / "logs"


def session_filename(now: datetime) -> str:
    return f"session-{now.strftime('%Y%m%d-%H%M%S')}.txt"


def format_line(time_str: str, message: str) -> str:
    return f"{time_str} {message}"


def current_path() -> Path:
    """The session file for this process. Created on first use; the same path is returned after that."""
    global _path
    with _lock:
        if _path is None:
            folder = logs_dir()
            folder.mkdir(parents=True, exist_ok=True)
            _path = folder / session_filename(datetime.now())
        return _path


def write(time_str: str, message: str) -> None:
    """Append one line to the session file as UTF-8. Never raises."""
    try:
        with _lock:
            path = current_path()
            with path.open("a", encoding="utf-8", newline="\n") as f:
                f.write(format_line(time_str, message) + "\n")
    except OSError:
        pass


def reset_for_tests() -> None:
    global _path
    with _lock:
        _path = None
