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
        (2, "[2] Line In (Behringer UCA202) (MME, 2ch)"),
        (1, "[1] Microphone Array (Realtek) (MME, 2ch)"),
        (4, "[4] USB Audio CODEC (MME, 2ch)"),
    ]

    def test_groups_line_in_and_microphone(self):
        by_id = {r["id"]: r["group"] for r in eh.group_inputs(self.DEVICES)}
        self.assertEqual(by_id["2"], "Line-In")
        self.assertEqual(by_id["1"], "Microphone")

    def test_saved_device_wins_when_present(self):
        self.assertEqual(eh.choose_input(eh.group_inputs(self.DEVICES), "1"), "1")

    def test_missing_saved_device_falls_back_to_uca202(self):
        rows = eh.group_inputs(self.DEVICES)
        self.assertEqual(eh.choose_input(rows, "99"), "2")
        self.assertEqual(eh.choose_input(rows, ""), "2")

    def test_no_devices(self):
        self.assertEqual(eh.choose_input([], "3"), "")

    def test_without_uca202_prefers_first_line_in(self):
        rows = eh.group_inputs([(1, "[1] Microphone (MME)"), (5, "[5] Line In (Realtek)")])
        self.assertEqual(eh.choose_input(rows, ""), "5")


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


if __name__ == "__main__":
    unittest.main()
