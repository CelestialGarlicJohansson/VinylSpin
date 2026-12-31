"""The tempo of what is playing, in beats per minute (no threads, audio input, or UI).

A beat makes the spectrum jump. ``estimate`` measures those jumps every 5 ms and looks for the spacing at which they
repeat. The speed is the one heard, so it follows the pitch fader of the turntable.

The same music can be counted at 87 or at 174 beats per minute, and no measurement can tell which one a person would
say. So a tempo is a ``Tempo``: counted slowly, with a guess whether twice as fast is meant. The user has the last word.
"""
from __future__ import annotations

import math
import threading
from collections import deque
from typing import NamedTuple

import numpy as np

SLOWEST, FASTEST = 70.0, 180.0
USUAL = 125.0  # When both ways of counting fit, the one closer to this is more likely.
WINDOW_SEC = 12.0  # How much sound a reading looks at...
LEAST_SEC = 8.0  # ...and at least needs.
EVERY_SEC = 2.0  # Time between two readings.
RATE = 22050  # About the sample rate that is looked at. More adds nothing.
STEP_SEC = 0.005
WINDOW_HALF_SEC = 0.023  # Shorter ones make mains hum (50 Hz) flicker like a beat.
BANDS = ((0, 150), (150, 2000), (2000, 8000))  # Kick, snare and voices, hi-hats (Hz).
BEATS = ((1, 0.6), (2, 0.6), (4, 1.2), (8, 1.0), (16, 0.6))  # How much a repeat after so many beats counts: bars most.
MIN_JUMP = 0.012  # A band that changes less than this has no beat in it.
MIN_BANDS = 2  # A drum is heard in more than one band. Mains hum and held bass notes flicker in one.
MIN_REPEAT = 0.15  # How well the jumps have to repeat, from 0 to 1.
STILL_REPEAT = 0.08  # Enough to confirm a tempo that is known already, such as in a breakdown.
FLICKER_SEC = 0.07  # No beat repeats this fast. Mains hum does.
SAME = 0.015  # Two readings this close (1.5%) agree.
FORGET_SEC = 20.0  # Without a beat for this long, there is no tempo any more...
FAINT_SEC = 90.0  # ...and neither if it was only faint for this long. That covers most breakdowns.


class Tempo(NamedTuple):
    slow: float  # From 70 to 140.
    fast: bool  # Counting twice as fast fits better.

    def can_flip(self) -> bool:
        """Do both ways of counting make sense?"""
        return 2 * self.slow <= FASTEST

    def bpm(self, count: str = "") -> float:
        """The number to show. ``count`` is how the user wants it counted: "slow", "fast", or "" to go by the guess."""
        fast = count == "fast" or count != "slow" and self.fast
        return self.slow * 2 if fast and self.can_flip() else self.slow


def _agree(a: float, b: float) -> bool:
    """The same tempo? 70 and 139.9 are, counted differently."""
    apart = abs(math.log2(a / b))
    return min(apart, 1 - apart) <= math.log2(1 + SAME)


def _counted_like(tempo: Tempo, known: Tempo) -> Tempo:
    """The same number, with ``slow`` as in ``known``: 139.9 is 69.95 counted fast, if it was 70.1 before."""
    octave = round(math.log2(known.slow / tempo.slow))
    return Tempo(tempo.slow * 2**octave, octave < 0) if octave else tempo


def _median(tempos: list[Tempo]) -> Tempo:
    ordered = sorted(tempos)
    return Tempo(ordered[len(ordered) // 2].slow, 2 * sum(t.fast for t in tempos) > len(tempos))


def _jumps(samples: np.ndarray, rate: float) -> list[np.ndarray]:
    """How much louder each band gets from one step to the next."""
    size, hop = 2 * round(rate * WINDOW_HALF_SEC), round(rate * STEP_SEC)
    frames = np.lib.stride_tricks.sliding_window_view(samples, size)[::hop]
    spectrum = np.abs(np.fft.rfft(frames * np.hanning(size).astype(np.float32), axis=1))
    spectrum = np.log1p(100 * spectrum / (spectrum.max() + 1e-9))
    rise = np.maximum(0, np.diff(spectrum, axis=0))
    hz = np.fft.rfftfreq(size, 1 / rate)
    return [rise[:, (hz >= low) & (hz < high)].mean(axis=1) for low, high in BANDS]


def _repeat(jump: np.ndarray) -> np.ndarray:
    """How alike the jumps are after 0, 1, 2... steps."""
    jump = np.maximum(0, jump - np.convolve(jump, np.ones(81) / 81, "same"))
    jump -= jump.mean()
    same = np.fft.irfft(np.abs(np.fft.rfft(jump, 2 * jump.size)) ** 2)[: jump.size] / np.arange(jump.size, 0, -1)
    return same / (same[0] or 1)


def _best(repeat: np.ndarray, steps_per_min: float) -> tuple[Tempo, float, bool]:
    """The tempo that fits best, how well it fits, and whether it can be a beat at all."""

    def score(tempos: np.ndarray) -> np.ndarray:
        total, weights = np.zeros_like(tempos), np.zeros_like(tempos)
        for beats, weight in BEATS:
            steps = steps_per_min / tempos * beats
            fits = steps < repeat.size * 0.8
            total[fits] += weight * np.interp(steps[fits], np.arange(repeat.size), repeat)
            weights[fits] += weight
        return total / weights

    # Together, because 116 also fits music at 174 (two of its beats are three of the music), but 232 does not.
    slow = np.arange(SLOWEST, 2 * SLOWEST, 0.05)
    as_slow, as_fast = score(slow), score(2 * slow)
    best = int(np.argmax(as_slow + as_fast))
    fit = float(as_slow[best])
    usual = np.exp(-0.5 * np.log2(np.array([1, 2]) * slow[best] / USUAL) ** 2)
    tempo = Tempo(float(slow[best]), bool(as_fast[best] * usual[1] > as_slow[best] * usual[0]))

    # A scratch that clicks once per turn repeats after a bar, but never in between: 133.3 at 33 rpm, 90 at 45 rpm.
    half, one, two = np.interp(steps_per_min / tempo.slow * np.array([0.5, 1, 2]), np.arange(repeat.size), repeat)
    beats = two >= 0.4 * fit and max(half, one) >= 0.15 * fit
    # Hum goes up and down within a few steps. After a single jump it only goes down.
    first = repeat[1 : round(FLICKER_SEC / STEP_SEC) + 1]
    hum = (first - np.minimum.accumulate(first)).max() >= fit
    return tempo, fit, bool(beats and not hum)


def read(samples: np.ndarray, rate: float) -> tuple[Tempo | None, list[Tempo]]:
    """The tempo of a few seconds of mono sound, or None without a clear beat. And all guesses that are too weak to show,
    but enough to say that a tempo goes on."""
    samples = np.asarray(samples, dtype=np.float32).reshape(-1)
    if samples.size < LEAST_SEC * rate or not samples.any():
        return None, []
    jumps, steps_per_min = _jumps(samples, rate), 60 * rate / round(rate * STEP_SEC)
    repeats = [_repeat(jump) for jump in jumps]
    guesses = [_best(repeat, steps_per_min) for repeat in (*repeats, np.mean(repeats, axis=0))]
    lively = [repeat for repeat, jump in zip(repeats, jumps) if jump.std() >= MIN_JUMP]
    found = None
    if len(lively) >= MIN_BANDS:
        tempo, fit, is_beat = _best(np.mean(lively, axis=0), steps_per_min)
        found = tempo if fit >= MIN_REPEAT and is_beat else None
    return found, [tempo for tempo, fit, is_beat in guesses if fit >= STILL_REPEAT and is_beat]


def estimate(samples: np.ndarray, rate: float) -> Tempo | None:
    return read(samples, rate)[0]


class TempoMeter:
    """Takes the sound as it comes in, and knows the tempo now and at any time before."""

    def __init__(self) -> None:
        self._lock = threading.Lock()  # The sound comes from the audio thread.
        self._blocks: deque = deque()
        self._size = 0
        self._new = False  # Sound came in since the last reading.
        self._rate = 44100.0
        self._last: Tempo | None = None  # The latest reading, right or wrong.
        self._recent: deque = deque(maxlen=3)  # The latest ones that agree. Their middle one is shown.
        self._seen_at = 0.0
        self._clear_at, self._clear = 0.0, None  # The latest reading that was not faint.
        self._votes = 0  # Above 0: most readings of this tempo said to count it fast.
        self._history: list[tuple[float, Tempo]] = []

    def forget(self) -> None:
        """Other music follows, or none. What was measured before is kept. Not for a break in the same music, such as
        between two samples: a break only moves the beat, and the tempo is still found across one or two of them."""
        with self._lock:
            self._blocks.clear()
            self._size, self._new = 0, False
        self._last = self._clear = None
        self._recent.clear()

    def add(self, block: np.ndarray, rate: float = 44100.0) -> None:
        with self._lock:
            self._new = True
            if rate != self._rate:
                self._blocks.clear()
                self._size, self._rate = 0, rate
            self._blocks.append(block)
            self._size += block.size
            while self._size - self._blocks[0].size >= WINDOW_SEC * rate:
                self._size -= self._blocks.popleft().size

    def measure(self, now: float) -> None:
        """Take a reading. Slow (about 0.1 s): not for the audio thread or the event loop."""
        with self._lock:
            blocks, rate, new = list(self._blocks), self._rate, self._new
            self._new = False
        reading, guesses = None, []
        if new:  # The same sound twice would agree with itself, and go on for ever after the music has gone.
            samples, every = np.concatenate(blocks), max(1, round(rate / RATE))
            samples = samples[: samples.size // every * every].reshape(-1, every).mean(axis=1)
            reading, guesses = read(samples, rate / every)
        last, self._last = self._last, reading
        known = self._clear if self._recent and now - self._clear_at <= FAINT_SEC else None
        same = [guess for guess in guesses if known and _agree(guess.slow, known.slow)]
        if same and not (reading and _agree(reading.slow, known.slow)):
            # In a breakdown the beat is faint. Then it only has to go on as before.
            self._heard(now, _counted_like(same[-1], known)._replace(fast=known.fast))
        elif reading and last and _agree(reading.slow, last.slow):
            if self._clear and _agree(reading.slow, self._clear.slow):
                reading = _counted_like(reading, self._clear)
            else:
                self._votes = 0  # Another record.
                self._recent.clear()
            # The guess can change its mind in the middle of a track, which would look like a jump to half the speed.
            self._votes += 1 if reading.fast else -1
            self._clear_at, self._clear = now, reading._replace(fast=self._votes > 0)
            self._heard(now, self._clear)
        elif now - self._seen_at > FORGET_SEC:
            self._recent.clear()

    def _heard(self, now: float, tempo: Tempo) -> None:
        self._recent.append(tempo)
        self._seen_at = now
        self._history.append((now, tempo))

    def now(self) -> Tempo | None:
        recent = list(self._recent)
        return _median(recent) if recent else None

    def between(self, start: float, end: float) -> Tempo | None:
        """The tempo that was heard most of the time between two moments."""
        found = [tempo for at, tempo in self._history if start <= at <= end]
        return _median(found) if found else None
