import asyncio
import json
import os
import sys
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

os.environ["APPDATA"] = tempfile.mkdtemp(prefix="vinylspin_follow_test_")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import offline  # noqa: E402,F401 - before vinyl_gui
import numpy as np  # noqa: E402

import vinyl_engine  # noqa: E402
import vinyl_gui as vg  # noqa: E402
from album_follow import END_SEC, AlbumClock, parse_length  # noqa: E402

# A Soldier's Story (Discogs 3353), with its real track lengths.
SOLDIER = [
    ("Dieselboy", "Intro: Precautionary Procedure", "1:52"), ("Konflict", "The Beckoning", "4:23"),
    ("Usual Suspects, Fierce", "Sawn Off", "6:08"), ("DJ Friction", "Photon (Remix)", "3:24"),
    ("Future Cut, Marcus Intalex", "Plastic", "4:15"), ("Technical Itch", "Deception", "3:29"),
    ("Technical Itch", "Stack", "3:15"), ("Moving Fusion", "Sex Drive", "2:08"), ("Jonny L", "The Bellz", "5:30"),
    ("Usual Suspects, Loxy", "Stalker", "4:51"), ("Vertigo", "Drained", "5:07"), ("Danny Breaks", "Dissonance", "2:44"),
    ("Peshay", "Vegas", "5:31"), ("Kosheen", "Yes Men (Decoder Remix)", "4:17"),
    ("Technical Itch, Dieselboy", "Atlantic State", "6:15"), ("Decoder", "BS9", "7:04"),
]
LENGTHS = [parse_length(t[2]) for t in SOLDIER]
STEP = 0.5


def soldier(lengths=True, sides=None):
    tracks = [
        {"title": t, "norm": vg.normalize(t), "position": (sides[i] if sides else str(i + 1)), "artist": a, **({"duration": d} if lengths else {})}
        for i, (a, t, d) in enumerate(SOLDIER)
    ]
    return {
        "id": 3353, "artist": "Dieselboy", "norm_artist": "dieselboy", "title": "A Soldier's Story",
        "norm_title": "a soldiers story", "year": 1999, "format_str": "CD, Compilation, Mixed", "cover_image": "cover.jpg",
        "tracks": tracks, "track_lengths": lengths,
    }


class ParseLengthTests(unittest.TestCase):
    def test_lengths(self):
        cases = {"4:23": 263, "0:13": 13, "1:02:03": 3723, "": 0, None: 0, "4": 0, "4:2x": 0, " 1:52 ": 112, "-1:20": 0}
        self.assertEqual({k: parse_length(k) for k in cases}, cases)


class ClockTests(unittest.TestCase):
    def setUp(self):
        self.now = 1000.0
        self.clock = AlbumClock(LENGTHS, ["CD"] * 16, 0, self.now)
        self.log = []

    def play(self, sec, loud=True, clock=None):
        for _ in range(round(sec / STEP)):
            self.now += STEP
            self.log += [(e, (clock or self.clock).index, round(self.now - 1000)) for e in (clock or self.clock).hear(loud, STEP, self.now)]

    def test_whole_album_changes_tracks_on_time_then_ends(self):
        self.play(sum(LENGTHS) + END_SEC)  # No silence at the end: it stops by itself after a while.
        starts = [sum(LENGTHS[:i]) for i in range(1, 16)]
        end = sum(LENGTHS) + END_SEC
        self.assertEqual(self.log, [("track", i + 1, s) for i, s in enumerate(starts)] + [("ended", 15, end)])

    def test_silence_around_the_end_ends_the_album(self):
        for early in (25, 8, 0, -20):
            clock = AlbumClock([60, 100], ["CD"] * 2, 1, self.now)
            self.log.clear()
            began = self.now
            self.play(100 - early, clock=clock)
            self.play(12, loud=False, clock=clock)
            self.assertEqual([e[0] for e in self.log], ["ended"], early)
            self.assertAlmostEqual(clock.ended_at - began, 100 - early, delta=STEP)

    def test_a_pause_well_before_the_end_is_a_pause(self):
        clock = AlbumClock([60, 100], ["CD"] * 2, 1, self.now)
        self.play(60, clock=clock)
        self.play(600, loud=False, clock=clock)
        self.play(20, clock=clock)
        self.assertEqual([e[0] for e in self.log], ["paused", "resumed"])

    def test_last_track_of_unknown_length_ends_after_twenty_seconds_of_silence(self):
        clock = AlbumClock([0, 0], ["CD"] * 2, 1, self.now)
        self.play(200, clock=clock)
        self.play(19, loud=False, clock=clock)
        self.assertEqual([e[0] for e in self.log], ["paused"])
        self.play(1, loud=False, clock=clock)
        self.assertEqual([e[0] for e in self.log], ["paused", "ended"])

    def test_a_long_silence_may_mean_another_disc(self):
        self.play(60)
        self.play(10, loud=False)
        self.play(1)
        self.assertFalse(self.clock.doubtful)
        self.play(16, loud=False)
        self.play(1)
        self.assertTrue(self.clock.doubtful)
        self.clock.move_to(3, self.now)
        self.assertEqual((self.clock.doubtful, self.clock.exact), (False, True))

    def test_pause_stops_the_clock(self):
        self.play(60)
        self.play(600, loud=False)
        self.assertEqual(self.log, [("paused", 0, 65)])
        self.assertAlmostEqual(self.clock.remaining(self.now), 52, delta=0.5)
        self.play(53)
        self.assertEqual([e[0] for e in self.log], ["paused", "resumed", "track"])

    def test_gap_between_tracks_is_not_a_pause(self):
        self.play(108)
        self.play(8, loud=False)
        self.assertEqual(self.log, [])  # Silent across the boundary: wait for sound.
        self.play(1)
        self.assertEqual([e[:2] for e in self.log], [("track", 1)])
        self.assertEqual(self.clock.started_at, 1112)

    def test_stopping_at_a_track_change_never_reaches_the_next_track(self):
        self.play(111)
        self.play(3600, loud=False)
        self.assertEqual([e[0] for e in self.log], ["paused"])

    def test_scrobble_needs_fifteen_seconds_of_sound_once(self):
        self.play(112)
        self.assertEqual(self.clock.index, 1)
        self.play(10)
        self.assertFalse(self.clock.scrobble_due())
        self.play(6)
        self.assertEqual([self.clock.scrobble_due(), self.clock.scrobble_due()], [True, False])

    def test_very_short_track_counts_after_half_of_it(self):
        clock = AlbumClock([60, 13, 60], ["CD"] * 3, 0, self.now)
        self.play(67, clock=clock)
        self.assertEqual((clock.index, clock.scrobble_due()), (1, True))

    def test_end_of_side_and_unknown_length_do_not_move_on(self):
        sides = AlbumClock([10, 10], ["Side A", "Side B"], 0, self.now)
        self.play(10, clock=sides)
        self.play(12, loud=False, clock=sides)
        self.assertEqual((sides.index, self.log[0][0]), (0, "ended"))
        self.log.clear()
        unknown = AlbumClock([10, 0, 10], ["CD"] * 3, 0, self.now)
        self.play(500, clock=unknown)
        self.assertEqual((unknown.index, [e[0] for e in self.log]), (1, ["track"]))

    def test_unknown_length_needs_the_full_fifteen_seconds(self):
        clock = AlbumClock([0, 60], ["CD"] * 2, 0, self.now)
        self.play(14, clock=clock)
        self.assertFalse(clock.scrobble_due())
        self.play(1, clock=clock)
        self.assertTrue(clock.scrobble_due())

    def test_start_of_other_tracks(self):
        clock = AlbumClock([10, 20, 0, 30, 40], ["A", "A", "A", "A", "B"], 1, 1000)
        self.assertEqual([clock.start_of(i) for i in range(5)], [990, 1000, 1020, None, None])

    def test_only_a_track_heard_from_its_start_is_uninterrupted(self):
        self.assertFalse(self.clock.interrupted)  # Clicked as it started.
        self.play(142)
        self.assertFalse(self.clock.interrupted)
        self.play(20, loud=False)
        self.assertTrue(self.clock.interrupted)
        self.play(LENGTHS[1])
        self.assertEqual((self.clock.index, self.clock.interrupted), (2, False))
        self.clock.move_to(5, self.now - 40)
        self.assertTrue(self.clock.interrupted)


class LengthCacheTests(unittest.TestCase):
    def test_lengths_are_added_once_and_the_cache_keeps_its_date(self):
        rel = soldier(lengths=False)
        rel["track_lengths"] = False
        vg.CACHE_FILE.write_text(json.dumps([{**rel, "track_lengths": False}, {"id": 1, "tracks": []}]), encoding="utf-8")
        os.utime(vg.CACHE_FILE, (1_000_000, 1_000_000))
        with mock.patch.object(vg, "DISCOGS_TOKEN", "t"), mock.patch.object(
            vg, "fetch_release_tracks", return_value=soldier()["tracks"]
        ) as fetch:
            self.assertTrue(vg.load_track_lengths(rel))
            self.assertTrue(vg.load_track_lengths(rel))
        fetch.assert_called_once()
        self.assertEqual([t["duration"] for t in rel["tracks"]], [t[2] for t in SOLDIER])
        cached = json.loads(vg.CACHE_FILE.read_text(encoding="utf-8"))
        self.assertEqual((cached[0]["tracks"][1]["duration"], cached[0]["track_lengths"], len(cached)), ("4:23", True, 2))
        self.assertEqual(vg.CACHE_FILE.stat().st_mtime, 1_000_000)  # The daily sync must still run.

    def test_failed_fetch_changes_nothing(self):
        rel = soldier(lengths=False)
        with mock.patch.object(vg, "DISCOGS_TOKEN", "t"), mock.patch.object(vg, "fetch_release_tracks", return_value=None):
            self.assertFalse(vg.load_track_lengths(rel))
        self.assertFalse(rel["track_lengths"])


class EngineTests(unittest.TestCase):
    def setUp(self):
        vg.RECENT_SCROBBLES_FILE.unlink(missing_ok=True)
        self.now = 1_000_000.0
        self.events = []
        self.eng = vinyl_engine.VinylEngine(lambda ev, data: self.events.append((ev, data)))
        self.eng.collection = [soldier()]
        self.sent = []

        class InlineThread:
            def __init__(self, target, args=(), daemon=None):
                self.job = lambda: target(*args)

            def start(self):
                self.job()

        for p in (
            mock.patch.object(vinyl_engine.session_log, "write", lambda *_: None),
            mock.patch.object(vinyl_engine, "threading", mock.Mock(Thread=InlineThread)),
            mock.patch.object(vinyl_engine.time, "time", lambda: self.now),
            mock.patch.object(vg, "submit_listenbrainz", self.record),
        ):
            p.start()
            self.addCleanup(p.stop)

    def record(self, artist, track, album, **kw):
        self.sent.append((artist, track, kw["listened_at"] - 1_000_000))
        return True

    def play(self, sec, loud=True):
        for _ in range(round(sec / STEP)):
            self.now += STEP
            if self.eng._follow is not None:
                self.eng._follow_hear(self.eng._follow, loud, STEP, self.now)

    def last(self, name):
        return [d for ev, d in self.events if ev == name][-1]

    def heard(self, title, artist="Technical Itch"):
        self.eng._follow_check(self.eng._follow, {"artist": artist, "album": "", "title": title}, self.now)

    def test_one_click_scrobbles_the_whole_album(self):
        self.assertTrue(self.eng.lock_release(3353, track_index=0)["ok"])
        self.assertEqual(self.last("follow"), {"state": "following", "remaining": 112, "last": False})
        self.play(sum(LENGTHS) - 8)
        self.assertTrue(self.eng.session.hard_lock)
        self.play(12, loud=False)
        self.assertFalse(self.eng.session.hard_lock)
        self.assertIn(("unlocked", {}), self.events)
        self.assertEqual(self.sent, [(a, t, sum(LENGTHS[:i])) for i, (a, t, _) in enumerate(SOLDIER)])
        self.assertEqual(self.last("now")["track"], "BS9")
        self.assertEqual(self.last("follow"), {"state": "ended", "side": "CD", "last": True})
        self.assertIsNone(self.eng._follow)
        self.assertEqual(self.eng._presence["start"], 1_000_000 + sum(LENGTHS[:15]))

    def test_end_of_a_side_asks_for_the_next_track(self):
        self.eng.collection = [soldier(sides=["1-%d" % i if i < 9 else "2-%d" % i for i in range(1, 17)])]
        self.eng.lock_release(3353, track_index=7)
        self.play(LENGTHS[7] - 5)
        self.play(12, loud=False)
        self.assertTrue(self.eng.session.hard_lock)
        self.assertEqual(self.last("follow"), {"state": "ended", "side": "Disc 1", "last": False})
        self.eng.manual_match(8)
        self.assertEqual(self.eng._follow.index, 8)

    def test_stopping_the_disc_at_a_change_scrobbles_nothing_more(self):
        self.eng.lock_release(3353, track_index=0)
        self.play(114)
        self.play(3000, loud=False)
        self.assertEqual([s[1] for s in self.sent], ["Intro: Precautionary Procedure"])
        self.assertEqual(self.last("follow")["state"], "paused")

    def test_double_click_corrects_the_position(self):
        self.eng.lock_release(3353, track_index=0)
        self.play(40)
        self.eng.manual_match(5)
        self.play(LENGTHS[5] + 20)
        self.assertEqual([s[1] for s in self.sent], ["Intro: Precautionary Procedure", "Deception", "Stack"])

    def test_a_wrong_click_corrected_at_once_is_never_scrobbled(self):
        self.eng.worker_thread = mock.Mock(is_alive=lambda: True)
        self.eng.status = "listening"
        self.eng.lock_release(3353, track_index=1)
        self.play(20)
        self.eng.manual_match(2)
        self.now += 1
        self.eng.manual_match(3)
        self.assertEqual([s[1] for s in self.sent], ["The Beckoning"])
        self.play(LENGTHS[3] + 20)
        self.assertEqual(self.sent[1:], [("DJ Friction", "Photon (Remix)", 21), ("Future Cut, Marcus Intalex", "Plastic", 21 + LENGTHS[3])])

    def test_shazam_moves_the_clock_after_two_checks(self):
        self.eng.lock_release(3353, track_index=1)
        self.play(100)
        self.heard("Stack")
        self.assertEqual(self.eng._follow.index, 1)
        self.play(30)
        self.heard("Stack")
        self.assertEqual(self.eng._follow.index, 6)
        self.play(20)
        self.assertEqual([s[1] for s in self.sent], ["The Beckoning", "Stack"])

    def test_neighbour_near_a_change_and_other_records_do_not_move_it(self):
        self.eng.lock_release(3353, track_index=5)
        self.play(LENGTHS[5] - 20)
        for _ in range(3):
            self.heard("Stack")  # The next track is already being mixed in.
            self.heard("Unknown", "Somebody")
        self.assertEqual((self.eng._follow.index, self.eng._follow_vote[0]), (5, -1))

    def test_shazam_naming_the_track_before_never_moves_an_exact_clock(self):
        self.eng.lock_release(3353, track_index=5)
        self.play(LENGTHS[5] + 100)
        for _ in range(3):
            self.heard("Deception")  # Still playing underneath.
            self.play(30)
        self.assertEqual(self.eng._follow.index, 6)
        self.assertEqual([s[1] for s in self.sent], ["Deception", "Stack"])

    def test_an_old_answer_is_not_twice_in_a_row(self):
        self.eng.lock_release(3353, track_index=1)
        self.play(20)
        self.heard("Stack")
        self.play(200)
        self.heard("Stack")
        self.assertEqual(self.eng._follow.index, 1)

    def test_a_corrected_track_is_scrobbled_once(self):
        self.eng.lock_release(3353, track_index=1)
        self.play(LENGTHS[1] + 20)
        for _ in range(2):  # A wrong answer from Shazam moves the clock to track 7...
            self.heard("Stack")
            self.play(30)
        self.assertFalse(self.eng._follow.exact)
        for _ in range(2):  # ...and a right one back to track 3, which already counted.
            self.heard("Sawn Off", "Usual Suspects")
            self.play(30)
        self.assertEqual(self.eng._follow.index, 2)
        self.assertEqual([s[1] for s in self.sent], ["The Beckoning", "Sawn Off", "Stack"])
        self.play(LENGTHS[2])
        self.assertEqual([s[1] for s in self.sent][3:], ["Photon (Remix)"])

    def test_clicking_a_track_again_counts_again(self):
        self.eng.lock_release(3353, track_index=1)
        self.play(LENGTHS[1] + 400)
        self.eng.manual_match(1)
        self.play(LENGTHS[1] + 20)
        self.assertEqual([s[1] for s in self.sent], ["The Beckoning", "Sawn Off", "Photon (Remix)", "The Beckoning", "Sawn Off"])

    def test_unlock_stop_and_a_new_lock_end_following(self):
        for end in (self.eng.unlock, lambda: self.eng.lock_release(3353)):
            self.eng.lock_release(3353, track_index=0)
            self.assertIsNotNone(self.eng._follow)
            end()
            self.assertIsNone(self.eng._follow)
            self.assertEqual(self.last("follow"), {"state": "off"})
        self.eng.lock_release(3353, track_index=0)
        self.eng.worker_thread = mock.Mock(is_alive=lambda: True)
        self.eng.status = "listening"
        self.assertTrue(self.eng.stop_listening()["ok"])
        self.assertIsNone(self.eng._follow)

    def test_without_lengths_it_stays_on_the_clicked_track(self):
        self.eng.collection = [soldier(lengths=False)]
        self.eng.lock_release(3353, track_index=0)
        self.assertEqual(self.last("follow"), {"state": "following", "remaining": None, "last": False})
        self.play(900)
        self.assertEqual((self.eng._follow.index, len(self.sent)), (0, 1))

    def test_lengths_that_arrive_after_the_click_still_start_the_clock(self):
        rel = soldier(lengths=False)
        self.eng.collection = [rel]
        jobs = []

        def late(release):
            release.update(tracks=soldier()["tracks"], track_lengths=True)
            return True

        class Later:
            def __init__(self, target, args=(), daemon=None):
                self.job = lambda: target(*args)

            def start(self):
                jobs.append(self.job)

        with mock.patch.object(vg, "DISCOGS_TOKEN", "t"), mock.patch.object(vg, "load_track_lengths", late), mock.patch.object(
            vinyl_engine, "threading", mock.Mock(Thread=Later)
        ):
            self.eng.lock_release(3353, track_index=0)
            self.now += 3
            jobs[0]()
        self.assertEqual(self.last("follow")["remaining"], 109)

    def test_click_without_a_lock_does_not_follow(self):
        self.eng._set_tracklist(self.eng.collection[0])
        self.eng.manual_match(0)
        self.assertIsNone(self.eng._follow)

    def test_recognized_track_is_followed_only_when_its_start_is_known(self):
        self.eng.lock_release(3353)
        match = self.eng.collection[0]
        self.eng._follow_detected(match, 6, self.now)
        self.assertIsNone(self.eng._follow)
        self.eng._last_hit_ts = self.now - 27  # The track before it was still heard one sample ago.
        self.eng._follow_detected(match, 6, self.now)
        self.assertEqual(self.eng._follow.index, 6)
        self.assertLess(self.eng._follow.elapsed(self.now), 27)
        self.eng._last_hit_ts, self.eng._sound_since = 0.0, self.now - 14
        self.eng._follow_detected(match, 0, self.now)
        self.assertEqual(self.eng._follow.elapsed(self.now), 14)

    def test_mix_tracklist_names_the_artists_and_the_lock_has_the_cover(self):
        self.eng.lock_release(3353)
        self.assertEqual(self.eng.tracklist["tracks"][1]["artist"], "Konflict")
        self.assertEqual((self.last("locked")["art_url"], self.eng.locked_release()["art_url"]), ("cover.jpg", "cover.jpg"))

    def test_the_real_loop_follows_checks_and_stops(self):
        """_listen_loop with a scripted sound card: two short tracks, one Shazam check, then the end."""
        rel = soldier()
        rel["tracks"] = [{**t, "duration": "0:40"} for t in rel["tracks"][:2]]
        self.eng.collection = [rel]
        rpc = mock.AsyncMock()
        checks = []
        feed = {}

        @contextmanager
        def fake_capture(_dev, on_block, level_fn=None, sample_rate=44100):
            feed["block"] = on_block
            yield

        real_sleep = asyncio.sleep

        async def fake_sleep(sec):
            await real_sleep(0)
            self.now += sec
            if sec == 0.25:
                feed["block"](np.full(11025, 0.1, dtype=np.float32))

        async def fake_identify(_shazam, wav_path, _log):
            checks.append(os.path.exists(wav_path))
            os.remove(wav_path)
            return None

        def fake_record(*_a, **_k):
            self.eng.stop_event.set()  # Back in the normal loop: following is over.
            return None, None, -90.0, -78.0

        async def fake_connect(*_a, **_k):
            return rpc

        self.eng.inputs = mock.MagicMock(**{"interrupted.return_value": False, "changed.return_value": False})
        self.eng.lock_release(3353, track_index=0)
        with mock.patch.object(vg, "open_capture", fake_capture), mock.patch.object(
            vinyl_engine.asyncio, "sleep", fake_sleep
        ), mock.patch.object(vg, "identify_track", fake_identify), mock.patch.object(
            vg, "record_audio_snippet", fake_record
        ), mock.patch.object(vg, "connect_discord_rpc", fake_connect), mock.patch.object(
            vinyl_engine.Shazam, "__init__", lambda self, *a, **k: None
        ):
            asyncio.run(self.eng._listen_loop())
        logs = [d["message"] for ev, d in self.events if ev == "log"]
        self.assertEqual([m for m in logs if "[Error]" in m], [])
        self.assertEqual([s[1:] for s in self.sent], [("Intro: Precautionary Procedure", 0), ("The Beckoning", 40)])
        self.assertTrue(checks and all(checks))
        self.assertTrue(any("End of the album" in m for m in logs))
        self.assertIn("The Beckoning", rpc.update.await_args.kwargs["details"])


if __name__ == "__main__":
    unittest.main()
