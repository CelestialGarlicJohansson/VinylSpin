import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ["APPDATA"] = tempfile.mkdtemp(prefix="vinylspin_helpers_test_")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import offline  # noqa: E402,F401 - before vinyl_gui
import engine_helpers as eh  # noqa: E402


class InputGroupingTests(unittest.TestCase):
    # What PortAudio lists on a real PC with four inputs. The last eight are WDM-KS.
    REAL = [
        (0, "MME", "Microsoft Sound Mapper - Input"),
        (1, "MME", "SteelSeries Sonar - Microphone "),
        (2, "MME", "Headset Microphone (Arctis 7 Ch"),
        (3, "MME", "Microphone (RODE NT-USB)"),
        (4, "MME", "Line In (Behringer UCA202) (USB"),
        (20, "DirectSound", "Primary Sound Capture Driver"),
        (21, "DirectSound", "SteelSeries Sonar - Microphone (SteelSeries Sonar Virtual Audio Device)"),
        (22, "DirectSound", "Headset Microphone (Arctis 7 Chat)"),
        (23, "DirectSound", "Microphone (RODE NT-USB)"),
        (24, "DirectSound", "Line In (Behringer UCA202) (USB Audio CODEC )"),
        (54, "WASAPI", "Headset Microphone (Arctis 7 Chat)"),
        (55, "WASAPI", "SteelSeries Sonar - Microphone (SteelSeries Sonar Virtual Audio Device)"),
        (56, "WASAPI", "Microphone (RODE NT-USB)"),
        (57, "WASAPI", "Line In (Behringer UCA202) (USB Audio CODEC )"),
        (59, "WDM-KS", "Microphone (HD Pro Webcam C920)"),
        (63, "WDM-KS", "SteelSeries Sonar - Stream (SteelSeries_Sonar_VAD Stream Wave)"),
        (65, "WDM-KS", "SteelSeries Sonar - Microphone (SteelSeries_Sonar_VAD Chat Capture Wave)"),
        (70, "WDM-KS", "Microphone (Steam Streaming Microphone Wave)"),
        (73, "WDM-KS", "Microphone (RODE NT-USB)"),
        (76, "WDM-KS", "Input (Steam Streaming Speakers Wave)"),
        (79, "WDM-KS", "Microphone (USB Audio CODEC)"),
        (80, "WDM-KS", "Headset Microphone (Arctis 7 Chat)"),
    ]

    @staticmethod
    def rows(*names, systems=("MME", "DirectSound", "WASAPI")):
        """The rows for inputs with these names. An input has the number 100 * sound system + place in the list."""
        every = {
            "MME": ["Sound Mapper"] + [n[:31] for n in names], "DirectSound": ["Primary Driver", *names], "WASAPI": names,
        }
        return eh.group_inputs([(100 * s + i, api, n) for s, api in enumerate(systems) for i, n in enumerate(every[api])])

    def test_one_row_for_each_input(self):
        rows = eh.group_inputs(self.REAL)
        self.assertEqual([(r["label"], r["group"], dict(r["ways"])) for r in rows], [
            ("Headset Microphone (Arctis 7 Chat)", eh.OTHER_INPUTS, {"MME": 2, "DirectSound": 22, "WASAPI": 54}),
            ("SteelSeries Sonar - Microphone", eh.OTHER_INPUTS, {"MME": 1, "DirectSound": 21, "WASAPI": 55}),
            ("Microphone (RODE NT-USB)", eh.OTHER_INPUTS, {"MME": 3, "DirectSound": 23, "WASAPI": 56}),
            ("Line In (Behringer UCA202)", eh.LINE_IN, {"MME": 4, "DirectSound": 24, "WASAPI": 57}),
            ("Windows default input", eh.OTHER_INPUTS, {"MME": 0, "DirectSound": 20}),
        ])
        self.assertEqual([api for api, _ in rows[0]["ways"]], ["MME", "DirectSound", "WASAPI"])  # In this order.

    def test_names_that_mme_cuts_to_the_same_are_not_mixed_up(self):
        a, b = "VoiceMeeter Output (VB-Audio VoiceMeeter VAIO)", "VoiceMeeter Output (VB-Audio VoiceMeeter AUX VAIO)"
        rows = self.rows(a, b)
        self.assertEqual([(r["id"], r["ways"]) for r in rows[:-1]], [
            (a, [("DirectSound", 101), ("WASAPI", 200)]), (b, [("DirectSound", 102), ("WASAPI", 201)]),
        ])
        one = eh.group_inputs([(0, "MME", "Mapper"), (1, "MME", a[:31]), (2, "WASAPI", a), (3, "WASAPI", b)])
        self.assertEqual([r["ways"] for r in one[:-1]], [[("WASAPI", 2)], [("WASAPI", 3)]])  # Which one is MME's?

    def test_inputs_with_the_same_name_are_told_apart(self):
        rows = self.rows("Line (Mixer)", "Mic", "Line (Mixer)")
        self.assertEqual([(r["id"], r["ways"][0]) for r in rows], [
            ("Line (Mixer)", ("MME", 1)), ("Line (Mixer) #2", ("MME", 3)), ("Mic", ("MME", 2)), ("Windows default input", ("MME", 0)),
        ])
        self.assertEqual([len(r["ways"]) for r in rows[:2]], [1, 1])  # Another system may have them the other way round.

    def test_nothing_is_lost_when_a_sound_system_is_missing(self):
        name = "Analogue 1 + 2 (Focusrite USB Audio)"
        for systems in (("MME", "DirectSound"), ("DirectSound", "WASAPI"), ("MME", "WASAPI"), ("WASAPI",), ("DirectSound",)):
            with self.subTest(systems):
                rows = [r for r in self.rows(name, systems=systems) if r["id"] != eh.DEFAULT_INPUT]
                self.assertEqual([(r["id"], [api for api, _ in r["ways"]]) for r in rows], [(name, list(systems))])
        self.assertEqual([r["id"] for r in self.rows(name, systems=("MME",))], [name[:31], eh.DEFAULT_INPUT])

    def test_an_input_only_one_sound_system_knows_is_listed(self):
        rows = eh.group_inputs([(0, "MME", "Mapper"), (1, "MME", "Old Card"), (2, "MME", "Mic (A)"), (3, "WASAPI", "Mic (A)")])
        self.assertEqual([(r["id"], r["ways"]) for r in rows], [
            ("Mic (A)", [("MME", 2), ("WASAPI", 3)]), ("Old Card", [("MME", 1)]), ("Windows default input", [("MME", 0)]),
        ])

    def test_without_a_default_the_first_input_is_not_mistaken_for_it(self):
        rows = eh.group_inputs([(0, "MME", "Mic (A)"), (1, "DirectSound", "Mic (A)"), (2, "WASAPI", "Mic (A)")])
        self.assertEqual([r["id"] for r in rows], ["Mic (A)"])

    def test_a_name_is_short_but_keeps_the_device(self):
        for name, label in {
            "Line In (Behringer UCA202) (USB Audio CODEC )": "Line In (Behringer UCA202)",
            "SteelSeries Sonar - Microphone (SteelSeries Sonar Virtual Audio Device)": "SteelSeries Sonar - Microphone",
            "Analogue 1 + 2 (Focusrite USB Audio)": "Analogue 1 + 2 (Focusrite USB Audio)",
            "Line (1/2) (Audient iD14)": "Line (1/2) (Audient iD14)",
            "Line (Line 6 Helix)": "Line (Line 6 Helix)",
            "Microphone (Realtek(R) Audio)": "Microphone (Realtek(R) Audio)",
            "Mic (Foo (R) Audio)": "Mic (Foo (R) Audio)",
            "Odd ()": "Odd ()",
            "Plain": "Plain",
        }.items():
            with self.subTest(name):
                self.assertEqual(self.rows(name)[0]["label"], label)
                self.assertEqual(eh.missing_input(name)["label"], f"{label} (not connected)")
        both = [r["label"] for r in self.rows("In (Mixer) (Left Box)", "In (Mixer) (Right Box)")[:2]]
        self.assertEqual(both, ["In (Mixer) (Left Box)", "In (Mixer) (Right Box)"])  # Short, they would look the same.

    def test_a_saved_input_that_is_gone_is_not_replaced_by_another(self):
        rows = eh.group_inputs(self.REAL)
        self.assertEqual(eh.find_input(rows, "Microphone (RODE NT-USB)")["ways"][0], ("MME", 3))
        self.assertIsNone(eh.find_input(rows, "Line (Scarlett)"))
        self.assertIsNone(eh.find_input([], "Line (Scarlett)"))

    def test_the_same_input_in_another_usb_port(self):
        old, new, third = (f"Line ({n}USB Audio CODEC )" for n in ("", "3- ", "2- "))
        self.assertEqual(eh.find_input(self.rows("Mic", new), old)["id"], new)
        self.assertEqual(eh.find_input(self.rows("Mic", old), new)["id"], old)
        # Two could be the one: better none than the wrong one.
        self.assertIsNone(eh.find_input(self.rows(third, new), old))

    def test_inputs_of_the_same_device(self):
        renamed = "Line In (Behringer UCA202) (USB Audio CODEC )"
        for other, same in {
            "Microphone (USB Audio CODEC )": True, "Microphone (2- USB Audio CODEC )": True, renamed: True,
            "Microphone (RODE NT-USB)": False, "Line In (Behringer UCA202)": False, "USB Audio CODEC": False,
        }.items():
            with self.subTest(other):
                self.assertEqual(eh.same_device(renamed, other), same)
        self.assertFalse(eh.same_device("Old Card", "Old Card 2"))
        self.assertFalse(eh.same_device("Mic (USB) #2", "Line (USB) #2"))

    def test_until_the_user_chooses(self):
        self.assertEqual(eh.choose_input(eh.group_inputs(self.REAL))["label"], "Line In (Behringer UCA202)")
        self.assertEqual(eh.choose_input(self.rows("Microphone", "Line In (Realtek)"))["id"], "Line In (Realtek)")
        self.assertEqual(eh.choose_input(self.rows("Microphone", "Headset"))["id"], eh.DEFAULT_INPUT)
        self.assertIsNone(eh.choose_input([]))


class TracklistPayloadTests(unittest.TestCase):
    MATCH = {
        "id": 22896725,
        "artist": "Westside Gunn & Conway",
        "title": "Hall & Nash",
        "year": 2021,
        "format_str": "Vinyl, LP",
        "tracks": [
            {"title": "Intro", "position": "A1"},
            {"title": "Lessons", "position": "A2"},
            {"title": "Rain", "position": "B1"},
            {"title": "Outro", "position": "B2"},
        ],
    }

    def test_sides_follow_discogs_positions(self):
        tl = eh.build_tracklist(self.MATCH)
        self.assertEqual(tl["sides"], ["Side A", "Side B"])
        self.assertEqual([t["side"] for t in tl["tracks"]], ["Side A", "Side A", "Side B", "Side B"])
        self.assertEqual([t["i"] for t in tl["tracks"]], [0, 1, 2, 3])
        self.assertEqual(tl["tracks"][2]["pos"], "B1")

    def test_no_tracks_gives_none(self):
        self.assertIsNone(eh.build_tracklist(None))
        self.assertIsNone(eh.build_tracklist({"id": 1, "tracks": []}))

    def test_find_track_index_exact_then_normalized(self):
        tracks = eh.build_tracklist(self.MATCH)["tracks"]
        self.assertEqual(eh.find_track_index(tracks, "Rain"), 2)
        self.assertEqual(eh.find_track_index(tracks, "rain!"), 2)
        self.assertEqual(eh.find_track_index(tracks, "Nope"), -1)
        self.assertEqual(eh.find_track_index(tracks, ""), -1)

    def test_classify_log(self):
        self.assertEqual(eh.classify_log("[Error] boom"), "bad")
        self.assertEqual(eh.classify_log("[Pending] x"), "warn")
        self.assertEqual(eh.classify_log("A - B - Vinyl | LP | In Discogs Collection"), "ok")
        self.assertEqual(eh.classify_log("[Audio] Sampling 12s snippet..."), "info")


class CollectionSearchTests(unittest.TestCase):
    COLLECTION = [
        {
            "id": 1,
            "artist": "Tool",
            "norm_artist": "tool",
            "title": "The Pepsi Challenge Colorado Broadcast 2002 Volume One",
            "norm_title": "the pepsi challenge colorado broadcast 2002 volume one",
            "year": 2024,
            "format_str": "2\u00d7Vinyl, LP, Unofficial Release",
        },
        {
            "id": 2,
            "artist": "Tool",
            "norm_artist": "tool",
            "title": "Lateralus",
            "norm_title": "lateralus",
            "year": 2001,
            "format_str": "Vinyl, LP",
        },
        {
            "id": 3,
            "artist": "Westside Gunn & Conway",
            "norm_artist": "westside gunn conway",
            "title": "Hall & Nash",
            "norm_title": "hall nash",
            "year": 2021,
            "format_str": "Vinyl, LP",
        },
    ]

    def test_matches_artist_and_title_words(self):
        ids = [r["id"] for r in eh.search_collection(self.COLLECTION, "tool pepsi")]
        self.assertEqual(ids, [1])

    def test_every_word_must_match(self):
        self.assertEqual(eh.search_collection(self.COLLECTION, "tool hall"), [])

    def test_matches_whole_words_only(self):
        # "hall" is a substring of "challenge" in the Pepsi title; it must not match that release.
        self.assertEqual([r["id"] for r in eh.search_collection(self.COLLECTION, "hall")], [3])
        self.assertEqual(eh.search_collection(self.COLLECTION, "challeng"), [])

    def test_is_case_and_punctuation_insensitive(self):
        self.assertEqual([r["id"] for r in eh.search_collection(self.COLLECTION, "HALL & NASH")], [3])

    def test_rows_carry_pressing_fields(self):
        row = eh.search_collection(self.COLLECTION, "lateralus")[0]
        self.assertEqual(set(row), {"id", "artist", "title", "year", "format", "label", "catno", "cover"})
        self.assertEqual((row["year"], row["format"]), (2001, "Vinyl, LP"))
        self.assertEqual(row["label"], "")  # Not yet cached; fills in after the next Discogs sync.

    def test_empty_collection_and_blank_query(self):
        self.assertEqual(eh.search_collection([], "tool"), [])
        self.assertEqual(eh.search_collection(self.COLLECTION, "   "), [])
        self.assertEqual(eh.search_collection(self.COLLECTION, None), [])

    def test_limit_is_respected(self):
        self.assertEqual(len(eh.search_collection(self.COLLECTION, "tool", limit=1)), 1)


class RecognizedByTests(unittest.TestCase):
    def test_shazam_is_named(self):
        self.assertEqual(eh.recognized_by_text("shazam"), "Recognized by Shazam")

    def test_learned_fingerprint_is_named(self):
        self.assertEqual(eh.recognized_by_text("local_fp"), "Recognized by learned fingerprint")

    def test_unknown_or_missing_source_falls_back_to_shazam(self):
        self.assertEqual(eh.recognized_by_text(None), "Recognized by Shazam")
        self.assertEqual(eh.recognized_by_text("something_else"), "Recognized by Shazam")


class PendingMessageTests(unittest.TestCase):
    LOCKED = {"id": 900, "artist": "Tool", "title": "The Pepsi Challenge"}
    OTHER = {"id": 100, "artist": "Tool", "title": "Lateralus"}

    def test_matching_locked_release_is_reported_as_matched_not_missing(self):
        msg = eh.pending_message("Tool", "Intro", self.LOCKED, 900)
        self.assertIn("matches your locked release", msg)
        self.assertNotIn("not in your Discogs collection", msg)

    def test_other_release_under_lock_keeps_collection_wording(self):
        msg = eh.pending_message("Tool", "Schism", self.OTHER, 900)
        self.assertIn("not in your Discogs collection", msg)

    def test_no_match_keeps_collection_wording(self):
        self.assertIn("not in your Discogs collection", eh.pending_message("X", "Y", None, None))

    def test_learned_match_without_cache_release_says_so(self):
        msg = eh.pending_message("Tool", "Schism", None, None, "local_fp")
        self.assertIn("learned fingerprint", msg)
        self.assertNotIn("not in your Discogs collection", msg)

    def test_matches_id_as_string_or_int(self):
        self.assertIn("matches your locked release", eh.pending_message("Tool", "Intro", {"id": "900"}, 900))

    def test_no_lock_never_claims_a_locked_match(self):
        self.assertIn("not in your Discogs collection", eh.pending_message("Tool", "Intro", self.LOCKED, None))


class LockedTrackTests(unittest.TestCase):
    """Under a lock, track titles must match exactly (no containment): "Schism" is not "Schism Intro"."""

    TRACKS = [
        {"i": 0, "side": "Side A", "pos": "A1", "title": "Intro"},
        {"i": 1, "side": "Side A", "pos": "A2", "title": "Schism Intro"},
        {"i": 2, "side": "Side A", "pos": "A3", "title": "Schism"},
        {"i": 3, "side": "Side B", "pos": "B1", "title": "Stinkfist"},
    ]

    def test_exact_title_resolves(self):
        self.assertEqual(eh.find_locked_track(self.TRACKS, "Schism"), 2)

    def test_containment_does_not_resolve(self):
        self.assertEqual(eh.find_locked_track(self.TRACKS, "Schism Intro Extended"), -1)
        self.assertEqual(eh.find_locked_track(self.TRACKS, "Stink"), -1)

    def test_normalized_exact_title_resolves(self):
        self.assertEqual(eh.find_locked_track(self.TRACKS, "schism!"), 2)

    def test_blank_or_unknown_is_minus_one(self):
        self.assertEqual(eh.find_locked_track(self.TRACKS, ""), -1)
        self.assertEqual(eh.find_locked_track(self.TRACKS, None), -1)
        self.assertEqual(eh.find_locked_track(self.TRACKS, "Nope"), -1)


if __name__ == "__main__":
    unittest.main()
