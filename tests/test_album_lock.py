import os
import sys
import tempfile
import unittest
from pathlib import Path

# vinyl_gui has import-time side effects (creates %APPDATA%\VinylSpin, copies files), so isolate it first.
os.environ["APPDATA"] = tempfile.mkdtemp(prefix="vinylspin_test_")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import offline  # noqa: E402,F401 - before vinyl_gui
import vinyl_gui as vg  # noqa: E402


def release(rel_id, title, artist, titles, fmt="Vinyl, LP"):
    return {
        "id": rel_id,
        "title": title,
        "artist": artist,
        "norm_title": vg.normalize(title),
        "norm_artist": vg.normalize(artist),
        "format_str": fmt,
        "cover_image": "",
        "tracks": [
            {"title": t, "norm": vg.normalize(t), "position": f"A{i}"} for i, t in enumerate(titles, start=1)
        ],
        "tracks_schema": vg.TRACKS_SCHEMA_VERSION,
    }


HALL_NASH = release(
    22896725, "Hall & Nash", "Westside Gunn & Conway", ["Intro", "Dinner Plate", "Red Tops", "Off White"]
)
OTHER_WG = release(
    111, "Supreme Blientele", "Westside Gunn", ["Intro", "Dinner Plate Remix", "Mr. Hankey", "Wrestlemania"]
)
COLLECTION = [OTHER_WG, HALL_NASH]


class TrackTitleMatchTests(unittest.TestCase):
    def test_equal(self):
        self.assertTrue(vg._track_title_matches("dinner plate", "dinner plate"))

    def test_word_boundary_containment(self):
        self.assertTrue(vg._track_title_matches("dinner plate", "dinner plate remix"))
        self.assertTrue(vg._track_title_matches("dinner plate remix", "dinner plate"))

    def test_raw_substring_is_not_a_match(self):
        self.assertFalse(vg._track_title_matches("intro", "introspection"))
        self.assertFalse(vg._track_title_matches("art", "heart of gold"))

    def test_very_short_titles_only_match_exactly(self):
        self.assertFalse(vg._track_title_matches("it", "it was a good day"))
        self.assertTrue(vg._track_title_matches("it", "it"))

    def test_empty_never_matches(self):
        self.assertFalse(vg._track_title_matches("", "anything"))
        self.assertFalse(vg._track_title_matches("anything", ""))


class LockBiasTests(unittest.TestCase):
    def test_without_preference_collection_order_wins_for_shared_track_title(self):
        m = vg.match_collection("Westside Gunn", "", "Intro", COLLECTION)
        self.assertEqual(m["id"], 111)  # Both releases have an "Intro"; first in the list wins.

    def test_prefer_release_wins_for_shared_track_title(self):
        m = vg.match_collection("Westside Gunn", "", "Intro", COLLECTION, prefer_release_id=22896725)
        self.assertEqual(m["id"], 22896725)
        self.assertEqual(m["matched_track"], "Intro")

    def test_prefer_release_accepts_str_id(self):
        m = vg.match_collection("Westside Gunn", "", "Intro", COLLECTION, prefer_release_id="22896725")
        self.assertEqual(m["id"], 22896725)

    def test_exact_track_in_locked_release_beats_other_album_match(self):
        # Shazam attributes the track to another album, but the locked release owns that exact title.
        m = vg.match_collection(
            "Westside Gunn", "Supreme Blientele", "Red Tops", COLLECTION, prefer_release_id=22896725
        )
        self.assertEqual(m["id"], 22896725)
        self.assertEqual(m["matched_track"], "Red Tops")

    def test_album_match_to_other_release_kept_when_locked_release_lacks_track(self):
        m = vg.match_collection(
            "Westside Gunn", "Supreme Blientele", "Mr Hankey", COLLECTION, prefer_release_id=22896725
        )
        self.assertEqual(m["id"], 111)

    def test_only_exact_title_in_lock_overrides_other_album_match(self):
        m = vg.match_collection(
            "Westside Gunn", "Supreme Blientele", "Dinner Plate", COLLECTION, prefer_release_id=22896725
        )
        self.assertEqual(m["id"], 22896725)  # Exact "Dinner Plate" exists in the lock.
        m = vg.match_collection(
            "Westside Gunn", "Supreme Blientele", "Wrestlemania", COLLECTION, prefer_release_id=22896725
        )
        self.assertEqual(m["id"], 111)  # Not in the lock: the album match stands.

    def test_unknown_preferred_id_is_ignored(self):
        m = vg.match_collection("Westside Gunn", "", "Wrestlemania", COLLECTION, prefer_release_id=999)
        self.assertEqual(m["id"], 111)

    def test_no_artist_match_returns_none_even_with_lock(self):
        self.assertIsNone(
            vg.match_collection("Someone Else", "", "Intro", COLLECTION, prefer_release_id=22896725)
        )

    def test_exact_track_beats_loose_track_within_release(self):
        rel = release(5, "Mixed", "Artist", ["Dinner Plate Remix", "Dinner Plate"])
        m = vg.match_collection("Artist", "", "Dinner Plate", [rel])
        self.assertEqual(m["matched_track"], "Dinner Plate")


class CopiesOwnedTests(unittest.TestCase):
    def test_different_albums_matched_by_track_are_not_copies(self):
        # "Intro" appears on two different albums: that is NOT two copies of one album.
        m = vg.match_collection("Westside Gunn", "", "Intro", COLLECTION)
        self.assertNotIn("copies owned", m["clean_format_str"])

    def test_two_pressings_of_same_album_are_copies(self):
        a = release(1, "Hall & Nash", "Westside Gunn & Conway", ["Intro"])
        b = release(2, "Hall & Nash", "Westside Gunn & Conway", ["Intro"], fmt="Vinyl, LP, Reissue")
        m = vg.match_collection("Westside Gunn", "Hall & Nash", "Intro", [a, b])
        self.assertIn("(2 copies owned)", m["clean_format_str"])

    def test_loose_album_title_lookalikes_are_not_copies(self):
        a = release(1, "Hall & Nash", "Westside Gunn & Conway", ["Intro"])
        b = release(2, "Hall & Nash Deluxe", "Westside Gunn & Conway", ["Intro"])
        m = vg.match_collection("Westside Gunn", "Hall & Nash", "Intro", [a, b])
        self.assertNotIn("copies owned", m["clean_format_str"])

    def test_preferred_pressing_is_chosen_among_copies(self):
        a = release(1, "Hall & Nash", "Westside Gunn & Conway", ["Intro"])
        b = release(2, "Hall & Nash", "Westside Gunn & Conway", ["Intro"])
        m = vg.match_collection("Westside Gunn", "Hall & Nash", "Intro", [a, b], prefer_release_id=2)
        self.assertEqual(m["id"], 2)
        self.assertIn("(2 copies owned)", m["clean_format_str"])


if __name__ == "__main__":
    unittest.main()
