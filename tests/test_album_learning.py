"""Learning an album and recognizing it later, with the real listen loop on a made-up disc and clock."""
import asyncio
import os
import sys
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

os.environ["APPDATA"] = tempfile.mkdtemp(prefix="vinylspin_learn_test_")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import offline  # noqa: E402,F401 - before vinyl_gui
import numpy as np  # noqa: E402

import vinyl_engine  # noqa: E402
import vinyl_gui as vg  # noqa: E402
from test_album_prints import RATE, SONGS, song  # noqa: E402

T0 = 1_000_000.0
DISC = [np.repeat(s, 4) for s in SONGS[:4]]  # Four tracks of 60 s at 44.1 kHz.
SILENCE = np.zeros(44100 * 40, np.float32)
OTHER = np.repeat(song(50, 60), 4)


def mix(seconds=88, blend=70):
    """Four tracks, each still playing under the first ``blend`` seconds of the next, as on a DJ mix."""
    own = [song(60 + i, seconds) for i in range(4)]
    out = [own[0]]
    for before, track in zip(own, own[1:]):
        track = track * 0.7
        track[: blend * RATE] += before[5 * RATE : (5 + blend) * RATE]
        out.append(track)
    return [np.repeat(t, 4) for t in out]


def album(rid=1, lengths=True, title="Mix", tracks=4, length="1:00"):
    names = ["Opening", "Second", "Third", "Last"][:tracks]
    return {
        "id": rid, "artist": "Various", "norm_artist": "various", "title": title, "norm_title": title.lower(),
        "year": 1999, "format_str": "CD, Compilation, Mixed", "cover_image": "",
        "tracks": [
            {"title": f"{n} {title}", "norm": vg.normalize(f"{n} {title}"), "position": str(i + 1), "artist": f"Artist {i}",
             **({"duration": length} if lengths else {})}
            for i, n in enumerate(names)
        ],
        "track_lengths": lengths,
    }


class LearningTests(unittest.TestCase):
    def setUp(self):
        self.now = T0
        self.sent = []
        self.shazam = {}  # Second -> what Shazam answers from then on.
        self.todo = []  # (second, action) while listening.
        self.on_block = None
        self.sound = SILENCE
        vg.RECENT_SCROBBLES_FILE.unlink(missing_ok=True)
        for f in (vg.APP_DATA_DIR / "album_prints").glob("*.npz"):
            f.unlink()

        class InlineThread:
            def __init__(self, target, args=(), daemon=None):
                self.job = lambda: target(*args)

            def start(self):
                self.job()

        real_sleep = asyncio.sleep

        async def fake_sleep(sec):
            await real_sleep(0)
            start = self.now
            self.advance(sec)
            if self.on_block and self.now > start:
                self.on_block(self.heard(start, self.now))

        async def inline(fn, *args):
            return fn(*args)

        @contextmanager
        def capture(_dev, on_block, *_a, **_k):
            self.on_block = on_block
            yield
            self.on_block = None

        def record(_dev, seconds, _rate, _log, _level, should_abort, on_sound=None):
            start = self.now
            while self.now < start + seconds:
                self.advance(0.25)
                if should_abort():
                    return None, None, -120.0, -120.0
            samples = self.heard(start, self.now)
            return ("missing.wav", samples, -20.0, -10.0) if vg.is_loud(samples) else (None, None, -90.0, -90.0)

        async def identify(_shazam, wav_path, _log):
            if os.path.exists(wav_path):
                os.remove(wav_path)
            answers = [a for sec, a in sorted(self.shazam.items()) if self.now - T0 >= sec]
            title = answers[-1] if answers else None
            return title and {"artist": "Artist", "title": title, "album": "", "cover": "", "source": "shazam"}

        async def connect(*_a, **_k):
            return self.rpc

        self.rpc = mock.AsyncMock()
        for p in (
            mock.patch.object(vinyl_engine.session_log, "write", lambda *_: None),
            mock.patch.object(vinyl_engine.threading, "Thread", InlineThread),
            mock.patch.object(vinyl_engine.time, "time", lambda: self.now),
            mock.patch.object(vinyl_engine.asyncio, "sleep", fake_sleep),
            mock.patch.object(vinyl_engine.asyncio, "to_thread", inline),
            mock.patch.object(vinyl_engine.Shazam, "__init__", lambda self, *a, **k: None),
            mock.patch.object(vg, "open_capture", capture),
            mock.patch.object(vg, "record_audio_snippet", record),
            mock.patch.object(vg, "identify_track", identify),
            mock.patch.object(vg, "connect_discord_rpc", connect),
            mock.patch.object(vg, "submit_listenbrainz", self.record_scrobble),
            mock.patch.object(vg, "MEDIA_FORMAT", "cd"),
            mock.patch.object(vg, "RECORD_SECONDS", 12),
            mock.patch.object(vg, "LISTEN_INTERVAL_SEC", 15),
            mock.patch.object(vg, "DISCOGS_TOKEN", ""),
        ):
            p.start()
            self.addCleanup(p.stop)
        self.new_engine()

    def new_engine(self, *collection):
        """The app starts: nothing is known except what is on disk."""
        self.events = []
        self.eng = vinyl_engine.VinylEngine(lambda ev, data: self.events.append((ev, data)))
        self.eng.inputs = mock.MagicMock(**{"interrupted.return_value": False, "changed.return_value": False})
        self.eng.collection = list(collection) or [album()]
        self.sent.clear()
        vg.RECENT_SCROBBLES_FILE.unlink(missing_ok=True)

    def record_scrobble(self, _artist, track, _album, **kw):
        self.sent.append((track.split()[0], round(kw["listened_at"] - T0)))
        return True

    def advance(self, sec):
        self.now += sec
        while self.todo and self.now - T0 >= self.todo[0][0]:
            self.todo.pop(0)[1]()

    def heard(self, start, end):
        a, b = round((start - T0) * 44100), round((end - T0) * 44100)
        x = self.sound[a:b]
        return np.pad(x, (0, b - a - len(x)))

    def listen(self, sound, todo=(), stop=None):
        """Play ``sound`` from second 0 with the app listening."""
        self.now, self.sound = T0, np.concatenate(sound)
        end = stop or len(self.sound) / 44100 + 40
        self.todo = sorted([*todo, (end, self.eng.stop_event.set)], key=lambda t: t[0])
        self.eng.stop_event.clear()
        self.eng.worker_thread = mock.Mock(is_alive=lambda: True)
        while self.todo and self.todo[0][0] <= 0:
            self.todo.pop(0)[1]()
        asyncio.run(self.eng._listen_loop())
        self.assertEqual([m for m in self.logs() if "[Error]" in m], [])

    def logs(self):
        return [d["message"] for ev, d in self.events if ev == "log"]

    def last(self, name):
        return [d for ev, d in self.events if ev == name][-1]

    def learned(self, rid=1):
        rel = self.eng._release(rid)
        return sorted(self.eng.prints.lengths(rid, self.eng._titles(rel)))

    def teach(self, *collection, rid=1):
        self.new_engine(*collection)
        self.listen(DISC, [(0, lambda: self.eng.lock_release(rid, 0))])

    def click(self, sec, index):
        return sec, lambda: self.eng.manual_match(index)

    # ---- learning ----
    def test_playing_a_locked_album_learns_it_and_the_next_play_needs_no_click(self):
        self.teach()
        self.assertEqual(self.learned(), [0, 1, 2, 3])
        self.assertEqual(self.last("learned"), {"release_id": 1, "learned": 4, "total": 4, "available": True})
        self.assertEqual(self.sent, [("Opening", 0), ("Second", 60), ("Third", 120), ("Last", 180)])

        self.new_engine()
        self.listen([DISC[1][30 * 44100 :], *DISC[2:]])  # From the middle of track 2.
        self.assertEqual([t for t, _ in self.sent], ["Second", "Third", "Last"])
        for (_, at), expected in zip(self.sent, (-30, 30, 90)):
            self.assertAlmostEqual(at, expected, delta=1)
        self.assertEqual([d["source"] for ev, d in self.events if ev == "now"], ["learned", "follow", "follow"])
        self.assertEqual(self.last("now")["release_id"], 1)
        self.assertFalse(self.eng.session.hard_lock)

    def test_only_tracks_heard_from_start_to_end_are_learned(self):
        gap = SILENCE[: 20 * 44100]
        sound = [DISC[0], DISC[1][: 30 * 44100], gap, DISC[1][30 * 44100 :], DISC[2][: 40 * 44100], DISC[3]]
        self.new_engine()  # Paused in track 2, skipped out of track 3.
        self.listen(sound, [(0, lambda: self.eng.lock_release(1, 0)), self.click(180, 3)])
        self.assertEqual(self.learned(), [0, 3])

    def test_a_track_whose_start_was_not_recorded_is_not_learned(self):
        self.new_engine()
        self.now = T0 - 20
        self.eng.lock_release(1, 0)  # Start Listening was pressed 20 s after the click.
        self.listen([DISC[0][20 * 44100 :], *DISC[1:]])
        self.assertEqual(self.learned(), [1, 2, 3])

    def test_nothing_is_learned_without_a_lock(self):
        self.teach()
        self.eng.prints.forget(1)
        self.new_engine(album(tracks=4))
        self.eng._set_tracklist(self.eng.collection[0])
        self.listen(DISC, [self.click(0, 0)])
        self.assertEqual(self.learned(), [])

    def test_album_without_lengths_is_learned_by_clicking_and_then_plays_by_itself(self):
        self.new_engine(album(lengths=False))
        self.listen(
            [*DISC, SILENCE],
            [(0, lambda: self.eng.lock_release(1, 0)), self.click(60.5, 1), self.click(120.5, 2), self.click(180.5, 3)],
        )
        self.assertEqual(self.learned(), [0, 1, 2, 3])
        self.assertEqual([t for t, _ in self.sent], ["Opening", "Second", "Third", "Last"])

        self.new_engine(album(lengths=False))
        self.listen(DISC)
        self.assertEqual([t for t, _ in self.sent], ["Opening", "Second", "Third", "Last"])
        for (_, at), expected in zip(self.sent, (0, 60, 120, 180)):
            self.assertAlmostEqual(at, expected, delta=2)

    def test_the_previous_track_playing_on_in_a_mix_does_not_move_the_clock(self):
        disc = mix()
        self.new_engine(album(length="1:28"))
        self.listen(disc, [(0, lambda: self.eng.lock_release(1, 0))])
        self.assertEqual(self.sent, [("Opening", 0), ("Second", 88), ("Third", 176), ("Last", 264)])
        self.assertEqual(self.learned(), [0, 1, 2, 3])
        for i, track in enumerate(disc):  # Each was learned from its own start.
            found = self.eng.prints.match(track[74 * 44100 : 86 * 44100 : 4])
            self.assertEqual((found.index, found.sure, round(found.position)), (i, True, 74))

        self.new_engine(album(length="1:28"))
        self.listen(disc)  # And the second play names every track once.
        self.assertEqual([t for t, _ in self.sent], ["Opening", "Second", "Third", "Last"])

    # ---- a CD changer ----
    def test_after_the_album_the_lock_ends_and_the_next_disc_is_recognized(self):
        other = album(2, title="Owned")
        self.shazam = {260: "Opening Owned"}
        self.new_engine(album(), other)
        # The last track ends 8 s before its length on Discogs; the changer needs 20 s.
        sound = [*DISC[:3], DISC[3][: 52 * 44100], SILENCE[: 20 * 44100], OTHER, OTHER]
        self.listen(sound, [(0, lambda: self.eng.lock_release(1, 0))])
        self.assertEqual([t for t, _ in self.sent], ["Opening", "Second", "Third", "Last", "Opening"])
        self.assertEqual(self.last("now")["release_id"], 2)
        self.assertEqual(self.learned(), [0, 1, 2, 3])
        self.assertFalse(self.eng.session.hard_lock)
        self.assertIn(("unlocked", {}), self.events)

    def test_the_lock_stays_at_the_end_of_a_side(self):
        rel = album()
        for t, position in zip(rel["tracks"], ("A1", "A2", "B1", "B2")):
            t["position"] = position
        self.new_engine(rel)
        sound = [*DISC[:2], SILENCE, *DISC[2:], SILENCE]
        self.listen(sound, [(0, lambda: self.eng.lock_release(1, 0)), self.click(160, 2), (165, self.check_locked)])
        self.assertEqual(self.sent, [("Opening", 0), ("Second", 60), ("Third", 160), ("Last", 220)])
        self.assertEqual(self.learned(), [0, 1, 2, 3])
        self.assertFalse(self.eng.session.hard_lock)

    def check_locked(self):
        self.assertTrue(self.eng.session.hard_lock)

    def test_another_disc_in_the_middle_of_a_locked_album(self):
        long = [np.concatenate([d, d, d]) for d in DISC]
        sound = [long[0], long[1][: 60 * 44100], SILENCE[: 20 * 44100], OTHER, OTHER, OTHER, OTHER]
        other = album(2, title="Owned", length="3:00")
        with self.subTest("not learned yet, recognized by Shazam"):
            self.shazam = {262: "Second Owned"}
            self.new_engine(album(length="3:00"), other)
            self.listen(sound, [(0, lambda: self.eng.lock_release(1, 0))])
            self.assertEqual([t for t, _ in self.sent], ["Opening", "Second", "Second"])
            self.assertEqual((self.last("now")["release_id"], self.eng.session.hard_lock), (2, False))
            self.assertEqual(self.learned(), [0])
        with self.subTest("learned, and the new disc is unknown"):
            self.shazam = {}
            self.new_engine(album(length="3:00"))
            self.listen(long, [(0, lambda: self.eng.lock_release(1, 0))])
            self.assertEqual(self.learned(), [0, 1, 2, 3])
            self.new_engine(album(length="3:00"))
            self.listen(sound, [(0, lambda: self.eng.lock_release(1, 0))])
            self.assertEqual([t for t, _ in self.sent], ["Opening", "Second"])
            self.assertFalse(self.eng.session.hard_lock)

    def test_after_a_long_silence_nothing_is_learned_until_a_click(self):
        sound = [DISC[0], DISC[1][: 30 * 44100], SILENCE, DISC[1][30 * 44100 :], *DISC[2:]]
        self.new_engine()
        self.listen(sound, [(0, lambda: self.eng.lock_release(1, 0))])
        self.assertEqual([t for t, _ in self.sent], ["Opening", "Second", "Third", "Last"])
        self.assertEqual(self.learned(), [0])
        self.eng.prints.forget(1)
        self.new_engine()
        self.listen(sound, [(0, lambda: self.eng.lock_release(1, 0)), self.click(220, 3)])
        self.assertEqual(self.learned(), [0, 3])

    def test_shazam_that_never_answers_does_not_stop_the_learned_checks(self):
        self.teach()

        async def hang(_shazam, wav_path, _log):
            os.remove(wav_path)
            await asyncio.Event().wait()

        self.new_engine()
        with mock.patch.object(vg, "identify_track", hang):  # Track 2 is unknown to the app; then a skip to track 4.
            album_ = self.eng.prints._album(1, self.eng._titles(self.eng.collection[0]))
            del album_.tracks[1]
            album_._index = None
            self.listen(
                [DISC[0], DISC[1][: 30 * 44100], DISC[3], SILENCE], [(0, lambda: self.eng.lock_release(1, 0))]
            )
            self.assertEqual(self.learned(), [0, 2, 3])  # Track 2 was not heard to its end.
        self.assertEqual([t for t, _ in self.sent], ["Opening", "Second", "Last"])

    def test_forget_and_the_lock_badge(self):
        self.teach()
        self.eng.lock_release(1)
        self.assertEqual({k: self.eng.locked_release()[k] for k in ("learned", "total")}, {"learned": 4, "total": 4})
        self.assertTrue(self.eng.forget_album("1")["ok"])
        self.assertEqual(self.last("learned"), {"release_id": 1, "learned": 0, "total": 4, "available": True})
        self.assertFalse(self.eng.forget_album(1)["ok"])
        self.assertFalse(self.eng.forget_album(99)["ok"])
        self.new_engine()
        self.listen(DISC[:2])
        self.assertEqual(self.sent, [])

    # ---- recognizing ----
    def test_music_that_was_not_learned_is_not_mistaken_for_it(self):
        self.teach()
        self.new_engine()
        self.listen([OTHER, np.repeat(song(51, 60), 4)])
        self.assertEqual(self.sent, [])
        self.assertFalse(any("[Learned]" in m for m in self.logs()))

    def test_a_lock_on_another_album_refuses_it(self):
        self.teach()
        self.new_engine(album(), album(2, title="Other"))
        self.listen(DISC[:2], [(0, lambda: self.eng.lock_release(2))])
        self.assertEqual(self.sent, [])
        self.assertTrue(any("ignored while locked" in m for m in self.logs()))

    def test_locked_and_started_in_the_middle(self):
        self.teach()
        self.new_engine()
        self.listen([DISC[2][20 * 44100 :], DISC[3]], [(0, lambda: self.eng.lock_release(1))])
        self.assertEqual([t for t, _ in self.sent], ["Third", "Last"])

    def test_skipping_a_track_is_noticed(self):
        self.teach()
        self.new_engine()
        self.listen([DISC[0][: 40 * 44100], DISC[2], DISC[3]])
        self.assertEqual([t for t, _ in self.sent], ["Opening", "Third", "Last"])

    def test_changing_the_record_without_a_lock_stops_following(self):
        self.teach()
        self.new_engine()
        self.listen([DISC[0][: 45 * 44100], SILENCE[: 15 * 44100], OTHER, OTHER])
        self.assertEqual([t for t, _ in self.sent], ["Opening"])
        self.new_engine()
        self.listen([DISC[0][: 40 * 44100], OTHER, OTHER])  # No silence at all.
        self.assertEqual([t for t, _ in self.sent], ["Opening"])
        self.assertIsNone(self.eng._follow)

    def test_pause_without_a_lock_goes_on_without_a_second_scrobble(self):
        self.teach()
        self.new_engine()
        self.listen([DISC[1][: 40 * 44100], SILENCE, DISC[1][40 * 44100 :], DISC[2]])
        self.assertEqual([t for t, _ in self.sent], ["Second", "Third"])

    def test_track_paused_before_it_counted_is_scrobbled_later(self):
        self.teach()
        self.new_engine()
        self.listen([DISC[0][55 * 44100 :], DISC[1][: 8 * 44100], SILENCE, DISC[1]], [(0, lambda: None)])
        self.assertEqual([t for t, _ in self.sent].count("Second"), 1)

    def test_a_discogs_sync_while_following_changes_nothing(self):
        self.teach()
        self.new_engine()
        self.listen(DISC, [(30, lambda: setattr(self.eng, "collection", [album()]))])
        self.assertEqual([t for t, _ in self.sent], ["Opening", "Second", "Third", "Last"])
        self.assertFalse(any("no longer sounds" in m for m in self.logs()))

    def test_same_music_on_two_albums_prefers_the_locked_one(self):
        self.teach(album(1), album(2))
        self.eng.prints.forget(1)
        self.teach(album(1), album(2))
        self.teach(album(1), album(2), rid=2)
        for rid in (1, 2):
            self.new_engine(album(1), album(2))
            self.listen([DISC[1][10 * 44100 :], DISC[2]], [(0, lambda: self.eng.lock_release(rid))])
            self.assertEqual(self.last("now")["release_id"], rid)

    def test_release_removed_from_the_collection_is_ignored(self):
        self.teach()
        self.new_engine(album(2, title="Other"))
        self.listen(DISC[:2])
        self.assertEqual(self.sent, [])


if __name__ == "__main__":
    unittest.main()
