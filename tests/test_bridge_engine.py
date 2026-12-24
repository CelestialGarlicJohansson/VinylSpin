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
from engine_helpers import LEARN_SAMPLES_PER_TRACK  # noqa: E402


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


class ListenLoopIdleTests(unittest.TestCase):
    """Runs the real _listen_loop so names used only inside the loop are checked at runtime.

    Audio capture, Shazam, and Discord RPC are stubbed; the loop itself is not.
    """

    def _run(self, eng):
        import asyncio

        rpc = mock.AsyncMock()
        rpc.update = mock.AsyncMock()

        async def fake_connect(*_a, **_k):
            return rpc

        def fake_record(*_a, **_k):
            return None, [], -40.0, -10.0

        async def run():
            with mock.patch.object(vinyl_engine.vg, "connect_discord_rpc", fake_connect), mock.patch.object(
                vinyl_engine.vg, "record_audio_snippet", fake_record
            ), mock.patch.object(vinyl_engine.Shazam, "__init__", lambda self, *a, **k: None):
                # Stop after the first idle entry so the test returns.
                async def stop_soon():
                    await asyncio.sleep(0.2)
                    eng.stop_event.set()
                    eng.wake_event.set()

                task = asyncio.create_task(stop_soon())
                await eng._listen_loop(None)
                await task

        asyncio.run(run())

    def test_idle_branch_runs_without_error_for_a_learned_locked_track(self):
        events: list[tuple[str, dict]] = []
        eng = vinyl_engine.VinylEngine(lambda ev, data: events.append((ev, data)))
        eng.collection = [dict(HALL_NASH)]
        with mock.patch.object(vinyl_engine.threading, "Thread"):
            eng.lock_release(22896725, track_index=2)
        eng._learn["learned"] = LEARN_SAMPLES_PER_TRACK
        eng.stop_event.clear()
        eng.wake_event.clear()

        self._run(eng)

        messages = [d.get("message", "") for ev, d in events if ev == "log"]
        self.assertFalse(any("[Error]" in m for m in messages), messages)
        self.assertTrue(any("Idle: no capture" in m for m in messages), messages)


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


# Shaped like a real collection_cache.json entry (sync_discogs_collection writes norm_title/norm_artist).
HALL_NASH = {
    "id": 22896725,
    "artist": "Westside Gunn & Conway",
    "norm_artist": "westside gunn conway",
    "title": "Hall & Nash",
    "norm_title": "hall nash",
    "year": 2021,
    "format_str": "Vinyl, LP",
    "clean_format_str": "Vinyl, LP",
    "cover_image": "",
    "tracks": [
        {"title": "Intro", "position": "A1"},
        {"title": "Dinner Plate", "position": "A2"},
        {"title": "Schism", "position": "B1"},
        {"title": "Schism Intro", "position": "B2"},
    ],
}
OTHER = {
    "id": 3,
    "artist": "Tool",
    "norm_artist": "tool",
    "title": "Lateralus",
    "norm_title": "lateralus",
    "year": 2001,
    "format_str": "Vinyl, LP",
    "tracks": [{"title": "Schism", "position": "A1"}],
}


class PickerLockTests(unittest.TestCase):
    def setUp(self):
        self.events: list[tuple[str, dict]] = []
        self.eng = vinyl_engine.VinylEngine(lambda ev, data: self.events.append((ev, data)))
        self.eng.collection = [dict(HALL_NASH), dict(OTHER)]

    def test_lock_sets_tracklist_and_hard_lock_while_idle(self):
        res = self.eng.lock_release(22896725)
        self.assertTrue(res["ok"])
        self.assertTrue(self.eng.session.hard_lock)
        self.assertEqual(self.eng.session.lock_release_id, 22896725)
        self.assertEqual(self.eng.tracklist["release_id"], 22896725)
        self.assertEqual(self.eng.tracklist["sides"], ["Side A", "Side B"])
        self.assertIn(
            ("locked", {"release_id": 22896725, "title": "Hall & Nash", "artist": "Westside Gunn & Conway", "art_url": "", "waiting": True}),
            self.events,
        )

    def test_lock_accepts_string_id_from_the_page(self):
        self.assertTrue(self.eng.lock_release("22896725")["ok"])
        self.assertEqual(self.eng.session.lock_release_id, 22896725)

    def test_unknown_release_is_rejected(self):
        res = self.eng.lock_release(999)
        self.assertFalse(res["ok"])
        self.assertFalse(self.eng.session.hard_lock)

    def test_release_without_tracklist_is_rejected(self):
        self.eng.collection = [{"id": 5, "artist": "A", "title": "B", "tracks": []}]
        self.assertFalse(self.eng.lock_release(5)["ok"])
        self.assertFalse(self.eng.session.hard_lock)

    def test_unlock_clears_hard_lock_and_reports(self):
        self.eng.lock_release(22896725)
        self.assertTrue(self.eng.unlock()["ok"])
        self.assertFalse(self.eng.session.hard_lock)
        self.assertIsNone(self.eng.session.lock_release_id)
        self.assertIn(("unlocked", {}), self.events)

    def test_unlock_when_not_locked_is_an_error(self):
        self.assertFalse(self.eng.unlock()["ok"])

    def test_lock_with_track_confirms_and_sets_now_playing(self):
        with mock.patch.object(vinyl_engine.threading, "Thread") as thread:
            res = self.eng.lock_release(22896725, track_index=2)
        self.assertTrue(res["ok"])
        now = [d for ev, d in self.events if ev == "now"]
        self.assertEqual(now[-1]["track"], "Schism")
        self.assertEqual(now[-1]["track_index"], 2)
        self.assertEqual(now[-1]["source"], "manual")
        thread.assert_called()  # Scrobble side effects run off the event loop, as for a tracklist click.

    def test_locked_title_resolution_is_exact(self):
        self.eng.lock_release(22896725)
        self.assertEqual(self.eng._now_payload(HALL_NASH, "Westside Gunn & Conway", "Schism", "Vinyl", "", "shazam")["track_index"], 2)
        self.assertEqual(self.eng._now_payload(HALL_NASH, "Westside Gunn & Conway", "Schism Intro Extended", "Vinyl", "", "shazam")["track_index"], -1)

    def test_manual_match_still_needs_an_active_record(self):
        self.assertFalse(self.eng.manual_match(0)["ok"])

    def test_search_goes_through_the_cache(self):
        self.assertEqual([r["id"] for r in self.eng.search_collection("tool")], [3])

    def test_lock_without_track_queues_waiting_discord_update(self):
        self.eng.lock_release(22896725)
        self.assertEqual(len(self.eng._rpc_queue), 1)
        kwargs = self.eng._rpc_queue[0]
        self.assertIn("waiting for a track", kwargs["state"])
        self.assertEqual(kwargs["details"], "Westside Gunn & Conway - Hall & Nash - Vinyl")
        self.assertNotIn("Schism", kwargs["details"])  # No track is claimed yet.

    def test_lock_without_track_emits_waiting_flag(self):
        self.eng.lock_release(22896725)
        locked = [d for ev, d in self.events if ev == "locked"][-1]
        self.assertTrue(locked["waiting"])
        self.assertTrue(self.eng.locked_release()["waiting"])

    def test_lock_with_track_is_not_waiting_and_sends_no_waiting_update(self):
        with mock.patch.object(vinyl_engine.threading, "Thread"):
            self.eng.lock_release(22896725, track_index=2)
        locked = [d for ev, d in self.events if ev == "locked"][-1]
        self.assertFalse(locked["waiting"])
        self.assertFalse(any("waiting for a track" in str(k) for k in self.eng._rpc_queue))

    def test_waiting_flag_clears_once_a_track_is_confirmed(self):
        self.eng.lock_release(22896725)
        self.assertTrue(self.eng.locked_release()["waiting"])
        self.eng.session.confirm_manual("hn::schism", "Westside Gunn & Conway", release_id=22896725)
        self.assertFalse(self.eng.locked_release()["waiting"])

    def test_lock_while_idle_queues_but_does_not_send(self):
        # RPC only exists inside the listen loop; the queued update waits for Start.
        self.eng.lock_release(22896725)
        self.assertFalse(self.eng.is_listening())
        self.assertEqual(len(self.eng._rpc_queue), 1)

    def test_confirmed_double_click_starts_learning_under_lock(self):
        with mock.patch.object(vinyl_engine.threading, "Thread"):
            self.eng.lock_release(22896725, track_index=2)
        self.assertIsNotNone(self.eng._learn)
        self.assertEqual(self.eng._learn["track"], "Schism")
        self.assertEqual(self.eng._learn["release_id"], 22896725)
        self.assertEqual(self.eng._learn["learned"], 0)

    def test_learning_saves_under_the_locked_release_key(self):
        with mock.patch.object(vinyl_engine.threading, "Thread"):
            self.eng.lock_release(22896725, track_index=2)
        with mock.patch.object(vinyl_engine.vg, "save_local_fingerprint", return_value=True) as save:
            self.eng._maybe_learn([0.1, 0.2, 0.3])
        self.assertEqual(save.call_args.kwargs["release_id"], 22896725)
        self.assertEqual(save.call_args.kwargs["track"], "Schism")
        self.assertTrue(save.call_args.kwargs["confirmed"])
        self.assertEqual(self.eng._learn["learned"], 1)

    def test_learning_stops_at_the_cap(self):
        with mock.patch.object(vinyl_engine.threading, "Thread"):
            self.eng.lock_release(22896725, track_index=2)
        with mock.patch.object(vinyl_engine.vg, "save_local_fingerprint", return_value=True) as save:
            for _ in range(10):
                self.eng._maybe_learn([0.1])
        self.assertEqual(save.call_count, LEARN_SAMPLES_PER_TRACK)

    def test_no_learning_without_a_lock(self):
        with mock.patch.object(vinyl_engine.vg, "save_local_fingerprint", return_value=True) as save:
            self.eng._maybe_learn([0.1])
        save.assert_not_called()

    def test_unlock_stops_learning(self):
        with mock.patch.object(vinyl_engine.threading, "Thread"):
            self.eng.lock_release(22896725, track_index=2)
        self.eng.unlock()
        self.assertIsNone(self.eng._learn)

    def test_start_stop_cycle_keeps_locked_track_so_no_recognition(self):
        # Regression for the Start-after-double-click case: Start must not forget the locked track.
        with mock.patch.object(vinyl_engine.threading, "Thread"):
            self.eng.lock_release(22896725, track_index=2)
        self.eng.session.drop_pending()  # What the listen loop does on every Start.
        self.assertFalse(vinyl_engine.should_recognize(self.eng.session.hard_lock, self.eng.session.last_track_key != "", False))

    def test_double_click_wakes_an_idle_loop(self):
        with mock.patch.object(vinyl_engine.threading, "Thread"):
            self.eng.lock_release(22896725)
        self.eng.wake_event.clear()
        with mock.patch.object(vinyl_engine.threading, "Thread"):
            self.eng.manual_match(2)
        self.assertTrue(self.eng.wake_event.is_set())

    def test_unlock_wakes_an_idle_loop(self):
        with mock.patch.object(vinyl_engine.threading, "Thread"):
            self.eng.lock_release(22896725, track_index=2)
        self.eng.wake_event.clear()
        self.eng.unlock()
        self.assertTrue(self.eng.wake_event.is_set())

    def test_learned_track_is_idle_state(self):
        with mock.patch.object(vinyl_engine.threading, "Thread"):
            self.eng.lock_release(22896725, track_index=2)
        self.eng._learn["learned"] = LEARN_SAMPLES_PER_TRACK
        self.assertTrue(
            vinyl_engine.should_idle(
                self.eng.session.hard_lock,
                self.eng.session.last_track_key != "",
                self.eng._learn["learned"],
                LEARN_SAMPLES_PER_TRACK,
                self.eng._sample_forced,
            )
        )

    def test_sample_now_sets_forced_flag_only_while_listening(self):
        self.assertFalse(self.eng.sample_now()["ok"])
        self.assertFalse(self.eng._sample_forced)
        thread = mock.Mock()
        thread.is_alive.return_value = True
        self.eng.worker_thread = thread
        self.assertTrue(self.eng.sample_now()["ok"])
        self.assertTrue(self.eng._sample_forced)

    def test_preview_is_read_only(self):
        tl = self.eng.preview_release(22896725)
        self.assertEqual(tl["sides"], ["Side A", "Side B"])
        self.assertFalse(self.eng.session.hard_lock)  # Previewing must not lock.
        self.assertIsNone(self.eng.tracklist)
        self.assertIsNone(self.eng.preview_release(999))

    def test_locked_release_reports_for_page_reload(self):
        self.assertIsNone(self.eng.locked_release())
        self.eng.lock_release(22896725)
        self.assertEqual(
            self.eng.locked_release(),
            {"release_id": 22896725, "artist": "Westside Gunn & Conway", "title": "Hall & Nash", "art_url": "", "waiting": True},
        )
        self.eng.unlock()
        self.assertIsNone(self.eng.locked_release())


class RestartDedupTests(unittest.TestCase):
    """Stop then Start Listening during a song must not scrobble it again.

    Runs the real _listen_loop with a scripted recognizer. The timed cooldown is off, so only the
    session state can block a duplicate.
    """

    def setUp(self):
        self.rpc = mock.AsyncMock()
        self.script: list = []
        self.events: list[tuple[str, dict]] = []
        self.eng = vinyl_engine.VinylEngine(lambda ev, data: self.events.append((ev, data)))
        self.eng.collection = [dict(HALL_NASH)]

        async def fake_connect(*_a, **_k):
            return self.rpc

        async def fake_identify(*_a, **_k):
            title = self.script.pop(0)
            if not self.script:
                self.eng.stop_event.set()  # Last scripted sample: the loop exits after handling it.
            if title is None:
                return None
            return {"artist": HALL_NASH["artist"], "title": title, "album": "Hall & Nash", "cover": "", "source": "shazam"}

        self.lastfm = mock.Mock(return_value=True)
        self.listenbrainz = mock.Mock(return_value=True)
        patches = [
            mock.patch.object(vg, "connect_discord_rpc", fake_connect),
            mock.patch.object(vg, "record_audio_snippet", lambda *_a, **_k: ("missing.wav", [], -20.0, -10.0)),
            mock.patch.object(vg, "identify_track", fake_identify),
            mock.patch.object(vg, "scrobble_lastfm", self.lastfm),
            mock.patch.object(vg, "submit_listenbrainz", self.listenbrainz),
            mock.patch.object(vg, "record_scrobble_timestamp", mock.Mock()),
            mock.patch.object(vg, "LASTFM_API_KEY", "k"),
            mock.patch.object(vg, "LASTFM_API_SECRET", "s"),
            mock.patch.object(vg, "LASTFM_SESSION_KEY", "sk"),
            mock.patch.object(vg, "SCROBBLE_COOLDOWN_SEC", 0),
            mock.patch.object(vg, "LISTEN_INTERVAL_SEC", 0),
            mock.patch.object(vinyl_engine.Shazam, "__init__", lambda self, *a, **k: None),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def _listen(self, *titles):
        """One Start ... Stop cycle that hears ``titles`` in order (None = no match)."""
        import asyncio

        self.script = list(titles)
        self.eng.stop_event.clear()
        self.eng.wake_event.clear()
        asyncio.run(self.eng._listen_loop(None))
        errors = [d["message"] for ev, d in self.events if ev == "log" and "[Error]" in d["message"]]
        self.assertEqual(errors, [])

    def _scrobbled(self):
        self.assertEqual(self.lastfm.call_count, self.listenbrainz.call_count)
        return [c.args[1] for c in self.lastfm.call_args_list]

    def test_restart_on_the_same_track_scrobbles_once_and_restores_discord(self):
        self._listen("Dinner Plate")
        first = self.rpc.update.call_args.kwargs
        self.rpc.update.reset_mock()
        self._listen("Dinner Plate", "Dinner Plate")
        self.assertEqual(self._scrobbled(), ["Dinner Plate"])
        self.rpc.update.assert_called_once_with(**first)  # Same start time, sent once per restart.

    def test_restart_waits_to_hear_the_track_before_restoring_discord(self):
        self._listen("Dinner Plate")
        self.rpc.update.reset_mock()
        self._listen(None)
        self.rpc.update.assert_not_called()

    def test_different_track_after_restart_scrobbles(self):
        self._listen("Dinner Plate")
        self._listen("Schism")
        self.assertEqual(self._scrobbled(), ["Dinner Plate", "Schism"])

    def test_inactivity_timeout_lets_a_replay_scrobble(self):
        with mock.patch.object(vg, "INACTIVITY_TIMEOUT_SEC", -1):
            self._listen("Dinner Plate", None, "Dinner Plate")
        self.assertEqual(self._scrobbled(), ["Dinner Plate", "Dinner Plate"])

    def test_restart_drops_a_half_confirmed_candidate(self):
        self.eng.session.observe("x::y", "x", discogs_confirmed=False, release_id=1)
        self._listen(None)
        self.assertEqual(self.eng.session.pending_key, "")

    def test_manual_click_then_restart_does_not_scrobble_again(self):
        self.eng._set_tracklist(dict(HALL_NASH))
        with mock.patch.object(vinyl_engine.threading, "Thread"):
            self.eng.manual_match(1)  # Dinner Plate
        self._listen("Dinner Plate")
        self._listen("Dinner Plate")
        self.assertEqual(self._scrobbled(), [])  # The click's own scrobble thread is stubbed out.
        self.assertEqual(self.rpc.update.call_count, 2)  # Queued on the first Start, restored on the second.

    def test_locked_restart_restores_discord_without_recognition(self):
        with mock.patch.object(vinyl_engine.threading, "Thread"):
            self.eng.lock_release(22896725, track_index=1)

        def capture(*_a, **_k):
            self.eng.stop_event.set()
            return None, [], -20.0, -10.0

        with mock.patch.object(vg, "record_audio_snippet", capture):
            self._listen()
            first = self.rpc.update.call_args.kwargs
            self.rpc.update.reset_mock()
            self._listen()
        self.rpc.update.assert_called_once_with(**first)
        self.assertEqual(self._scrobbled(), [])


if __name__ == "__main__":
    unittest.main()
