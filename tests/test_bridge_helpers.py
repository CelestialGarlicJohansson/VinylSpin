import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ["APPDATA"] = tempfile.mkdtemp(prefix="vinylspin_helpers_test_")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import engine_helpers as eh  # noqa: E402


class InputGroupingTests(unittest.TestCase):
    DEVICES = [
        (2, "[2] Line In (Behringer UCA202) (MME, 2ch)", "MME: Line In (Behringer UCA202)"),
        (1, "[1] Microphone Array (Realtek) (MME, 2ch)", "MME: Microphone Array (Realtek)"),
        (4, "[4] USB Audio CODEC (MME, 2ch)", "MME: USB Audio CODEC"),
    ]

    @staticmethod
    def rows(*names):
        return eh.group_inputs([(i, f"[{i}] {name}", name) for i, name in enumerate(names)])

    def found(self, saved, *names):
        row = eh.find_input(self.rows(*names), saved)
        return row and row["index"]

    def test_groups_line_in_and_microphone(self):
        by_number = {r["index"]: r["group"] for r in eh.group_inputs(self.DEVICES)}
        self.assertEqual(by_number, {2: "Line-In", 1: "Microphone", 4: "Line-In"})

    def test_a_saved_input_is_found_by_name(self):
        rows = eh.group_inputs(self.DEVICES)
        self.assertEqual(eh.find_input(rows, "MME: Microphone Array (Realtek)")["index"], 1)

    def test_a_saved_input_that_is_gone_is_not_replaced_by_another(self):
        self.assertIsNone(eh.find_input(eh.group_inputs(self.DEVICES), "MME: Line (Scarlett)"))
        self.assertIsNone(eh.find_input([], "MME: Line (Scarlett)"))

    def test_inputs_with_the_same_name_are_told_apart(self):
        ids = [r["id"] for r in self.rows("MME: Line (Mixer)", "MME: Line (Mixer)", "MME: Mic", "MME: Line (Mixer)")]
        self.assertEqual(ids, ["MME: Line (Mixer)", "MME: Line (Mixer) #2", "MME: Mic", "MME: Line (Mixer) #3"])

    def test_the_same_input_in_another_usb_port(self):
        old, new = "Windows WASAPI: Line (USB Audio CODEC )", "Windows WASAPI: Line (3- USB Audio CODEC )"
        self.assertEqual(self.found(old, "Windows WASAPI: Mic", new), 1)
        self.assertEqual(self.found(new, "Windows WASAPI: Mic", old), 1)
        self.assertIsNone(self.found(old, "MME: Line (3- USB Audio CODEC )"))
        # MME cuts names to 31 characters, so with the number in it the end is gone.
        full, cut = "MME: Microphone (USB Audio CODEC )", "MME: Microphone (2- USB Audio CODEC"
        self.assertEqual(self.found(full, "MME: Microphone (USB Webcam)", cut), 1)
        self.assertEqual(self.found(cut, "MME: Microphone (USB Webcam)", full), 1)
        # Two could be the one: better none than the wrong one.
        self.assertIsNone(self.found(old, "Windows WASAPI: Line (2- USB Audio CODEC )", new))

    def test_until_the_user_chooses_the_uca202_is_used(self):
        self.assertEqual(eh.choose_input(eh.group_inputs(self.DEVICES))["index"], 2)

    def test_no_devices(self):
        self.assertIsNone(eh.choose_input([]))

    def test_without_uca202_prefers_first_line_in(self):
        self.assertEqual(eh.choose_input(self.rows("MME: Microphone", "MME: Line In (Realtek)"))["index"], 1)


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
