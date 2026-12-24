import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ["APPDATA"] = tempfile.mkdtemp(prefix="vinylspin_off_test_")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import vinyl_engine  # noqa: E402
import vinyl_gui as vg  # noqa: E402
from off_collection import OffCollectionState  # noqa: E402


class StateTests(unittest.TestCase):
    def setUp(self):
        self.s = OffCollectionState(54.0)

    def hear(self, artist, track, now, leaving=False):
        return self.s.observe(artist, track, "Album", "", leaving_release=leaving, now=now)

    def ask(self, artist="Slowdive", track="Alison", start=0):
        self.hear(artist, track, start)
        return self.hear(artist, track, start + 27)

    def test_one_stray_hit_never_asks(self):
        self.assertEqual(self.hear("Dmcs", "152Hz", 0).kind, "pending")
        self.assertIsNone(self.s.prompt())

    def test_two_hits_in_a_row_ask(self):
        d = self.ask()
        self.assertEqual((d.kind, d.hits, d.required), ("ask", 2, 2))
        self.assertEqual(d.track.heard_at, 0)  # First heard, not when it was confirmed.
        self.assertEqual(self.s.prompt()["artist"], "Slowdive")

    def test_three_hits_are_needed_to_leave_an_active_release(self):
        kinds = [self.hear("PBP", "nWo", t, leaving=True).kind for t in (0, 27, 54)]
        self.assertEqual(kinds, ["pending", "pending", "ask"])

    def test_broken_or_expired_chain_starts_over(self):
        self.hear("Slowdive", "Alison", 0)
        self.s.break_chain()
        self.assertEqual(self.hear("Slowdive", "Alison", 27).kind, "pending")
        self.assertEqual(self.hear("Slowdive", "Alison", 200).kind, "pending")

    def test_same_track_keeps_playing_is_unchanged(self):
        self.ask()
        self.assertEqual(self.hear("Slowdive", "Alison", 54).kind, "unchanged")
        self.assertEqual(self.s.prompt()["held"], 1)

    def test_next_track_is_held_under_the_same_card(self):
        self.ask()
        self.assertEqual(self.ask(track="Machine Gun", start=300).kind, "held")
        p = self.s.prompt()
        self.assertEqual((p["held"], p["more"], p["track"]), (2, 0, "Machine Gun"))

    def test_approve_returns_held_oldest_first_then_tracks_go_through(self):
        rid = self.ask().record.id
        self.ask(track="Machine Gun", start=300)
        held, current = self.s.approve(rid)
        self.assertEqual([(h.track, h.heard_at) for h in held], [("Alison", 0), ("Machine Gun", 300)])
        self.assertTrue(current)
        self.assertIsNone(self.s.prompt())
        self.assertIsNone(self.s.approve(rid))  # A second click does nothing.
        self.assertEqual(self.ask(track="40 Days", start=600).kind, "scrobble")

    def test_ignore_stays_quiet_even_after_a_collection_record(self):
        self.s.ignore(self.ask().record.id)
        self.s.on_collection_track(is_new=True)
        self.assertEqual(self.ask(track="Machine Gun", start=300).kind, "ignored")
        self.assertIsNone(self.s.prompt())

    def test_new_collection_track_ends_approval_but_keeps_unanswered_cards(self):
        self.s.approve(self.ask().record.id)
        self.ask("Lush", "Ladykillers", 300)
        self.s.on_collection_track(is_new=True)
        self.assertEqual(self.s.prompt()["artist"], "Lush")
        self.assertEqual(self.ask(track="Machine Gun", start=600).kind, "ask")

    def test_late_approval_is_not_current_after_a_collection_track(self):
        rid = self.ask().record.id
        self.s.on_collection_track(is_new=False)
        self.assertFalse(self.s.approve(rid)[1])

    def test_newest_card_first(self):
        self.ask("Slowdive", "Alison", 0)
        rid = self.ask("Lush", "Ladykillers", 300).record.id
        self.assertEqual((self.s.prompt()["artist"], self.s.prompt()["more"]), ("Lush", 1))
        self.s.ignore(rid)
        self.assertEqual((self.s.prompt()["artist"], self.s.prompt()["more"]), ("Slowdive", 0))

    def test_names_without_latin_letters_stay_distinct(self):
        self.hear("\u30dc\u30ea\u30b9", "\u82b1", 0)
        self.assertEqual(self.hear("\u30dc\u30ea\u30b9", "\u6708", 27).kind, "pending")
        self.assertEqual(self.hear("\u30dc\u30ea\u30b9", "\u6708", 54).kind, "ask")
        self.assertEqual(self.ask("\u5225\u4eba", "\u6b4c", 300).kind, "ask")


OWNED = {
    "id": 7, "artist": "Tool", "norm_artist": "tool", "title": "Lateralus", "norm_title": "lateralus", "year": 2001,
    "format_str": "Vinyl, LP", "cover_image": "", "tracks": [{"title": "Schism", "position": "A1"}, {"title": "Parabola", "position": "A2"}],
}
STARSPAWN = {
    "id": 26409224, "artist": "Blood Incantation", "title": "Starspawn", "year": "2018", "format_str": "CD, Album",
    "cover_image": "", "off_collection": True,
    "tracks": [{"title": "Vitrification Of Blood (Part 1)", "position": "1"}, {"title": "Chaoplasm", "position": "2"},
               {"title": "Starspawn", "position": "3"}],
}
BLOOD = ("Blood Incantation", "Vitrification of Blood (Pt. 1)", "Starspawn")
CHAO = ("Blood Incantation", "Chaoplasm", "Starspawn")
X, Y, Z = ("Slowdive", "Alison"), ("Slowdive", "Machine Gun"), ("Slowdive", "40 Days")
SCHISM = ("Tool", "Schism")




def tracklist(*pairs):
    return [{"title": t, "norm": vg.normalize(t), "position": str(i), "artist": a} for i, (a, t) in enumerate(pairs, 1)]


SOLDIER = {"id": 3353, "title": "Dieselboy - A Soldier's Story", "year": "1999", "cover_image": "ss.jpg", "formats": [{"name": "CD"}]}
ARMAGEDDON = {"id": 22297, "title": "Various - Armageddon (Drum And Bass)", "formats": [{"name": "CD"}]}
ARMAGEDDON_2 = {**ARMAGEDDON, "id": 6720861}  # Another pressing.
MIX_TRACKLISTS = {
    3353: tracklist(
        ("Dieselboy", "Intro"), ("Konflict", "The Beckoning"), ("Usual Suspects + Fierce", "Sawn Off"),
        ("DJ Friction", "Photon (Remix)"), ("Technical Itch", "Deception"),
    ),
    22297: tracklist(("Konflict", "The Beckoning"), ("Loxy", "Other"), ("Usual Suspects", "Sawn Off")),
}
MIX_TRACKLISTS[6720861] = MIX_TRACKLISTS[22297]
SEARCH = {
    "The Beckoning": {r["id"]: r for r in (ARMAGEDDON, ARMAGEDDON_2, SOLDIER)},
    "Sawn Off": {r["id"]: r for r in (ARMAGEDDON, ARMAGEDDON_2, SOLDIER)},
    "Deception": {3353: SOLDIER},
}
BECKONING, SAWN = ("Konflict", "The Beckoning"), ("Usual Suspects & Fierce", "Sawn Off")
PHOTON, DECEPTION = ("DJ Friction", "Photon (Remix)"), ("Tech Itch", "Deception")


class FindReleaseByTracksTests(unittest.TestCase):
    def find(self, *heard, lists=MIX_TRACKLISTS):
        self.log = []
        with mock.patch.object(vg, "fetch_release_tracks", lambda rid, _h: lists[rid]):
            res = vg.find_release_by_tracks(list(heard), [SEARCH.get(t, {}) for _, t in heard], self.log.append)
        return res and res["id"]

    def test_the_only_album_with_both_tracks_wins(self):
        self.assertEqual(self.find(BECKONING, DECEPTION), 3353)

    def test_tracks_that_follow_each_other_break_a_tie(self):
        self.assertEqual(self.find(BECKONING, SAWN), 3353)

    def test_a_real_tie_waits_for_the_next_track(self):
        both = {**MIX_TRACKLISTS, 22297: tracklist(BECKONING, SAWN)}
        self.assertIsNone(self.find(BECKONING, SAWN, lists=both))
        self.assertIn("next track", self.log[0])
        self.assertEqual(self.find(BECKONING, SAWN, DECEPTION, lists=both), 3353)

    def test_a_search_hit_without_the_track_is_not_enough(self):
        self.assertIsNone(self.find(BECKONING, DECEPTION, lists={3353: tracklist(("Konflict", "The Beckoning"))}))


class SearchTests(unittest.TestCase):
    def search(self, *pages):
        replies = [mock.Mock(status_code=200, json=lambda p=p: {"results": [{"id": i} for i in p]}) for p in pages]
        with mock.patch.object(vg, "DISCOGS_TOKEN", "t"), mock.patch.object(vg.requests, "get", side_effect=replies) as get:
            found = vg.search_track_releases("Tech Itch feat. X", "Stack (Remix)", "cd", lambda *_: None)
        return list(found), [c.kwargs["params"]["q"] for c in get.call_args_list]

    def test_few_hits_also_search_by_the_last_word_of_the_artist(self):
        self.assertEqual(self.search([1], [1, 3353]), ([1, 3353], ["Tech Itch Stack", "Itch Stack"]))

    def test_enough_hits_need_one_search(self):
        self.assertEqual(self.search(range(12))[1], ["Tech Itch Stack"])


class LoopTests(unittest.TestCase):
    """The real _listen_loop with a scripted recognizer and a clock that advances 27 s per sample."""

    def setUp(self):
        vg.MISSING_FILE.unlink(missing_ok=True)
        vg.RECENT_SCROBBLES_FILE.unlink(missing_ok=True)
        self.rpc = mock.AsyncMock()
        self.events: list[tuple[str, dict]] = []
        self.eng = vinyl_engine.VinylEngine(lambda ev, data: self.events.append((ev, data)))
        self.eng.collection = [dict(OWNED)]
        self.clock = 1_000_000.0

        async def fake_connect(*_a, **_k):
            return self.rpc

        async def fake_identify(*_a, **_k):
            self.clock += 27
            item = self.script.pop(0)
            if not self.script:
                self.eng.stop_event.set()
            if callable(item):
                item()
                return None
            return item and {"artist": item[0], "title": item[1], "album": item[2] if len(item) > 2 else "", "cover": "", "source": "shazam"}

        def fake_record(*_a, **_k):
            if self.script and self.script[0] == "quiet":
                self.script.pop(0)
                self.clock += 27
                if not self.script:
                    self.eng.stop_event.set()
                return None, [], -90.0, -78.0
            return "missing.wav", [0.1, 0.2], -20.0, -10.0

        self.lookup = mock.Mock(return_value=None)
        self.search = mock.Mock(side_effect=lambda artist, track, *_a, **_k: SEARCH.get(track, {}))
        self.lastfm = mock.Mock(return_value=None)
        self.lb = mock.Mock(return_value=True)
        self.save_fp = mock.Mock(return_value=True)
        for p in (
            mock.patch.object(vinyl_engine.session_log, "write", lambda *_: None),
            mock.patch.object(vg, "connect_discord_rpc", fake_connect),
            mock.patch.object(vg, "record_audio_snippet", fake_record),
            mock.patch.object(vg, "find_release_for_tracklist", self.lookup),
            mock.patch.object(vg, "search_track_releases", self.search),
            mock.patch.object(vg, "fetch_release_tracks", lambda rid, _h: MIX_TRACKLISTS[rid]),
            mock.patch.object(vg, "identify_track", fake_identify),
            mock.patch.object(vg, "match_local_fingerprint", lambda *_a, **_k: None),
            mock.patch.object(vg, "save_local_fingerprint", self.save_fp),
            mock.patch.object(vg, "scrobble_lastfm", self.lastfm),
            mock.patch.object(vg, "submit_listenbrainz", self.lb),
            mock.patch.object(vg, "LASTFM_API_KEY", "k"),
            mock.patch.object(vg, "LASTFM_API_SECRET", "s"),
            mock.patch.object(vg, "LASTFM_SESSION_KEY", "sk"),
            mock.patch.object(vg, "LISTEN_INTERVAL_SEC", 0),
            mock.patch.object(vinyl_engine.Shazam, "__init__", lambda self, *a, **k: None),
            mock.patch.object(vinyl_engine.time, "time", lambda: self.clock),
        ):
            p.start()
            self.addCleanup(p.stop)
        self.inline = self.engine_threads(lambda job: job())  # Side effects run at once, so they can be asserted.

    @staticmethod
    def engine_threads(start):
        """Replace threads in the engine module only: the loop's own thread pool must keep working."""

        class FakeThread:
            def __init__(self, target, args=(), daemon=None):
                self.job = lambda: target(*args)

            def start(self):
                start(self.job)

        return mock.patch.object(vinyl_engine, "threading", mock.Mock(Thread=FakeThread))

    def listen(self, *script):
        import asyncio

        self.script = list(script)
        self.eng.stop_event.clear()
        self.eng.wake_event.clear()
        asyncio.run(self.eng._listen_loop(None))
        self.assertEqual([d["message"] for ev, d in self.events if ev == "log" and "[Error]" in d["message"]], [])

    def approve(self):
        with self.inline:
            return self.eng.scrobble_off_collection(self.eng.off_collection_prompt()["id"])

    def scrobbled(self):
        self.assertEqual([c.args[:2] for c in self.lastfm.call_args_list], [c.args[:2] for c in self.lb.call_args_list])
        return [c.args[1] for c in self.lastfm.call_args_list]

    def last(self, name):
        return [d for ev, d in self.events if ev == name][-1]

    def test_single_misread_leaves_no_trace(self):
        self.listen(X, None, Y, SCHISM, X)
        self.assertIsNone(self.eng.off_collection_prompt())
        self.assertEqual(vg.load_missing_records(), [])
        self.assertEqual(self.scrobbled(), ["Schism"])

    def test_two_hits_ask_and_list_but_do_not_scrobble(self):
        self.listen(X, X, X)
        self.assertEqual(self.scrobbled(), [])
        self.rpc.update.assert_not_called()
        self.save_fp.assert_not_called()
        self.assertEqual([m["artist"] for m in vg.load_missing_records()], ["Slowdive"])
        self.assertEqual(self.last("missing"), {"count": 1})
        self.assertEqual(self.last("off_collection")["prompt"]["track"], "Alison")

    def test_approve_scrobbles_held_at_heard_times_then_stops_asking(self):
        self.listen(X, X, X, X, X, X, X, X, X, X, Y, Y)
        self.assertTrue(self.approve()["ok"])
        self.assertEqual(self.scrobbled(), ["Alison", "Machine Gun"])
        first, second = 1_000_027, 1_000_000 + 27 * 11
        self.assertEqual([c.args[3] for c in self.lastfm.call_args_list], [first, second])
        self.assertEqual([c.kwargs["listened_at"] for c in self.lb.call_args_list], [first, second])
        self.assertEqual(self.last("now")["track"], "Machine Gun")
        self.listen(Y, Z, Z, Z)
        self.assertEqual(self.scrobbled(), ["Alison", "Machine Gun", "40 Days"])
        self.assertIsNone(self.eng.off_collection_prompt())
        self.assertEqual(len(vg.load_missing_records()), 1)  # One entry per record, not per track.
        self.save_fp.assert_not_called()

    def test_approve_while_listening_updates_discord(self):
        with mock.patch.object(self.eng, "is_listening", return_value=True):
            self.listen(X, X, self.approve, None)
        self.assertIn("Slowdive - Alison", self.rpc.update.call_args.kwargs["details"])
        self.assertNotIn("buttons", self.rpc.update.call_args.kwargs)
        self.assertEqual(self.rpc.update.call_args.kwargs["large_text"], "Alison")  # Never empty.

    def test_restart_after_approval_restores_discord_without_a_second_scrobble(self):
        self.listen(X, X)
        self.approve()
        self.rpc.update.reset_mock()
        self.listen(X)
        self.rpc.update.assert_called_once()
        self.assertEqual(self.scrobbled(), ["Alison"])

    def test_late_approval_does_not_take_over_a_collection_record(self):
        self.listen(X, X, SCHISM)
        self.approve()
        self.assertEqual(self.scrobbled(), ["Schism", "Alison"])
        self.assertEqual(self.last("now")["track"], "Schism")
        self.assertEqual(self.eng.session.lock_release_id, 7)

    def test_active_release_needs_three_hits(self):
        self.listen(SCHISM, X, X)
        self.assertIsNone(self.eng.off_collection_prompt())
        self.listen(X)
        self.assertIsNotNone(self.eng.off_collection_prompt())

    def test_ignore_removes_only_the_entry_it_created(self):
        vg.log_missing_record("Lush", "Split", "Desire Lines", log_fn=lambda *_: None)
        self.listen(X, X)
        self.assertTrue(self.eng.ignore_off_collection(self.eng.off_collection_prompt()["id"])["ok"])
        self.assertEqual([m["artist"] for m in vg.load_missing_records()], ["Lush"])
        self.listen(Y, Y, Y)
        self.assertIsNone(self.eng.off_collection_prompt())
        self.assertEqual(self.scrobbled(), [])

    def test_ignore_keeps_an_entry_that_was_already_listed(self):
        vg.log_missing_record("Slowdive", "", "Alison", log_fn=lambda *_: None)
        self.listen(X, X)
        self.eng.ignore_off_collection(self.eng.off_collection_prompt()["id"])
        self.assertEqual(len(vg.load_missing_records()), 1)

    def test_picker_lock_never_asks(self):
        self.eng.lock_release(7)
        self.listen(X, X, X, X)
        self.assertIsNone(self.eng.off_collection_prompt())

    def test_unloaded_collection_never_asks(self):
        self.eng.collection = []
        with mock.patch.object(vg, "DISCOGS_USERNAME", "u"), mock.patch.object(vg, "DISCOGS_TOKEN", "t"):
            self.listen(X, X, X)
        self.assertIsNone(self.eng.off_collection_prompt())

    def test_without_discogs_it_asks_but_lists_nothing(self):
        self.eng.collection = []
        with mock.patch.object(vg, "DISCOGS_USERNAME", ""), mock.patch.object(vg, "DISCOGS_TOKEN", ""):
            self.listen(X, X)
        self.assertIsNotNone(self.eng.off_collection_prompt())
        self.assertEqual(vg.load_missing_records(), [])

    # ---- tracklist of an album that is not in the collection
    def listen_with_lookup(self, *script):
        self.lookup.return_value = STARSPAWN
        with self.inline:
            self.listen(*script)

    def test_tracklist_is_shown_and_followed_after_approval(self):
        self.listen_with_lookup(BLOOD, BLOOD)
        self.approve()
        self.assertEqual(self.last("tracklist")["tracklist"]["sides"], ["CD"])
        now = self.last("now")
        self.assertEqual((now["track_index"], now["side"], now["closest_match"]), (0, "CD", True))
        self.assertEqual(self.last("scrobbled"), {"release_id": 26409224, "track_index": 0})
        self.listen_with_lookup(CHAO, CHAO)
        self.assertEqual(self.last("now")["track_index"], 1)
        self.assertEqual(self.lookup.call_count, 1)  # Same album: looked up once.

    def test_closest_match_is_never_attached_to_scrobbles_or_discord(self):
        self.listen_with_lookup(BLOOD, BLOOD)
        self.approve()
        self.assertIsNone(self.lb.call_args.kwargs["release_id"])
        self.assertNotIn("buttons", self.eng._presence)

    def test_tracklist_shows_before_approval_when_nothing_else_is_playing(self):
        self.listen_with_lookup(BLOOD, BLOOD)
        self.assertEqual(self.last("tracklist")["tracklist"]["release_id"], 26409224)
        self.assertTrue(self.last("unmatched")["waiting"])
        self.eng.ignore_off_collection(self.eng.off_collection_prompt()["id"])
        self.assertIsNone(self.last("tracklist")["tracklist"])

    def test_tracklist_does_not_replace_a_confirmed_record_before_approval(self):
        self.listen_with_lookup(SCHISM, BLOOD, BLOOD, BLOOD)
        self.assertIsNotNone(self.eng.off_collection_prompt())
        self.assertEqual(self.last("tracklist")["tracklist"]["release_id"], 7)
        self.approve()
        self.assertEqual(self.last("tracklist")["tracklist"]["release_id"], 26409224)

    def test_lookup_that_finishes_after_approval_updates_the_page(self):
        jobs = []
        self.lookup.return_value = STARSPAWN
        with self.engine_threads(jobs.append):
            self.listen(BLOOD, BLOOD)
        self.approve()
        self.assertEqual(self.last("tracklist"), {"tracklist": None, "looking": True})
        jobs[0]()
        self.assertEqual(self.last("tracklist")["tracklist"]["release_id"], 26409224)
        self.assertEqual(self.last("now")["track_index"], 0)
        self.assertEqual(self.last("scrobbled")["track_index"], 0)

    def test_clicking_a_track_approves_and_scrobbles_it_once(self):
        self.listen_with_lookup(BLOOD, BLOOD)
        with self.inline:
            self.assertTrue(self.eng.manual_match(1)["ok"])
        self.assertEqual(self.scrobbled(), ["Vitrification of Blood (Pt. 1)", "Chaoplasm"])
        self.listen_with_lookup(CHAO, CHAO)
        self.assertEqual(len(self.scrobbled()), 2)
        self.assertEqual(self.last("now")["track_index"], 1)

    def test_other_artists_on_the_found_tracklist_belong_to_the_same_card(self):
        self.listen_with_lookup(BLOOD, BLOOD)
        self.approve()
        guest = ("Somebody Else", "Chaoplasm", "Other")
        self.listen_with_lookup(guest, guest)
        self.assertIsNone(self.eng.off_collection_prompt())
        self.assertEqual(self.scrobbled()[-1], "Chaoplasm")

    # ---- a mix that is not in the collection
    def mix(self, *script):
        with self.inline:
            self.listen(*script)

    def test_two_artists_on_one_mix_become_one_card(self):
        self.mix(BECKONING, BECKONING, DECEPTION, DECEPTION)
        prompt = self.eng.off_collection_prompt()
        self.assertEqual((prompt["album"], prompt["held"], prompt["more"]), ("A Soldier's Story", 2, 0))
        self.assertEqual([(m["artist"], m["album"]) for m in vg.load_missing_records()], [("Dieselboy", "A Soldier's Story")])
        self.assertEqual(self.last("missing"), {"count": 1})
        self.assertEqual(self.last("tracklist")["tracklist"]["release_id"], 3353)
        self.assertEqual(self.scrobbled(), [])
        self.approve()
        self.assertEqual(self.scrobbled(), ["The Beckoning", "Deception"])
        for call in self.lastfm.call_args_list:
            self.assertEqual((call.args[2], call.kwargs["album_artist"]), ("A Soldier's Story", "Dieselboy"))
        self.assertIsNone(self.lb.call_args.kwargs["release_id"])
        self.assertEqual(self.last("now")["track_index"], 4)

    def test_approving_the_first_track_covers_the_whole_mix(self):
        self.mix(BECKONING, BECKONING)
        self.approve()
        self.mix(DECEPTION, DECEPTION)
        self.assertIsNone(self.eng.off_collection_prompt())
        self.mix(PHOTON, PHOTON)
        self.assertIsNone(self.eng.off_collection_prompt())
        self.assertEqual(self.scrobbled(), ["The Beckoning", "Deception", "Photon (Remix)"])
        self.assertEqual(self.last("now")["track"], "Photon (Remix)")
        self.assertEqual(self.eng._presence["large_text"], "A Soldier's Story")

    def test_ignoring_a_mix_ignores_all_of_it(self):
        self.mix(BECKONING, BECKONING, DECEPTION, DECEPTION)
        self.eng.ignore_off_collection(self.eng.off_collection_prompt()["id"])
        self.assertEqual(vg.load_missing_records(), [])
        self.mix(PHOTON, PHOTON, PHOTON)
        self.assertIsNone(self.eng.off_collection_prompt())
        self.assertEqual(self.scrobbled(), [])

    def test_an_ignored_track_still_helps_to_name_the_mix(self):
        self.mix(BECKONING, BECKONING)
        self.eng.ignore_off_collection(self.eng.off_collection_prompt()["id"])
        self.mix(DECEPTION, DECEPTION)
        prompt = self.eng.off_collection_prompt()
        self.assertEqual((prompt["album"], prompt["held"]), ("A Soldier's Story", 1))
        self.approve()
        self.assertEqual(self.scrobbled(), ["Deception"])  # The ignored track itself stays out.

    def test_a_disc_change_starts_a_new_search(self):
        self.mix(BECKONING, BECKONING, "quiet", "quiet", DECEPTION, DECEPTION)
        self.assertEqual(self.eng.off_collection_prompt()["more"], 1)
        self.search.assert_not_called()

    def test_an_album_with_its_own_tracklist_is_not_pulled_into_a_mix(self):
        self.listen_with_lookup(BLOOD, BLOOD, CHAO, CHAO)
        self.lookup.return_value = None
        self.mix(DECEPTION, DECEPTION)
        self.search.assert_not_called()

    def test_clicking_a_mix_track_uses_its_own_artist(self):
        self.mix(BECKONING, BECKONING, DECEPTION, DECEPTION)
        with self.inline:
            self.eng.manual_match(3)
        self.assertEqual(self.lastfm.call_args.args[:3], ("DJ Friction", "Photon (Remix)", "A Soldier's Story"))

    def test_clicking_a_track_on_an_owned_mix_uses_its_own_artist(self):
        for fmt, artist in (("CD, Compilation, Mixed", "Technical Itch"), ("CD, Album", "Dieselboy")):
            mix = {**OWNED, "id": 3353, "artist": "Dieselboy", "title": "A Soldier's Story", "format_str": fmt,
                   "tracks": MIX_TRACKLISTS[3353]}
            self.eng.collection = [mix]
            with self.inline, mock.patch.object(self.eng, "_scrobble", return_value=True) as scrobble:
                self.assertTrue(self.eng.lock_release(3353, track_index=4)["ok"])
            self.assertEqual(scrobble.call_args.args[:3], (artist, "Deception", "A Soldier's Story"))
            self.assertEqual(scrobble.call_args.args[5], "Dieselboy")  # Album artist.
            self.assertEqual((self.last("now")["artist"], self.last("now")["track_index"]), (artist, 4))

    def test_waiting_track_keeps_logging(self):
        self.listen(X, X, X)
        self.assertIn("Still hearing", [d["message"] for ev, d in self.events if ev == "log"][-1])

    # ---- changing the disc
    def test_long_silence_ends_the_previous_record_and_asks_sooner(self):
        self.listen(SCHISM, "quiet", "quiet", X, X)
        self.assertEqual(self.eng.off_collection_prompt()["track"], "Alison")
        self.rpc.clear.assert_awaited()  # Discord no longer claims the old record.
        self.assertEqual([ev for ev, _ in self.events if ev == "cleared"], ["cleared"])
        self.assertTrue(self.last("unmatched")["waiting"])

    def test_stray_hit_does_not_replace_a_waiting_album(self):
        self.listen(X, X, ("Dmcs", "152Hz"))
        self.assertEqual(self.last("unmatched")["track"], "Alison")

    def test_short_silence_changes_nothing(self):
        self.listen(SCHISM, "quiet", X, X)
        self.assertIsNone(self.eng.off_collection_prompt())

    def test_flipping_a_collection_record_keeps_it(self):
        self.listen(SCHISM, *["quiet"] * 6, SCHISM, X, X)
        self.assertIsNone(self.eng.off_collection_prompt())
        self.assertEqual(self.eng.session.lock_release_id, 7)
        self.assertEqual(self.scrobbled(), ["Schism"])

    def test_approval_survives_flipping_the_record(self):
        self.listen(X, X)
        self.approve()
        self.listen(*["quiet"] * 6, Y, Y)
        self.assertEqual(self.scrobbled(), ["Alison", "Machine Gun"])

    def test_unknown_id_is_an_error(self):
        self.assertFalse(self.eng.scrobble_off_collection(99)["ok"])
        self.assertFalse(self.eng.ignore_off_collection(99)["ok"])

    def test_corrupt_missing_file_is_backed_up(self):
        vg.MISSING_FILE.write_text("{broken", encoding="utf-8")
        self.listen(X, X)
        self.assertEqual(len(vg.load_missing_records()), 1)
        self.assertEqual(vg.MISSING_FILE.with_suffix(".json.bak").read_text(encoding="utf-8"), "{broken")


if __name__ == "__main__":
    unittest.main()
