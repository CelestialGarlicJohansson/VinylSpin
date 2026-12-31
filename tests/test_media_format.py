import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ["APPDATA"] = tempfile.mkdtemp(prefix="vinylspin_media_test_")
os.environ.pop("MEDIA_FORMAT", None)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import offline  # noqa: E402,F401 - before vinyl_gui
import engine_helpers as eh  # noqa: E402
import media_format as mf  # noqa: E402
import vinyl_engine  # noqa: E402
import vinyl_gui as vg  # noqa: E402


def release(rid, artist, title, fmt, tracks):
    return {
        "id": rid, "artist": artist, "title": title, "norm_artist": vg.normalize(artist), "norm_title": vg.normalize(title),
        "year": 2003, "format_str": fmt, "cover_image": "",
        "tracks": [{"title": t, "position": p} for p, t in tracks],
    }


# Real releases from the author's collection, vinyl first so collection order alone would pick it.
AKUMA_LP = release(26778038, "Boris", "Akuma No Uta", "Vinyl, LP, Album, Reissue, Repress, Stereo",
                   [("A1", "Introduction"), ("A2", "Ibitsu"), ("B1", "Naki Kyoku")])
AKUMA_CD = release(8986817, "Boris", "Akuma No Uta", "CD, Album",
                   [("1", "Introduction"), ("2", "Ibitsu"), ("3", "Naki Kyoku")])
LATERALUS = release(3, "Tool", "Lateralus", "2\u00d7Vinyl, LP", [("A1", "Schism"), ("B1", "Parabola")])


class FormatStringTests(unittest.TestCase):
    def test_release_media(self):
        cases = {
            "CD, Album": {"cd"},
            "2\u00d7CD, Album": {"cd"},
            "CDr, EP": {"cd"},
            "Cassette, Album, Limited Edition": {"cassette"},
            "2\u00d7Vinyl, LP \u2022 Box Set, Album": {"vinyl"},
            "Vinyl, LP, Album \u2022 CD, Album \u2022 All Media": {"vinyl", "cd"},
            "CD, Album \u2022 DVD, DVD-Video": {"cd"},
            "Box Set": set(),
            "": set(),
        }
        for text, want in cases.items():
            with self.subTest(text=text):
                self.assertEqual(mf.release_media(text), want)

    def test_unknown_or_blank_setting_is_vinyl(self):
        for value in (None, "", "8-track"):
            self.assertEqual(mf.clean_key(value), "vinyl")
        self.assertEqual(mf.clean_key(" CD "), "cd")

    def test_format_for_a_hand_picked_release(self):
        self.assertEqual(mf.for_release("CD, Album", "vinyl"), "cd")
        self.assertEqual(mf.for_release("Vinyl, LP \u2022 CD", "cd"), "cd")
        self.assertEqual(mf.for_release("DVD", "cassette"), "cassette")  # Unknown: keep the picker.


class DiscLabelTests(unittest.TestCase):
    """Position styles found in a real collection."""

    def sides(self, fmt, *positions):
        match = release(1, "A", "B", fmt, [(p, f"T{i}") for i, p in enumerate(positions)])
        return [t["side"] for t in eh.build_tracklist(match)["tracks"]]

    def test_single_cd_has_no_sides(self):
        self.assertEqual(self.sides("CD, Album", "1", "2", "3", "4"), ["CD"] * 4)
        self.assertEqual(self.sides("CD, EP, Enhanced", "1", "2", "Video"), ["CD"] * 3)
        self.assertEqual(self.sides("CD, EP", "5", "6a", "6b"), ["CD"] * 3)

    def test_multi_disc_sets(self):
        self.assertEqual(self.sides("2\u00d7CD, Album", "1-1", "1-2", "2-1"), ["Disc 1", "Disc 1", "Disc 2"])
        self.assertEqual(self.sides("CD, Mixed \u2022 CD", "1-01", "2-01", "Video"), ["Disc 1", "Disc 2", "Disc 2"])
        self.assertEqual(self.sides("2\u00d7CD", "1.1", "2.1"), ["Disc 1", "Disc 2"])

    def test_dotted_position_on_one_cd_is_a_sub_track(self):
        self.assertEqual(self.sides("CD, Album", "1", "2.1", "2.2"), ["CD"] * 3)

    def test_cd_plus_dvd(self):
        fmt = "CD, Album \u2022 DVD, DVD-Video"
        self.assertEqual(self.sides(fmt, "CD-1", "CD-13", "DVD-1"), ["CD", "CD", "DVD"])
        self.assertEqual(self.sides(fmt, "CD-I", "CD-IV", "DVD-I"), ["CD", "CD", "DVD"])
        self.assertEqual(self.sides(fmt, "CD1-1", "CD1-2", "DVD-1"), ["Disc 1", "Disc 1", "DVD"])

    def test_cassettes_and_vinyl_keep_sides(self):
        self.assertEqual(self.sides("Cassette, Album", "A1", "B1"), ["Side A", "Side B"])
        self.assertEqual(self.sides("2\u00d7Cassette", "1", "2", "3", "4"), ["Side A", "Side B", "Side C", "Side D"])
        self.assertEqual(self.sides("Vinyl, LP", "1", "2"), ["Side A", "Side B"])
        self.assertEqual(self.sides("Vinyl, LP \u2022 CD", "A1", "B1", "CD1"), ["Side A", "Side B", "Disc 1"])


class MatchingTests(unittest.TestCase):
    def match(self, fmt, prefer=None):
        return vg.match_collection("Boris", "Akuma No Uta", "Ibitsu", [AKUMA_LP, AKUMA_CD], prefer, fmt)["id"]

    def test_picked_format_wins(self):
        self.assertEqual(self.match("cd"), 8986817)
        self.assertEqual(self.match("vinyl"), 26778038)

    def test_format_not_owned_still_matches(self):
        self.assertEqual(self.match("cassette"), 26778038)

    def test_locked_release_beats_format(self):
        self.assertEqual(self.match("cd", prefer=26778038), 26778038)


MIX = {
    **release(297538, "Dieselboy", "The Dungeonmaster's Guide", "CD, Compilation, Mixed \u2022 CD, Compilation", []),
    "tracks": [{"title": "Intro", "position": "1-01"}, {"title": "The Beckoning", "position": "1-02", "artist": "Konflict"},
               {"title": "Deception", "position": "1-03", "artist": "Technical Itch"}],
}


class CompilationTests(unittest.TestCase):
    def match(self, artist, track, collection, prefer=None):
        return vg.match_collection(artist, "Some Single", track, collection, prefer)

    def test_mix_matches_by_track_artist(self):
        m = self.match("Konflict", "The Beckoning", [AKUMA_LP, MIX])
        self.assertEqual((m["id"], m["matched_track"]), (297538, "The Beckoning"))

    def test_title_alone_is_not_enough(self):
        self.assertIsNone(self.match("Someone", "Deception", [MIX]))
        self.assertIsNone(self.match("Konflict", "Deception", [MIX]))

    def test_the_artists_own_album_wins_unless_the_mix_is_playing(self):
        own = release(5, "Technical Itch", "Diagnostics", "CD, Album", [("1", "Deception")])
        self.assertEqual(self.match("Technical Itch", "Deception", [MIX, own])["id"], 5)
        self.assertEqual(self.match("Technical Itch", "Deception", [MIX, own], prefer=297538)["id"], 297538)

    def test_short_artist_name_matches_an_exact_title_only(self):
        mix = {**release(5, "Dieselboy", "Guide", "CD, Compilation", []), "tracks": [
            {"title": "The Hand (Dungeonmaster's Exclusive)", "position": "1-06", "artist": "Technical Itch"}]}
        def match(artist, track):
            return vg.match_collection(artist, "", track, [mix]) is not None
        self.assertTrue(match("Tech Itch", "The Hand (Dungeonmaster's Exclusive)"))
        self.assertFalse(match("Tech Itch", "The Hand Of Doom"))
        self.assertFalse(match("Tech House", "The Hand"))
        self.assertFalse(match("Te Itch", "The Hand"))

    def test_only_compilations_are_refetched_for_track_artists(self):
        done = {"tracks_schema": vg.TRACKS_SCHEMA_VERSION, "tracks": []}
        self.assertTrue(vg._has_current_tracks({**done, "format_str": "CD, Album"}))
        self.assertFalse(vg._has_current_tracks({**done, "format_str": "CD, Compilation"}))
        self.assertTrue(vg._has_current_tracks({**done, "format_str": "CD, Compilation", "track_artists": True}))

    def test_an_lp_is_not_a_second_copy_of_the_cd(self):
        m = vg.match_collection("Boris", "Akuma No Uta", "Ibitsu", [AKUMA_LP, AKUMA_CD], None, "cd")
        self.assertNotIn("copies owned", m["clean_format_str"])


class TracklistLookupTests(unittest.TestCase):
    def find(self, results, tracks, album="Starspawn (Deluxe Edition)"):
        def get(url, **kw):
            resp = mock.Mock(status_code=200)
            if url == vg.DISCOGS_SEARCH_URL:
                self.searches.append(kw["params"])
                resp.json.return_value = {"results": results}
            else:
                self.fetched.append(url)
                resp.json.return_value = {"tracklist": [{"title": t, "position": str(i)} for i, t in enumerate(tracks, 1)]}
            return resp

        self.searches, self.fetched = [], []
        with mock.patch.object(vg.requests, "get", get), mock.patch.object(vg, "DISCOGS_TOKEN", "t"):
            return vg.find_release_for_tracklist("Blood Incantation", album, "Vitrification of Blood (Pt. 1)", "cd", lambda *_: None)

    ROW = {"id": 1, "title": "Blood Incantation - Starspawn", "year": "2018", "formats": [{"name": "CD", "qty": "1", "descriptions": ["Album"]}]}

    def test_finds_the_album_in_the_picked_format(self):
        found = self.find([self.ROW], ["Vitrification Of Blood (Part 1)", "Chaoplasm"])
        self.assertEqual((found["title"], found["format_str"], found["off_collection"]), ("Starspawn", "CD, Album", True))
        self.assertEqual((self.searches[0]["release_title"], self.searches[0]["format"]), ("Starspawn", "CD"))

    def test_a_release_without_the_heard_track_is_rejected_with_few_requests(self):
        rows = [{**self.ROW, "id": i} for i in range(1, 11)]
        self.assertIsNone(self.find(rows, ["Something Else"]))
        self.assertEqual(len(self.fetched), vg.TRACKLIST_LOOKUP_MAX_RELEASES)

    def test_no_token_or_album_makes_no_request(self):
        self.assertIsNone(self.find([self.ROW], [], album=""))
        self.assertEqual(self.searches, [])


class EngineTests(unittest.TestCase):
    def setUp(self):
        vg.RECENT_SCROBBLES_FILE.unlink(missing_ok=True)
        self.rpc = mock.AsyncMock()
        self.events: list[tuple[str, dict]] = []
        self.eng = vinyl_engine.VinylEngine(lambda ev, data: self.events.append((ev, data)))
        self.eng.inputs = mock.MagicMock(**{"interrupted.return_value": False, "changed.return_value": False})
        self.eng.collection = [dict(AKUMA_LP), dict(AKUMA_CD), dict(LATERALUS)]

        async def fake_connect(*_a, **_k):
            return self.rpc

        async def fake_identify(*_a, **_k):
            item = self.script.pop(0)
            if not self.script:
                self.eng.stop_event.set()
            if callable(item):
                item()
                return None
            return {"artist": item[0], "title": item[1], "album": item[2], "cover": "", "source": "shazam"}

        self.lb = mock.Mock(return_value=True)
        for p in (
            mock.patch.object(vg, "MEDIA_FORMAT", "vinyl"),
            mock.patch.dict(os.environ),
            mock.patch.object(vinyl_engine.session_log, "write", lambda *_: None),
            mock.patch.object(vg, "connect_discord_rpc", fake_connect),
            mock.patch.object(vg, "record_audio_snippet", lambda *_a, **_k: ("missing.wav", [], -20.0, -10.0)),
            mock.patch.object(vg, "identify_track", fake_identify),
            mock.patch.object(vg, "submit_listenbrainz", self.lb),
            mock.patch.object(vg, "LASTFM_API_KEY", ""),
            mock.patch.object(vg, "LISTEN_INTERVAL_SEC", 0),
            mock.patch.object(vinyl_engine.Shazam, "__init__", lambda self, *a, **k: None),
        ):
            p.start()
            self.addCleanup(p.stop)

    def listen(self, *script):
        import asyncio

        self.script = list(script)
        self.eng.stop_event.clear()
        self.eng.wake_event.clear()
        asyncio.run(self.eng._listen_loop())
        self.assertEqual([d["message"] for ev, d in self.events if ev == "log" and "[Error]" in d["message"]], [])

    def last(self, name):
        return [d for ev, d in self.events if ev == name][-1]

    IBITSU = ("Boris", "Ibitsu", "Akuma No Uta")
    SCHISM = ("Tool", "Schism", "Lateralus")

    def test_cd_copy_is_scrobbled_and_shown_as_cd(self):
        self.eng.set_medium("cd")
        self.listen(self.IBITSU)
        self.assertEqual(self.lb.call_args.kwargs["release_id"], 8986817)
        shown = self.rpc.update.call_args.kwargs
        self.assertEqual(shown["details"], "Boris - Ibitsu - CD")
        self.assertIn("8986817", shown["buttons"][0]["url"])
        self.assertEqual(self.last("now")["side"], "CD")

    def test_vinyl_only_album_on_cd_sends_no_release_ids(self):
        self.eng.set_medium("cd")
        self.listen(self.SCHISM)
        self.assertIsNone(self.lb.call_args.kwargs["release_id"])
        self.assertEqual(self.lb.call_args.kwargs["album_artist"], "Tool")
        shown = self.rpc.update.call_args.kwargs
        self.assertEqual((shown["details"], shown["state"]), ("Tool - Schism - CD", "CD"))
        self.assertNotIn("buttons", shown)
        self.assertIn("your Discogs copy: 2\u00d7Vinyl", self.last("now")["format"])

    def test_changing_format_mid_track_relabels_and_switches_copy_without_scrobbling(self):
        self.listen(self.IBITSU, lambda: self.eng.set_medium("cd"), self.IBITSU, self.IBITSU)
        self.assertEqual(self.lb.call_count, 1)
        first, last = self.rpc.update.call_args_list[0].kwargs, self.rpc.update.call_args.kwargs
        self.assertEqual(first["details"], "Boris - Ibitsu - Vinyl")
        self.assertEqual(last["details"], "Boris - Ibitsu - CD")
        self.assertEqual(last["start"], first["start"])
        self.assertEqual(self.last("now")["release_id"], 8986817)
        self.assertEqual(self.eng.session.lock_release_id, 8986817)

    def test_switching_copy_drops_the_clicked_row(self):
        self.eng.collection[1] = release(8986817, "Boris", "Akuma No Uta", "CD, Album", [("1", "Ibitsu"), ("2", "Introduction")])
        self.eng._set_tracklist(self.eng.collection[0])
        with mock.patch.object(vinyl_engine.threading, "Thread"):
            self.eng.manual_match(1)  # Ibitsu, row 1 on the LP.
        self.eng.set_medium("cd")
        self.assertEqual((self.last("now")["track_index"], self.last("now")["side"]), (0, "CD"))

    def test_format_change_while_stopped_does_not_touch_discord(self):
        self.listen(self.IBITSU)
        self.eng.set_medium("cd")
        self.assertEqual(self.eng._rpc_queue, [])
        self.assertEqual(self.eng._presence["details"], "Boris - Ibitsu - CD")

    def test_locking_to_a_cd_switches_the_picker(self):
        self.eng.lock_release(8986817)
        self.assertEqual(vg.MEDIA_FORMAT, "cd")
        self.assertEqual(self.last("medium"), {"medium": "cd"})
        self.assertEqual(self.eng._rpc_queue[-1]["details"], "Boris - Akuma No Uta - CD")

    def test_picker_lock_survives_a_format_change(self):
        self.eng.lock_release(26778038)
        self.eng.set_medium("cd")
        self.assertEqual(self.eng.session.lock_release_id, 26778038)
        self.assertEqual(self.eng._rpc_queue[-1]["details"], "Boris - Akuma No Uta - CD")

    def test_choice_is_saved_and_reloaded(self):
        self.eng.set_medium("cassette")
        self.assertIn("MEDIA_FORMAT='cassette'", vg.ENV_PATH.read_text(encoding="utf-8"))
        vg.MEDIA_FORMAT = "vinyl"
        vg.reload_config()
        self.assertEqual(vg.MEDIA_FORMAT, "cassette")

    def test_unknown_format_is_rejected(self):
        self.assertFalse(self.eng.set_medium("8-track")["ok"])
        self.assertEqual(vg.MEDIA_FORMAT, "vinyl")


if __name__ == "__main__":
    unittest.main()
