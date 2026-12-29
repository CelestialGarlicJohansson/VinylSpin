"""The sound inputs of this PC: which ones there are, which one is chosen, and whose turn it is to use it.

PortAudio makes its list of inputs once and numbers them. The numbers move when something is plugged in or unplugged,
or when Windows gets another default input, and an old number then opens the wrong device. So the choice is kept by
name and looked up in an up-to-date list before an input is opened. PortAudio can only make a new list while no input
is open: whoever does one of the two holds the lock.
"""
from __future__ import annotations

import contextlib
import ctypes
import math
import os
import threading
import time
from ctypes import wintypes

from dotenv import set_key

import vinyl_gui as vg
from engine_helpers import choose_input, find_input, group_inputs, missing_input, same_device

SAVED_AS = "AUDIO_DEVICE_NAME"  # Id of the chosen input, in the environment and in the .env file.
NEW_LIST_SEC = 10.0  # While an input does not work, make a new list at most this often.
LET_GO_SEC = 10.0  # Do without a new list if the open input is not closed by then.

NO_INPUTS = "Windows has no sound input. Connect one, or turn one on in the Windows sound settings."
NOT_CONNECTED = "The input '{}' is not connected. Plug it in, or choose another one. Listening goes on once it is there."
NOT_WORKING = (
    "The input '{}' does not work ({}). Another program may be using it, or Windows may block it (Windows Settings > "
    "Privacy > Microphone). VinylSpin keeps trying."
)


class TryAgain(vg.InputError):
    """The input failed, but it may work right away: there is another way to open it, or Windows' list has changed."""


class _Caps(ctypes.Structure):  # WAVEINCAPSW
    _fields_ = [
        ("maker", wintypes.WORD), ("product", wintypes.WORD), ("version", wintypes.UINT), ("name", wintypes.WCHAR * 32),
        ("formats", wintypes.DWORD), ("channels", wintypes.WORD), ("reserved", wintypes.WORD),
    ]


def windows_inputs() -> list[str]:
    """Names of the inputs Windows has right now, in the order PortAudio numbers them. Takes less than 1 ms."""
    winmm, caps, names = ctypes.windll.winmm, _Caps(), []
    for i in range(winmm.waveInGetNumDevs()):
        found = winmm.waveInGetDevCapsW(ctypes.c_size_t(i), ctypes.byref(caps), ctypes.sizeof(caps)) == 0
        names.append(caps.name if found else "")
    return names


class AudioInputs:
    def __init__(self, log, on_change) -> None:
        self._log = log
        self._on_change = on_change  # Called when a new list differs from the one before.
        self._lock = threading.Lock()  # Held while an input is open, and while a list is made.
        self._let_go = threading.Event()  # Somebody wants a new list, so the open input has to be closed.
        self._rows: list[dict] | None = None
        self._seen: list[str] = []  # What Windows had when the list was made.
        self._beside: set[str] | None = None  # Ids of all inputs when the chosen one was last there.
        self._new_list_at = 0.0  # Make a new list before opening an input from this time on, whatever Windows has.
        self._used = ""  # Id of the input last asked for.
        self._outdated: bool | None = None  # Did Windows' list change before that input was open? None = not checked.
        self._named = ""  # Id of the input last named in the log.
        self._failed: set[str] = set()  # Windows' sound systems through which that input did not work.
        self._said: set[str] = set()  # Log lines about it, which need no repeating.

    # ---- the list and the choice ------------------------------------------------------------------
    def rows(self) -> list[dict]:
        if self._rows is None:
            with self._lock:
                if self._rows is None:
                    self._try_new_list(restart=False)  # PortAudio has only just started.
        return self._rows

    def _find(self, rows: list[dict], saved: str) -> dict | None:
        """The row of the chosen input, or None if it is not connected."""
        if saved:
            row = find_input(rows, saved)
            if row is not None:
                self._beside = {r["id"] for r in rows}
            elif self._beside is not None:
                # A name given in Windows belongs to one USB port. In another one, the input appears under the name it
                # had at first. One that was there all the time is another input of the same device.
                new = [r for r in rows if r["id"] not in self._beside and same_device(r["id"], saved)]
                row = new[0] if len(new) == 1 else None
            return row
        number = os.getenv("AUDIO_DEVICE_INDEX", "").strip()  # How the choice was saved up to version 1.2.
        return next((r for r in rows if number in [str(n) for _, n in r["ways"]]), None) or choose_input(rows)

    def state(self) -> dict:
        """For the page. A chosen input that is not connected is listed too, so that no other one looks chosen."""
        rows, saved = self.rows(), os.getenv(SAVED_AS, "")
        row = self._find(rows, saved)
        if row is None and saved:
            return {"items": [missing_input(saved), *rows], "selected": saved}
        return {"items": rows, "selected": row["id"] if row else ""}

    def choose(self, input_id: str) -> dict | None:
        """Use this input from now on. An open one is given up for it, see ``interrupted``."""
        row = next((r for r in self.rows() if r["id"] == input_id), None)
        if row is not None:
            self._save(input_id)
        return row

    def _save(self, input_id: str) -> None:
        os.environ[SAVED_AS] = input_id
        try:
            set_key(str(vg.ENV_PATH), SAVED_AS, input_id)
        except OSError as e:
            self._log(f"[Audio] Could not save the chosen input: {e}")

    # ---- a new list ---------------------------------------------------------------------------------
    def changed(self) -> bool:
        """Something was plugged in or unplugged since the list was made."""
        return windows_inputs() != self._seen

    def expire(self) -> None:
        """Make a new list before the next input is opened."""
        self._new_list_at, self._named = 0.0, ""

    def rescan(self) -> None:
        """Make a new list now. An open input is given up for that, see ``interrupted``."""
        give_up = time.monotonic() + LET_GO_SEC
        self._let_go.set()
        while not self._lock.acquire(timeout=0.1):
            if time.monotonic() > give_up:
                self._let_go.clear()
                self._log("[Audio] Could not look for new inputs, because the current one does not respond.")
                return
            self._let_go.set()  # Somebody else's rescan may have cleared it.
        try:
            self._let_go.clear()
            self._try_new_list()
        finally:
            self._lock.release()

    def _try_new_list(self, restart: bool = True) -> None:
        try:
            self._new_list(restart)
        except vg.InputError as e:
            self._log(f"[Audio] {e}")

    def _new_list(self, restart: bool = True) -> None:
        """Needs the lock. PortAudio only looks for inputs when it starts."""
        before, rows = self._rows, []
        self._new_list_at, self._seen = math.inf, windows_inputs()
        self._failed.clear()
        try:
            if restart:
                if vg.sd._initialized:  # Not after a start that failed.
                    vg.sd._terminate()
                vg.sd._initialize()
            rows = group_inputs(vg.get_input_devices())
        except Exception as e:  # noqa: BLE001 - whatever a driver does here, the next list may be fine.
            self._new_list_at = 0.0
            raise vg.InputError(f"Could not list the sound inputs: {e}") from e
        finally:
            self._rows = rows
            if before is not None and rows != before:
                self._on_change()

    def _doubt(self) -> None:
        """An input failed, so the list may be wrong even if Windows reports no change."""
        self._new_list_at = min(self._new_list_at, time.monotonic() + NEW_LIST_SEC)

    # ---- using the chosen input ---------------------------------------------------------------------
    @contextlib.contextmanager
    def use(self):
        """Take the chosen input until the block ends, and give its row with the number to open. Raises vg.InputError
        with the reason if it is not connected or fails inside the block, or TryAgain."""
        while self._let_go.is_set():
            time.sleep(0.02)  # Whoever wants a new list goes first.
        with self._lock:
            row = self._look_up()
            (system, number), *others = [way for way in row["ways"] if way[0] not in self._failed]
            try:
                yield row | {"index": number}
            except (vg.InputError, vg.sd.PortAudioError) as e:
                if self.changed():
                    raise TryAgain(str(e)) from e  # Probably unplugged.
                if others:
                    self._failed.add(system)
                    self._say_once(f"[Audio] '{row['label']}' does not work through {system} ({e}). Trying {others[0][0]}.")
                    raise TryAgain(str(e)) from e
                self._failed.clear()
                self._doubt()
                raise vg.InputError(NOT_WORKING.format(row["label"], e)) from e

    def _say_once(self, line: str) -> None:
        if line not in self._said:
            self._said.add(line)
            self._log(line)

    def interrupted(self) -> bool:
        """The input in use has to be given up: another one was chosen, or somebody wants a new list. Or something was
        plugged in between looking up the number and opening it, so that the number may have opened another input."""
        if self._outdated is None:
            self._outdated = self.changed()
        return self._outdated or self._let_go.is_set() or os.getenv(SAVED_AS, "") != self._used

    def _look_up(self) -> dict:
        self._used = saved = os.getenv(SAVED_AS, "")
        self._outdated = None
        if self.changed() or time.monotonic() >= self._new_list_at:
            self._new_list()
        row = self._find(self._rows, saved)
        if row is None:
            self._doubt()
            self._named = ""
            raise vg.InputError(NOT_CONNECTED.format(missing_input(saved)["name"]) if saved else NO_INPUTS)
        if saved and row["id"] != saved:
            self._log(f"[Audio] '{missing_input(saved)['name']}' is now called '{row['label']}' in Windows (another USB port?).")
        if row["id"] != saved and os.getenv(SAVED_AS, "") == saved:
            self._save(row["id"])  # Chosen by the app, saved as a number, or renamed by Windows. From now on it stays.
        self._used = row["id"]
        self._beside = {r["id"] for r in self._rows}
        if row["id"] != self._named:
            self._named = row["id"]
            self._failed.clear()
            self._said.clear()
            self._log(f"[Audio] Using {row['label']}.")
        return row
