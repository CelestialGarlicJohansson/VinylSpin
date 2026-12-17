import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ["APPDATA"] = tempfile.mkdtemp(prefix="vinylspin_engine_test_")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np  # noqa: E402

import vinyl_engine  # noqa: E402
import vinyl_gui as vg  # noqa: E402


class EngineMeterTests(unittest.TestCase):
    def test_meter_is_flat_when_not_listening(self):
        eng = vinyl_engine.VinylEngine(lambda *_: None)
        eng.on_level(-20.0)
        self.assertEqual(eng.get_level(), vinyl_engine.FLAT_DB)

    def test_meter_reads_level_while_listening_then_goes_stale(self):
        eng = vinyl_engine.VinylEngine(lambda *_: None)
        thread = mock.Mock()
        thread.is_alive.return_value = True
        eng.worker_thread = thread
        eng.on_level(-20.0)
        self.assertEqual(eng.get_level(), -20.0)
        eng._level_ts -= 5
        self.assertEqual(eng.get_level(), vinyl_engine.FLAT_DB)

    def test_emit_swallows_a_broken_page(self):
        def boom(*_):
            raise RuntimeError("window closed")

        vinyl_engine.VinylEngine(boom).emit("log", {"message": "x"})  # must not raise

    def test_sample_now_and_stop_require_listening(self):
        eng = vinyl_engine.VinylEngine(lambda *_: None)
        self.assertFalse(eng.sample_now()["ok"])
        self.assertFalse(eng.stop_listening()["ok"])

    def test_manual_match_without_active_record(self):
        self.assertFalse(vinyl_engine.VinylEngine(lambda *_: None).manual_match(0)["ok"])


class CaptureLevelTests(unittest.TestCase):
    def test_streaming_capture_reports_levels(self):
        levels: list[float] = []

        class FakeStream:
            def __init__(self, callback=None, blocksize=0, **_):
                self.callback, self.blocksize = callback, blocksize

            def __enter__(self):
                for _ in range(3):
                    self.callback(np.full((self.blocksize, 1), 0.1, dtype=np.float32), self.blocksize, None, None)
                return self

            def __exit__(self, *_):
                return False

        with mock.patch.object(vg.sd, "InputStream", FakeStream):
            wav, _fp, rms_db, _peak = vg.record_audio_snippet(None, 0.15, 44100, lambda *_: None, levels.append)
        self.assertEqual(len(levels), 3)
        self.assertAlmostEqual(levels[0], -20.0, places=0)
        self.assertIsNotNone(wav)
        self.assertAlmostEqual(rms_db, -20.0, places=0)
        os.remove(wav)

    def test_abort_returns_silent_result(self):
        class IdleStream:
            def __init__(self, **_):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *_):
                return False

        with mock.patch.object(vg.sd, "InputStream", IdleStream):
            wav, fp, rms_db, _ = vg.record_audio_snippet(None, 5, 44100, lambda *_: None, None, lambda: True)
        self.assertIsNone(wav)
        self.assertEqual(fp, [])
        self.assertEqual(rms_db, -120.0)


if __name__ == "__main__":
    unittest.main()
