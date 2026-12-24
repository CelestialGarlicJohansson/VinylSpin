import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np  # noqa: E402

import album_prints as ap  # noqa: E402
from album_prints import RATE  # noqa: E402

TRACKS = 6
SECONDS = 60


def _fade(n, sec):
    return np.exp(-np.arange(n) / (RATE * sec))


_rng = np.random.default_rng(3)
KICK = np.sin(2 * np.pi * np.cumsum(np.geomspace(160, 45, 2500)) / RATE) * _fade(2500, 0.08)
SNARE = _rng.normal(size=2500) * _fade(2500, 0.05)
HAT = np.diff(_rng.normal(size=801)) * _fade(800, 0.015)


def song(seed, sec=SECONDS):
    """Made-up drum and bass. Every song uses the same drum sounds, which makes them easy to confuse."""
    r = np.random.default_rng(seed)
    out = np.zeros(sec * RATE + 6000)
    step = 60 / 174 / 4
    beats = [(r.random(32) < 0.2, r.random(32) < 0.15, r.random(32) < 0.6) for _ in range(4)]
    root = r.uniform(40, 70)
    bass = [root * 2 ** (r.integers(0, 12) / 12) for _ in range(256)]
    chords = [[220 * 2 ** (r.integers(0, 24) / 12) for _ in range(3)] for _ in range(64)]
    n = int(4 * step * RATE)
    t = np.arange(n) / RATE
    for i in range(int(sec / step)):
        p = int(i * step * RATE)
        kick, snare, hat = beats[(i // 32) % 4]
        if kick[i % 32]:
            out[p : p + 2500] += KICK
        if snare[i % 32]:
            out[p : p + 2500] += 0.7 * SNARE
        if hat[i % 32]:
            out[p : p + 800] += 0.3 * HAT
        if i % 4 == 0:
            tone = 0.4 * np.sign(np.sin(2 * np.pi * bass[i // 4] * t)) * _fade(n, 0.3)
            tone = tone + 0.12 * sum(np.sin(2 * np.pi * f * t) for f in chords[i // 16])
            out[p : p + n] += tone[: len(out) - p]
    return (out[: sec * RATE] * 0.2).astype(np.float32)


SONGS = [song(s) for s in range(TRACKS)]
PRINTS = [ap.prints(s) for s in SONGS]
TITLES = [f"song {i}" for i in range(TRACKS)]
NOISE = np.random.default_rng(9)


def clip(i, start, speed=1.0, noise=0.0, volume=1.0):
    x = SONGS[i][int(start * RATE) : int((start + 12.3) * RATE)]
    x = np.interp(np.arange(0, len(x) - 1, speed), np.arange(len(x)), x)[: 12 * RATE]
    return ((x + NOISE.normal(size=len(x)) * noise * x.std()) * volume).astype(np.float32)


class MatchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = ap.AlbumPrints(tempfile.mkdtemp(prefix="vinylspin_prints_"))
        for i, (codes, times) in enumerate(PRINTS):
            cls.store.add(3353, TITLES, i, codes, times, SECONDS)

    def assert_found(self, found, i, start, delta=0.2):
        self.assertIsNotNone(found)
        self.assertTrue(found.sure, found)
        self.assertEqual((found.release_id, found.index), (3353, i))
        self.assertAlmostEqual(found.position, start, delta=delta)

    def test_finds_track_and_position_with_noise_and_low_volume(self):
        for i in range(TRACKS):
            for start, kw in ((5.0 + i, {}), (20.3, {"noise": 0.3}), (31.7, {"volume": 0.01}), (40.1, {"noise": 0.3, "volume": 0.05})):
                with self.subTest(track=i, start=start):
                    self.assert_found(self.store.match(clip(i, start, **kw)), i, start)

    def test_wrong_speed_is_corrected(self):
        for i in range(TRACKS):
            for speed in ((0.99, 1.005), (0.997, 1.012))[i % 2]:
                with self.subTest(track=i, speed=speed):
                    found = self.store.match(clip(i, 25, speed, 0.2), any_speed=True)
                    self.assert_found(found, i, 25)

    def test_music_that_was_not_learned_is_never_sure(self):
        for seed in range(100, 110):
            found = self.store.match(song(seed, 12), any_speed=True)
            self.assertFalse(found and found.sure, found)

    def test_silence_and_noise_match_nothing(self):
        for x in (np.zeros(12 * RATE), NOISE.normal(size=12 * RATE) * 1e-6, NOISE.normal(size=12 * RATE) * 0.1, np.zeros(10)):
            found = self.store.match(x.astype(np.float32))
            self.assertFalse(found and found.sure, found)

    def test_a_snippet_across_two_tracks_names_one_of_them(self):
        x = np.concatenate([SONGS[1][-4 * RATE :], SONGS[2][: 8 * RATE]])
        self.assert_found(self.store.match(x), 2, -4)

    def test_same_track_on_two_releases_uses_the_preferred_one(self):
        store = ap.AlbumPrints(tempfile.mkdtemp(prefix="vinylspin_prints_"))
        for rid in (1, 2):
            for i in range(2):
                store.add(rid, TITLES, i, *PRINTS[i], SECONDS)
        for prefer in ([1, 2], [2, 1], [2], [2, 1, 2]):
            found = store.match(clip(0, 20, noise=0.1), prefer=prefer)
            self.assertEqual((found.release_id, found.index, found.sure), (prefer[0], 0, True))

    def test_expected_position_wins_in_a_loop(self):
        bar = SONGS[0][: 8 * RATE]
        store = ap.AlbumPrints(tempfile.mkdtemp(prefix="vinylspin_prints_"))
        store.add(7, ["loop"], 0, *ap.prints(np.tile(bar, 8)), 64)
        x = np.tile(bar, 8)[41 * RATE : 53 * RATE]
        self.assertAlmostEqual(store.match(x, expect=(7, 0, 41.0)).position, 41, delta=0.2)
        self.assertAlmostEqual(store.match(x, expect=(7, 0, 25.4)).position, 25, delta=0.2)


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="vinylspin_prints_")) / "album_prints"
        self.store = ap.AlbumPrints(self.dir)

    def test_nothing_learned(self):
        self.assertIsNone(self.store.match(clip(0, 5)))
        self.assertEqual(self.store.lengths(1, TITLES), {})
        self.assertFalse(self.store.forget(1))
        self.assertFalse(self.dir.exists())

    def test_saved_per_track_and_loaded_again(self):
        self.assertTrue(self.store.add(5, TITLES, 2, *PRINTS[2], 60.5))
        self.assertTrue(self.store.add(5, TITLES, 0, *PRINTS[0], 60))
        again = ap.AlbumPrints(self.dir)
        self.assertEqual(again.lengths(5, TITLES), {0: 60.0, 2: 60.5})
        self.assertEqual(again.match(clip(2, 30)).index, 2)
        self.assertEqual([p.name for p in self.dir.iterdir()], ["5.npz"])
        self.assertLess((self.dir / "5.npz").stat().st_size, 250_000)  # Two minutes of music.

    def test_changed_tracklist_does_not_count_as_learned(self):
        self.store.add(5, TITLES, 0, *PRINTS[0], 60)
        self.assertEqual(self.store.lengths(5, TITLES[::-1]), {})
        self.store.add(5, TITLES[::-1], 1, *PRINTS[1], 60)
        self.assertEqual(self.store.lengths(5, TITLES[::-1]), {1: 60.0})

    def test_forget(self):
        self.store.add(5, TITLES, 0, *PRINTS[0], 60)
        self.store.add(6, TITLES, 1, *PRINTS[1], 60)
        self.assertTrue(self.store.forget(5))
        self.assertEqual([p.name for p in self.dir.iterdir()], ["6.npz"])
        self.assertFalse(self.store.match(clip(0, 20)).sure)
        self.assertEqual(ap.AlbumPrints(self.dir).lengths(5, TITLES), {})

    def test_damaged_file_and_almost_silent_track_are_skipped(self):
        self.dir.mkdir()
        (self.dir / "9.npz").write_bytes(b"not a zip")
        (self.dir / "notes.npz").write_bytes(b"")
        self.assertIsNone(self.store.match(clip(0, 5)))
        self.assertFalse(self.store.add(5, TITLES, 0, *ap.prints(np.zeros(RATE * 20, np.float32)), 20))

    def test_int16_at_44100_gives_the_same_match(self):
        x = np.repeat(SONGS[1], 4)
        self.store.add(5, TITLES, 1, *ap.prints(ap.resample((x * 32767).astype(np.int16))), 60)
        found = self.store.match(ap.resample(x[20 * 44100 : 32 * 44100]))
        self.assertTrue(found.sure)
        self.assertAlmostEqual(found.position, 20, delta=0.1)


if __name__ == "__main__":
    unittest.main()
