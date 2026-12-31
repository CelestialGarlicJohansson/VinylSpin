"""Import this before ``vinyl_gui`` in a test: it keeps the tests away from the user's keys, files, and accounts.

``vinyl_gui`` copies ``.env`` and the caches from the current folder when its data folder is new, and the current folder
is usually the project with the real ones. So the tests move to an empty folder, and only this PC can be reached.
"""
import atexit
import os
import shutil
import socket
import tempfile

KEYS = (
    "DISCOGS_USERNAME", "DISCOGS_TOKEN", "LISTENBRAINZ_TOKEN", "LASTFM_USERNAME", "LASTFM_API_KEY", "LASTFM_API_SECRET",
    "LASTFM_SESSION_KEY",
)
THIS_PC = (None, "", "localhost", "127.0.0.1", "::1")

_home = os.getcwd()
_empty = tempfile.mkdtemp(prefix="vinylspin_test_cwd_")
_data = os.environ.get("APPDATA", "")
_look_up = socket.getaddrinfo


def _only_this_pc(host, *args, **kwargs):
    if (host.decode() if isinstance(host, bytes) else host) not in THIS_PC:
        raise OSError(f"a test tried to reach {host}")
    return _look_up(host, *args, **kwargs)


def _clean_up() -> None:
    os.chdir(_home)
    shutil.rmtree(_empty, ignore_errors=True)
    if os.path.basename(_data).startswith("vinylspin_"):  # Made by the test, never the real one.
        shutil.rmtree(_data, ignore_errors=True)


for _key in KEYS:
    os.environ.pop(_key, None)
os.chdir(_empty)
socket.getaddrinfo = _only_this_pc
atexit.register(_clean_up)
