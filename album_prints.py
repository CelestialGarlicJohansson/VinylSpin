"""Learned albums: recognizes a track, and the position in it, from fingerprints saved on an earlier play.

For DJ mixes and bootlegs that Shazam does not know. A fingerprint is a list of peak pairs: two loud points in
the spectrum and the time between them. Many pairs that agree on one position in a track are a match, even with
noise or at another volume. One file per release holds the pairs of each learned track. Audio is never saved.

The user can pick the folder, so it can be on a drive that is not connected. Then nothing is known and nothing is
saved until the folder is back: saving into it unread would replace a whole album by one track.
No network, UI, or engine imports.
"""
from __future__ import annotations

import filecmp
import math
import os
import shutil
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from scipy.fft import rfft
from scipy.ndimage import maximum_filter
from scipy.signal import resample_poly

VERSION = 1
RATE = 11025  # Everything above 5.5 kHz is dropped.
WINDOW = 1024
HOP = 512
FRAME_SEC = HOP / RATE
PEAK_AREA = (9, 25)  # A peak is the loudest point within this many frames and frequency bins.
PEAK_FLOOR_DB = 65.0  # Points this far below the loudest one are ignored.
SILENT_DB = -20.0  # Loudest point of a recording that holds only silence.
FAN = 5  # Each peak is paired with this many following peaks.
MAX_GAP = 64  # Frames between the two peaks of a pair.
CHUNK = 4096  # Frames per FFT batch, to limit memory.

SHIFTS = (0, 128, 256, 384)  # A snippet is analyzed at four offsets, or its score depends on how frames line up.

MIN_SCORE = 65  # Agreeing pairs for a match. Tests: unknown music up to 45, right tracks with noise and wrong speed from 85.
MIN_LEAD = 2.0  # The best track must score this many times higher than any other.
CLOSE_SCORE = 0.4  # Share of the best score that makes an expected position or a preferred copy as good.
EXPECT_FRAMES = 32  # How far (1.5 s) the expected position may be off.
SPEEDS = [1 + s * d / 1000 for d in range(2, 13, 2) for s in (1, -1)]  # A turntable may be off by 1.2%.
MIN_PAIRS = 100  # A track with fewer pairs is too quiet or too short to learn.
CHANGE_SEC = 3.0  # Two learned neighbours this close to following each other are one track change.
SPACE = 600  # Empty frames between tracks, so a snippet can start before one and still count for it.
LOOK_AGAIN_SEC = 30.0  # How often to look for a missing folder: a dead network drive takes seconds to answer.


@dataclass(frozen=True)
class Found:
    release_id: int
    index: int  # Track number within the release.
    title: str
    position: float  # Seconds into the track where the snippet starts (negative: before it).
    score: int
    second: int  # Best score of any other track.
    speed: float = 1.0
    expected: bool = False  # It fits the position the caller expected.

    @property
    def sure(self) -> bool:
        return self.score >= MIN_SCORE and (self.expected or self.score >= MIN_LEAD * self.second)


def resample(samples: np.ndarray, rate: int = 44100) -> np.ndarray:
    x = np.asarray(samples).reshape(-1)
    x = x.astype(np.float32) / (32768.0 if x.dtype == np.int16 else 1.0)
    return resample_poly(x, 1, rate // RATE).astype(np.float32)


def prints(audio: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Peak pairs of mono audio at ``RATE``: (codes, frame each pair starts in)."""
    none = np.zeros(0, np.uint32), np.zeros(0, np.int32)
    if audio.size < WINDOW:
        return none
    frames = np.lib.stride_tricks.sliding_window_view(audio, WINDOW)[::HOP]
    window = np.hanning(WINDOW).astype(np.float32)
    level = np.concatenate([
        20 * np.log10(np.abs(rfft(frames[i : i + CHUNK] * window, axis=1))[:, : WINDOW // 2] + 1e-6)
        for i in range(0, len(frames), CHUNK)
    ]).astype(np.float32)
    loudest = float(level.max())
    if loudest < SILENT_DB:
        return none
    peaks = (level == maximum_filter(level, size=PEAK_AREA)) & (level > loudest - PEAK_FLOOR_DB)
    peaks[:, :4] = False  # Rumble and mains hum.
    t, f = np.nonzero(peaks)
    codes, times = [], []
    for k in range(1, FAN + 1):
        gap = t[k:] - t[:-k]
        ok = (gap > 0) & (gap < MAX_GAP)
        codes.append(((f[:-k] << 15) | (f[k:] << 6) | gap)[ok])
        times.append(t[:-k][ok])
    return np.concatenate(codes).astype(np.uint32), np.concatenate(times).astype(np.int32)


class Take:
    """The sound of one track while it plays. Kept in memory only, until its fingerprints are made."""

    def __init__(self, match: dict, clock, index: int, offset: float):
        self.match, self.clock, self.index = match, clock, index
        self.offset = offset  # Seconds into the track where the sound starts.
        self.size = 0
        self._blocks: list[np.ndarray] = []

    def add(self, samples: np.ndarray) -> None:
        """``samples``: float audio at 44.1 kHz."""
        if self.offset < 0:
            skip = min(samples.size, int(-self.offset * 44100) + 1)
            samples, self.offset = samples[skip:], min(0.0, self.offset + skip / 44100)
        self._blocks.append((np.clip(samples, -1, 1) * 32767).astype(np.int16))
        self.size += samples.size

    def end(self) -> float:
        """Seconds into the track where the sound ends."""
        return self.offset + self.size / 44100

    def prints(self, seconds: float) -> tuple[np.ndarray, np.ndarray]:
        """Fingerprints of the track, which is ``seconds`` long."""
        audio = np.concatenate(self._blocks)[: max(0, int((seconds - self.offset) * 44100))]
        codes, times = prints(resample(audio))
        return codes, times + round(self.offset / FRAME_SEC)


class _Album:
    """One release: the titles of all its tracks and the pairs of the learned ones."""

    def __init__(self, titles: list[str]):
        self.titles = titles
        self.tracks: dict[int, tuple[np.ndarray, np.ndarray, float]] = {}  # index -> codes, times, seconds
        self._index: tuple | None = None

    def put(self, index: int, codes: np.ndarray, times: np.ndarray, seconds: float) -> None:
        self.tracks[index] = (codes, times, seconds)
        self._index = None

    def search(self, codes: np.ndarray, times: np.ndarray) -> tuple:
        """How many pairs agree on each position: (track numbers, first frame of each, counts, first offset)."""
        if self._index is None:
            order = sorted(self.tracks)
            starts, at = [], 0
            for i in order:
                starts.append(at)
                at += int(self.tracks[i][1].max(initial=0)) + SPACE
            all_codes = np.concatenate([self.tracks[i][0] for i in order])
            all_times = np.concatenate([self.tracks[i][1] + s for i, s in zip(order, starts)])
            by_code = np.argsort(all_codes, kind="stable")
            self._index = order, np.array(starts), all_codes[by_code], all_times[by_code]
        order, starts, all_codes, all_times = self._index
        lo = np.searchsorted(all_codes, codes, "left")
        n = np.searchsorted(all_codes, codes, "right") - lo
        if not n.sum():
            return order, starts, np.zeros(1, int), 0
        first = np.r_[0, np.cumsum(n)[:-1]]
        hits = np.repeat(lo - first, n) + np.arange(n.sum())
        offsets = all_times[hits] - np.repeat(times, n)
        low = int(offsets.min())
        counts = np.bincount(offsets - low)
        return order, starts, counts + np.r_[counts[1:], 0], low  # A position can fall between two frames.


def _read(path: Path) -> _Album | None:
    """One album file, or None when it is damaged or from another version: an album that was not learned."""
    try:
        with np.load(path, allow_pickle=False) as data:
            if int(data["version"]) != VERSION:
                return None
            album = _Album([str(t) for t in data["titles"]])
            for i in data["learned"].tolist():
                album.put(i, data[f"c{i}"], data[f"t{i}"].astype(np.int32), float(data[f"s{i}"]))
            return album if album.tracks else None
    except Exception:  # noqa: BLE001
        return None


def _read_all(folder: Path) -> dict[int, _Album]:
    """Every album in a folder. Only files named after a release number are ours."""
    found = {int(p.stem): _read(p) for p in folder.glob("*.npz") if p.stem.isascii() and p.stem.isdigit()}
    return {rid: album for rid, album in found.items() if album}


def _keep_aside(path: Path) -> Path:
    """A free name next to ``path`` for a version that is not used: 3353.npz.bak, 3353.npz.bak2, ..."""
    n = 1
    while (aside := path.with_name(f"{path.name}.bak{n if n > 1 else ''}")).exists():
        n += 1
    return aside


class AlbumPrints:
    """The learned albums on disk, loaded on first use. Safe to call from several threads."""

    def __init__(self, folder, picked: bool = False):
        """``picked``: the user chose this folder, so it is never created here. If it is gone, its drive is."""
        self._folder = Path(folder)
        self._picked = picked
        self._lock = threading.RLock()
        self._albums: dict[int, _Album] | None = None
        self._looked_at = -math.inf
        self.available = True  # False: the picked folder was not there at the last look.

    @property
    def folder(self) -> Path:
        return self._folder

    def preload(self) -> None:
        self._look(now=True)
        with self._lock:
            self._load()

    def _look(self, now: bool = False) -> None:
        """Is a picked folder there? Can take seconds, so never while holding the lock or from ``lengths``."""
        if not self._picked or self._albums is not None:
            return
        if now or time.monotonic() - self._looked_at >= LOOK_AGAIN_SEC:
            folder = self._folder
            there = folder.is_dir()
            with self._lock:
                if folder == self._folder:
                    self._looked_at, self.available = time.monotonic(), there

    def _path(self, release_id) -> Path:
        return self._folder / f"{int(release_id)}.npz"

    def _load(self) -> dict[int, _Album]:
        if self._albums is None:
            if self._picked and (not self.available or self._looked_at < 0):
                return {}  # Not remembered: it only means that nobody has seen the folder yet.
            self._albums = _read_all(self._folder)
        return self._albums

    def _album(self, release_id, titles: list[str]) -> _Album | None:
        """The learned album, unless its tracklist changed on Discogs since (then track numbers may be wrong)."""
        album = self._load().get(int(release_id))
        return album if album and album.titles == list(titles) else None

    def lengths(self, release_id, titles: list[str]) -> dict[int, float]:
        """Seconds of each learned track, by track number."""
        with self._lock:
            album = self._album(release_id, titles)
            return {i: t[2] for i, t in album.tracks.items()} if album else {}

    def add(self, release_id, titles: list[str], index: int, codes, times, seconds: float) -> bool:
        """Save one track. False when there is too little in it to recognize it by."""
        if len(codes) < MIN_PAIRS:
            return False
        self._look(now=True)
        with self._lock:
            self._load()
            if self._albums is None:
                raise FileNotFoundError(f"the folder {self._folder} is not available")
            old = self._album(release_id, titles)
            album = _Album(list(titles))
            for i, track in (old.tracks if old else {}).items():
                album.put(i, *track)
            album.put(index, codes, times, float(seconds))
            data = {"version": VERSION, "titles": np.array(album.titles, dtype=str), "learned": np.array(sorted(album.tracks))}
            for i, (c, t, s) in album.tracks.items():
                data[f"c{i}"], data[f"t{i}"], data[f"s{i}"] = c, t.astype(np.uint16), s
            if not self._picked:
                self._folder.mkdir(parents=True, exist_ok=True)
            tmp = self._path(release_id).with_suffix(".tmp")
            with tmp.open("wb") as f:
                np.savez(f, **data)
            os.replace(tmp, self._path(release_id))  # Never half a file.
            self._load()[int(release_id)] = album
            return True

    def forget(self, release_id) -> bool:
        with self._lock:
            known = self._load().pop(int(release_id), None) is not None
            path = self._path(release_id)
            known = known or path.exists()
            path.unlink(missing_ok=True)
            return known

    def move(self, folder, picked: bool, save) -> tuple[int, list[int]]:
        """Use another folder from now on and bring the learned albums along.

        ``save`` stores the new setting. It runs when every copy was read back, and the old files go only after it.
        On an error (raised) the old folder stays in use, and the new one is put back as it was. When both folders
        have an album, the one with more learned tracks is used and the other is kept as ``.bak``.
        Returns (albums brought along, releases that were in both folders).
        """
        new, undo, moved, both = Path(folder), [], [], []
        self._look(now=True)
        with self._lock:
            if not picked:
                new.mkdir(parents=True, exist_ok=True)
            if not new.is_dir():
                raise FileNotFoundError(f"The folder {new} does not exist.")
            with tempfile.TemporaryFile(dir=new):
                pass  # It can be written to.
            here = self._folder.is_dir()
            same = here and os.path.samefile(self._folder, new)
            try:
                for rid in sorted(_read_all(self._folder)) if here and not same else ():
                    source, target = self._path(rid), new / f"{rid}.npz"
                    album, there = _read(source), _read(target)
                    if target.exists() and filecmp.cmp(source, target, shallow=False):
                        moved.append(source)
                        continue
                    if target.exists():
                        both.append(rid)
                        aside = _keep_aside(target)
                        if there and len(there.tracks) >= len(album.tracks):
                            target = aside  # The version that is there already is used.
                        else:
                            os.replace(target, aside)
                            undo.append(lambda a=aside, t=target: os.replace(a, t))
                    undo.append(lambda t=target: t.unlink(missing_ok=True))
                    shutil.copyfile(source, target)
                    copy = _read(target)
                    if copy is None or copy.tracks.keys() != album.tracks.keys():
                        raise OSError(f"{source.name} could not be copied to {new}.")
                    moved.append(source)
                albums = _read_all(new)
                save()
            except BaseException:
                for step in reversed(undo):
                    try:
                        step()
                    except OSError:
                        pass  # Go on with the rest.
                raise
            self._folder, self._picked, self._albums = new, picked, albums
            self._looked_at, self.available = time.monotonic(), True
            for source in moved:
                try:
                    source.unlink()
                except OSError:
                    pass  # In use by another program. An extra copy does no harm.
        return len(moved), both

    def match(self, audio: np.ndarray, prefer=(), expect: tuple | None = None, any_speed: bool = False) -> Found | None:
        """The learned track that sounds most like ``audio`` (mono at ``RATE``). Check ``sure`` before using it.

        ``prefer``: release ids to pick, in this order, when the same track is on several releases.
        ``expect``: (release id, track number, position). If the music fits there it is the answer, whatever else it
        resembles: loops repeat, and in a mix the track before plays on.
        ``any_speed``: also try other playing speeds when the normal one is not sure.
        """
        self._look()
        with self._lock:
            albums = dict(self._load())
        if not albums:
            return None
        best = self._match(albums, audio, 1.0, prefer, expect)
        if any_speed and not (best and best.sure):
            at = np.arange(audio.size)
            for speed in SPEEDS:
                found = self._match(albums, np.interp(np.arange(0, audio.size - 1, speed), at, audio), speed, prefer, expect)
                if found and (best is None or found.score > best.score):
                    best = found
        return best

    @staticmethod
    def _match(albums: dict, audio: np.ndarray, speed: float, prefer, expect) -> Found | None:
        audio = np.asarray(audio, dtype=np.float32)
        codes, times = map(np.concatenate, zip(*(prints(audio[s:]) for s in SHIFTS)))
        if not codes.size:
            return None
        rows = []  # (score, release id, track number, title, offset in frames)
        there = None  # The same for the expected position, with the score there in front.
        for rid, album in albums.items():
            order, starts, counts, low = album.search(codes, times)
            edges = np.clip(np.r_[starts - SPACE // 2 - low, len(counts) + SPACE], 0, len(counts))
            for k, i in enumerate(order):
                part = counts[edges[k] : edges[k + 1]]
                if not part.size:
                    continue
                at = int(part.argmax())
                score = int(part[at])
                shift = int(edges[k]) + low - int(starts[k])
                if expect and expect[:2] == (rid, i):
                    want = int(expect[2] / FRAME_SEC) - shift
                    near = part[max(0, want - EXPECT_FRAMES) : max(0, want + EXPECT_FRAMES)]
                    if near.size:
                        spot = max(0, want - EXPECT_FRAMES) + int(near.argmax())
                        there = (int(near.max()), score, rid, i, album.titles[i], spot + shift)
                rows.append((score, rid, i, album.titles[i], at + shift))
        if not rows:
            return None
        top = max(rows, key=lambda r: r[0])
        if there and there[0] >= CLOSE_SCORE * top[0]:
            _, score, rid, i, title, offset = there
            second = max((r[0] for r in rows if r[1:3] != (rid, i)), default=0)
            return Found(rid, i, title, offset * FRAME_SEC, score, second, speed, expected=True)
        rank = {rid: n for n, rid in enumerate(dict.fromkeys(prefer))}
        same = [r for r in rows if r is top or r[1] != top[1] and r[3] == top[3] and r[0] >= CLOSE_SCORE * top[0]]
        score, rid, i, title, offset = min(same, key=lambda r: (rank.get(r[1], len(rank)), -r[0]))

        def is_rival(r) -> bool:
            if r[1] != rid:
                return r[3] != title  # Another copy of the same track.
            if abs(r[2] - i) != 1:
                return r[2] != i
            # The snippet runs across a track change: the neighbour is heard too, and is no other answer.
            first, ends_at, starts_at = (r[2], r[4], offset) if r[2] < i else (i, offset, r[4])
            return abs((ends_at - starts_at) * FRAME_SEC - albums[rid].tracks[first][2]) > CHANGE_SEC

        second = max((r[0] for r in rows if is_rival(r)), default=0)
        return Found(rid, i, title, offset * FRAME_SEC, score, second, speed)
