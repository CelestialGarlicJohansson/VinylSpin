import os
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

os.environ["APPDATA"] = tempfile.mkdtemp(prefix="vinylspin_tempo_test_")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import offline  # noqa: E402,F401 - before vinyl_gui
import numpy as np  # noqa: E402

import tempo as tp  # noqa: E402
import vinyl_engine  # noqa: E402
import vinyl_gui as vg  # noqa: E402
from set_list import SetList  # noqa: E402
from tempo import Tempo, TempoMeter, estimate  # noqa: E402

RATE = 22050


def drums(bpm, sec=12, rate=RATE, kind="house", seed=1):
    """A made-up drum loop over a held chord and some hiss."""
    rng, beat = np.random.default_rng(seed), 60 / bpm
    x, t = np.zeros(int(sec * rate)), np.arange(int(0.18 * rate)) / rate
    kick = np.sin(2 * np.pi * (50 * t + 3 * (1 - np.exp(-t * 40)))) * np.exp(-t * 18)
    snare = 0.5 * rng.standard_normal(t.size) * np.exp(-t * 28)
    hat = 0.25 * rng.standard_normal(t.size) * np.exp(-t * 90)
    first = rng.random() * beat
    for n in range(int(sec / beat) + 1):
        in_bar = n % 4
        hits = [(kick, 0), (hat, 0.5)] + [(snare, 0)] * (in_bar in (1, 3))
        if kind == "break":
            hits = {0: [(kick, 0)], 2: [(kick, 0.5)]}.get(in_bar, [(snare, 0)]) + [(hat, 0), (hat, 0.5)]
        for sound, late in hits:
            i = int((first + (n + late) * beat) * rate)
            if i + sound.size < x.size:
                x[i : i + sound.size] += sound
    held = np.arange(x.size) / rate
    x += 0.1 * sum(np.sin(2 * np.pi * hz * held) for hz in (110, 220, 330)) + 0.05 * rng.standard_normal(x.size)
    return (x / np.abs(x).max()).astype(np.float32)


class EstimateTests(unittest.TestCase):
    def check(self, sound, bpm, rate=RATE):
        found = estimate(sound, rate)
        self.assertIsNotNone(found, bpm)
        self.assertLess(min(abs(found.slow - bpm), abs(2 * found.slow - bpm)), 0.3, (bpm, found))
        return found

    def test_steady_beats(self):
        for bpm in (72, 80.5, 91, 100, 112.4, 118.3, 124, 128, 133.3, 139):
            with self.subTest(bpm=bpm):
                self.check(drums(bpm), bpm)

    def test_breakbeats_are_not_read_as_two_thirds(self):
        for bpm in (140, 160, 165, 170, 174.5, 178):
            for seed in (1, 2):
                with self.subTest(bpm=bpm, seed=seed):
                    self.check(drums(bpm, kind="break", seed=seed), bpm)

    def test_the_sample_rate_and_the_volume_do_not_matter(self):
        self.check(drums(126, rate=44100), 126, 44100)
        self.check(drums(126, rate=24000), 126, 24000)
        self.check(drums(126) * 0.01, 126)

    def test_no_beat_no_tempo(self):
        rng, t = np.random.default_rng(2), np.arange(12 * RATE) / RATE
        for name, sound in {
            "silence": 0 * t,
            "hiss": 0.1 * rng.standard_normal(t.size),
            "mains hum": 0.1 * np.sin(2 * np.pi * 50 * t),
            "mains hum, 60 Hz": 0.02 * np.sin(2 * np.pi * 60 * t) + 0.005 * np.sin(2 * np.pi * 180 * t) + 0.002 * rng.standard_normal(t.size),
            "held chord": 0.2 * sum(np.sin(2 * np.pi * hz * t) for hz in (82.4, 123.5, 164.8, 207.7)),
            "hum with overtones": 0.1 * sum(np.sin(2 * np.pi * 50 * n * t + n) / n for n in range(1, 12)) + 0.003 * rng.standard_normal(t.size),
            "a scratch, once per turn at 33 rpm": self.scratch(100 / 3, rng),
            "a scratch, once per turn at 45 rpm": self.scratch(45, rng),
            "crackle": 0.004 * rng.standard_normal(t.size) + (rng.random(t.size) < 4e-4) * rng.uniform(-1, 1, t.size),
        }.items():
            with self.subTest(name):
                self.assertIsNone(estimate(sound.astype(np.float32), RATE))

    @staticmethod
    def scratch(rpm, rng):
        x = 0.01 * rng.standard_normal(12 * RATE)
        for start in np.arange(0.1, 11.9, 60 / rpm):
            x[int(start * RATE) :][:60] += rng.standard_normal(60) * np.exp(-np.arange(60) / 12)
        return x

    def test_too_little_sound(self):
        self.assertIsNone(estimate(drums(126, sec=5), RATE))
        self.assertIsNone(estimate(np.zeros(0), RATE))


class CountingTests(unittest.TestCase):
    def test_the_guess_and_the_wish_of_the_user(self):
        self.assertEqual([Tempo(87, fast).bpm(c) for fast in (False, True) for c in ("", "slow", "fast")], [87, 87, 174, 174, 87, 174])

    def test_most_tempos_can_only_be_counted_one_way(self):
        self.assertEqual([Tempo(124, True).bpm(c) for c in ("", "slow", "fast")], [124, 124, 124])
        self.assertEqual([Tempo(s, False).can_flip() for s in (70, 90, 91, 139)], [True, True, False, False])


class MeterTests(unittest.TestCase):
    def setUp(self):
        self.meter, self.now = TempoMeter(), 1000.0
        self.readings = []
        self.guesses = []  # Too weak to show.
        self.enterContext(mock.patch.object(tp, "read", lambda *_: (self.readings.pop(0), self.guesses)))

    def read(self, *slow):
        for value in slow:
            self.readings.append(value and Tempo(value, False))
            self.meter.add(np.ones(10, np.float32))
            self.now += tp.EVERY_SEC
            self.meter.measure(self.now)
        now = self.meter.now()
        return now and now.slow

    def test_two_readings_in_a_row_have_to_agree(self):
        self.assertIsNone(self.read(124))
        self.assertIsNone(self.read(93))
        self.assertEqual(self.read(93.1), 93.1)
        self.assertEqual(self.read(124), 93.1)  # A single stray one changes nothing.
        self.assertEqual(self.read(None, 93), 93.1)

    def test_it_follows_the_pitch_fader_and_the_next_record(self):
        self.assertEqual(self.read(120, 120, 121, 122, 123, 124), 123)
        self.assertEqual(self.read(100, 100), 100)

    def test_70_and_140_are_neighbours(self):
        self.assertIsNotNone(self.read(70.05, 139.9))

    def test_without_a_beat_it_is_forgotten_after_a_while(self):
        self.read(124, 124)
        self.assertEqual(self.read(*[None] * 9), 124)
        self.assertIsNone(self.read(*[None] * 3))

    def test_without_new_sound_nothing_is_read(self):
        self.read(124, 124)
        for _ in range(12):
            self.now += tp.EVERY_SEC
            self.meter.measure(self.now)  # The input has failed. "readings" is empty, so read() would fail, too.
        self.assertIsNone(self.meter.now())

    def test_a_faint_beat_only_has_to_go_on_as_before(self):
        self.guesses = [Tempo(99, False), Tempo(79.1, False)]
        self.assertIsNone(self.read(*[None] * 5))  # Alone it is not enough.
        self.assertEqual(self.read(79, 79), 79)
        self.assertEqual(self.read(*[None] * 20), 79.1)
        self.assertEqual(self.read(105.3), 79.1)  # As when three beats are taken for four.
        self.read(79, *[None] * 45)
        self.assertIsNone(self.read(*[None] * 12))  # But not for ever: noise after the music may look like it.
        self.read(79, 79)
        self.guesses = [Tempo(99, False)]
        self.assertIsNone(self.read(*[None] * 12))
        self.guesses = [Tempo(70.1, True)]
        self.assertEqual(self.read(139.8, 139.8, None, None), 140.2)  # Not suddenly half of it.

    def test_the_counting_does_not_jump_in_the_middle_of_a_track(self):
        def read(*fast, slow=80):
            for value in fast:
                self.readings.append(Tempo(slow, value))
                self.meter.add(np.ones(10, np.float32))
                self.now += tp.EVERY_SEC
                self.meter.measure(self.now)
            return self.meter.now().bpm()

        self.assertEqual(read(True, True, True, True, True, False, False, False), 160)
        self.assertEqual(read(*[False] * 10), 80)  # The start was misleading.
        self.assertEqual(read(True, True, slow=87), 174)  # Another record.
        self.assertEqual(read(True, True, slow=70.1), 140.2)
        self.assertAlmostEqual(read(False, False, False, slow=139.8), 139.8)

    def test_it_forgets_the_tempo_but_not_the_history(self):
        self.read(124, 124)
        self.meter.forget()
        self.assertIsNone(self.meter.now())
        self.assertEqual(self.meter.between(0, 2000).slow, 124)
        self.assertIsNone(self.meter.between(0, 900))


class SoundTests(unittest.TestCase):
    def test_from_blocks_to_a_tempo(self):
        for rate in (44100, 96000):
            meter = TempoMeter()
            self.play(meter, drums(126, sec=14, rate=rate), rate)
            meter.measure(1.0)
            self.assertIsNone(meter.now())
            self.play(meter, drums(126, sec=2, rate=rate), rate)
            meter.measure(3.0)
            self.assertAlmostEqual(meter.now().slow, 126, delta=0.3)

    def play(self, meter, sound, rate=RATE):
        for i in range(0, sound.size, 2205):
            meter.add(sound[i : i + 2205], rate)

    def test_a_break_between_two_short_samples_does_no_harm(self):
        for bpm in (82, 100, 126, 174):
            with self.subTest(bpm=bpm):
                meter, sound = TempoMeter(), drums(bpm, sec=30)
                for start in (0, 7.3, 14.9, 21.7):  # Six seconds each. What lies between them is not heard.
                    self.play(meter, sound[int(start * RATE) : int((start + 6) * RATE)])
                    meter.measure(1000 + start)
                self.assertLess(min(abs(meter.now().slow - bpm), abs(2 * meter.now().slow - bpm)), 0.6)

    def test_it_keeps_only_the_latest_sound(self):
        meter = TempoMeter()
        for _ in range(500):
            meter.add(np.zeros(2205, np.float32))
        self.assertLess(meter._size, (tp.WINDOW_SEC + 0.1) * 44100)
        meter.forget()
        self.assertEqual((meter._size, len(meter._blocks)), (0, 0))


class SetListTests(unittest.TestCase):
    T0 = datetime(2026, 12, 31, 21, 4).timestamp()

    def setUp(self):
        self.asked, self.tempo, self.count = [], Tempo(87.02, False), ""
        folder = tempfile.TemporaryDirectory(prefix="vinylspin_setlist_")
        self.addCleanup(folder.cleanup)
        self.enterContext(mock.patch.dict(os.environ, {"APPDATA": folder.name}))
        self.list = SetList(lambda a, b: (self.asked.append((a - self.T0, b - self.T0)), self.tempo)[1], lambda: self.count)

    def lines(self):
        return self.list.path().read_text(encoding="utf-8-sig").splitlines()

    def test_the_file(self):
        self.assertIsNone(self.list.path())
        self.list.add(self.T0, "Photek", "Ni\u2013Ten\u2013Ichi\u2013Ryu", "")
        self.list.add(self.T0 + 300, "Bj\u00f6rk", "Hyperballad", "Post")
        self.assertEqual(self.list.path().name, "setlist-20261231-210400.txt")
        self.assertEqual(self.lines(), [
            "VinylSpin set list, 2026-12-31", "",
            "21:04   87.0 BPM  Photek - Ni\u2013Ten\u2013Ichi\u2013Ryu", "21:09   87.0 BPM  Bj\u00f6rk - Hyperballad (Post)",
        ])
        self.count = "fast"
        self.assertIn("174.0 BPM", self.lines()[2])
        self.tempo = None
        self.assertEqual(self.lines()[2][:14], "21:04      - B")

    def test_the_tempo_of_a_track_ends_with_the_next_one(self):
        self.list.add(self.T0, "A", "1", "")
        self.list.add(self.T0 + 100, "A", "2", "")
        self.assertEqual(self.asked[-2:], [(0, 100), (100, 400)])

    def test_a_track_that_waited_for_an_answer_gets_its_place(self):
        self.list.add(self.T0 + 600, "A", "2", "")
        self.list.add(self.T0, "A", "1", "")
        self.assertEqual([line[-1] for line in self.lines()[2:]], ["1", "2"])

    def test_a_long_break_begins_a_new_list(self):
        self.list.add(self.T0, "A", "1", "")
        first = self.list.path()
        self.list.add(self.T0 + 5 * 3600, "A", "2", "")
        self.assertNotEqual(self.list.path(), first)
        self.assertEqual((len(self.lines()), len(first.read_text("utf-8-sig").splitlines())), (3, 3))

    def test_a_folder_that_cannot_be_written_disturbs_nobody(self):
        with mock.patch.object(Path, "write_text", side_effect=OSError):
            self.list.add(self.T0, "A", "1", "")
            self.assertIsNone(self.list.path())
        self.assertIsNotNone(self.list.path())


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.eng = vinyl_engine.VinylEngine(lambda *_: None)
        self.eng.worker_thread = mock.Mock(is_alive=lambda: True)  # As if listening.
        self.enterContext(mock.patch.object(vg, "BPM_COUNT", ""))
        self.enterContext(mock.patch.dict(os.environ, {"BPM_COUNT": ""}))

    def play(self, slow):
        self.eng.tempo._recent.append(Tempo(slow, False))

    def test_the_level_brings_the_tempo_along(self):
        self.assertEqual((self.eng.get_level()["bpm"], self.eng.get_level()["bpm_flip"]), (None, False))
        self.play(123.96)
        self.assertEqual((self.eng.get_level()["bpm"], self.eng.get_level()["bpm_flip"]), (124.0, False))

    def test_a_click_counts_the_other_way_and_is_remembered(self):
        self.play(87)
        self.assertEqual(self.eng.flip_bpm(), {"ok": True, "bpm": 174, "bpm_flip": True})
        vg.reload_config()
        self.assertEqual(self.eng.get_level()["bpm"], 174)
        self.assertEqual(self.eng.flip_bpm()["bpm"], 87)
        self.assertEqual(vg.BPM_COUNT, "slow")

    def test_a_click_on_124_says_why_nothing_happens(self):
        self.assertFalse(self.eng.flip_bpm()["ok"])
        self.play(124)
        self.assertFalse(self.eng.flip_bpm()["ok"])
        self.assertEqual(vg.BPM_COUNT, "")

    def test_every_scrobble_is_in_the_set_list_even_if_sending_fails(self):
        self.enterContext(mock.patch.object(vg, "submit_listenbrainz", return_value=False))
        self.eng.set_list = mock.Mock()
        self.assertFalse(self.eng._scrobble("A", "T", "L", "a::t", 1000.0))
        self.eng.set_list.add.assert_called_once_with(1000.0, "A", "T", "L")
        with mock.patch.object(vg, "is_in_cooldown", return_value=(True, 9)):
            self.eng._scrobble("A", "T", "L", "a::t", 1001.0)
        self.eng.set_list.add.assert_called_once()

    def test_a_failure_in_the_tempo_never_ends_the_thread(self):
        done = mock.Mock(wait=mock.Mock(side_effect=[False, False, True]))
        with mock.patch.object(self.eng.tempo, "measure", side_effect=ValueError) as measure:
            self.eng.watch_tempo(done)
        self.assertEqual(measure.call_count, 2)


if __name__ == "__main__":
    unittest.main()
