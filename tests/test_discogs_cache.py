import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

# vinyl_gui has import-time side effects (creates %APPDATA%\VinylSpin, copies files), so isolate it first.
_TMP_APPDATA = tempfile.mkdtemp(prefix="vinylspin_test_")
os.environ["APPDATA"] = _TMP_APPDATA
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import offline  # noqa: E402,F401 - before vinyl_gui
import vinyl_gui as vg  # noqa: E402


class FakeResponse:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload or {}

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


HALL_NASH_TRACKLIST = {
    "tracklist": [
        {"position": "A1", "type_": "track", "title": "Intro"},
        {"position": "A2", "type_": "track", "title": "Dinner Plate"},
        {"position": "A3", "type_": "track", "title": "Red Tops"},
        {"position": "A4", "type_": "track", "title": "Off White"},
        {"position": "B1", "type_": "track", "title": "Loganberry"},
        {"position": "B2", "type_": "track", "title": "Pray For Buffalo"},
        {"position": "B3", "type_": "track", "title": "Anybody"},
        {"position": "B4", "type_": "track", "title": "Pat La Fontaine"},
        {"position": "B5", "type_": "track", "title": "Hall + Nash"},
    ]
}


class FetchReleaseTracksTests(unittest.TestCase):
    def _fetch(self, response):
        with mock.patch.object(vg.requests, "get", return_value=response):
            return vg.fetch_release_tracks(1, {})

    def test_positions_are_preserved(self):
        tracks = self._fetch(FakeResponse(200, HALL_NASH_TRACKLIST))
        self.assertEqual([t["position"] for t in tracks], ["A1", "A2", "A3", "A4", "B1", "B2", "B3", "B4", "B5"])
        self.assertEqual(tracks[0]["title"], "Intro")
        self.assertEqual(tracks[0]["norm"], "intro")

    def test_null_position_does_not_drop_release(self):
        payload = {"tracklist": [{"position": None, "type_": "track", "title": "Song"}]}
        tracks = self._fetch(FakeResponse(200, payload))
        self.assertEqual(tracks, [{"title": "Song", "norm": "song", "position": ""}])

    def test_headings_skipped_and_index_parent_skipped(self):
        payload = {
            "tracklist": [
                {"position": "", "type_": "heading", "title": "Disc One"},
                {
                    "position": "A1",
                    "type_": "index",
                    "title": "Suite",
                    "sub_tracks": [
                        {"position": "A1a", "title": "Part One"},
                        {"position": "", "title": "Part Two"},
                    ],
                },
            ]
        }
        tracks = self._fetch(FakeResponse(200, payload))
        self.assertEqual([t["title"] for t in tracks], ["Part One", "Part Two"])
        self.assertEqual([t["position"] for t in tracks], ["A1a", "A1.2"])

    def test_empty_norm_track_is_kept_for_ui(self):
        payload = {"tracklist": [{"position": "A1", "type_": "track", "title": "(Untitled)"}]}
        tracks = self._fetch(FakeResponse(200, payload))
        self.assertEqual(len(tracks), 1)
        self.assertEqual(tracks[0]["norm"], "")
        self.assertEqual(vg._extract_track_entries(tracks, matchable_only=True), [])
        self.assertEqual(len(vg._extract_track_entries(tracks)), 1)

    def test_404_is_empty_list_and_transient_errors_are_none(self):
        self.assertEqual(self._fetch(FakeResponse(404)), [])
        self.assertIsNone(self._fetch(FakeResponse(429)))
        self.assertIsNone(self._fetch(FakeResponse(500)))
        with mock.patch.object(vg.requests, "get", side_effect=OSError("network down")):
            self.assertIsNone(vg.fetch_release_tracks(1, {}))


class SyncSchemaTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = Path(tempfile.mkdtemp(prefix="vinylspin_sync_"))
        self.cache = self.tmpdir / "collection_cache.json"
        patches = [
            mock.patch.object(vg, "CACHE_FILE", self.cache),
            mock.patch.object(vg, "DISCOGS_TOKEN", "tok"),
            mock.patch.object(vg, "DISCOGS_USERNAME", "tester"),
            mock.patch.object(vg.time, "sleep", lambda *_: None),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def _write_cache(self, releases):
        self.cache.write_text(json.dumps(releases), encoding="utf-8")

    def _stale_release(self, rel_id=22896725):
        return {
            "id": rel_id,
            "title": "Hall & Nash",
            "artist": "Westside Gunn, Conway The Machine",
            "norm_title": "hall nash",
            "norm_artist": "westside gunn conway the machine",
            "year": 2022,
            "format_str": "Vinyl, LP, Album",
            "cover_image": "",
            "tracks": [{"title": "Intro", "norm": "intro", "position": ""}],
        }

    def _current_release(self):
        release = self._stale_release()
        release["tracks"] = [{"title": "Intro", "norm": "intro", "position": "A1"}]
        release["tracks_schema"] = vg.TRACKS_SCHEMA_VERSION
        return release

    def _router(self, tracklist_response, collection_ids=(22896725,)):
        calls = {"tracklist": 0, "collection": 0}

        def fake_get(url, **kwargs):
            if "/collection/folders/0/releases" in url:
                calls["collection"] += 1
                releases = [
                    {
                        "basic_information": {
                            "id": rid,
                            "title": "Hall & Nash",
                            "artists": [{"name": "Westside Gunn"}],
                            "formats": [{"name": "Vinyl", "qty": "1", "descriptions": ["LP"]}],
                        }
                    }
                    for rid in collection_ids
                ]
                return FakeResponse(200, {"releases": releases, "pagination": {"pages": 1}})
            calls["tracklist"] += 1
            return tracklist_response

        return fake_get, calls

    def _sync(self, fake_get, force=False):
        with mock.patch.object(vg.requests, "get", side_effect=fake_get):
            return vg.sync_discogs_collection(force=force, log_fn=lambda *_: None)

    def test_stale_cache_is_refetched_without_force_even_when_fresh(self):
        self._write_cache([self._stale_release()])  # mtime is "now" -> previously returned as-is
        fake_get, calls = self._router(FakeResponse(200, HALL_NASH_TRACKLIST))
        result = self._sync(fake_get)

        self.assertEqual(calls["tracklist"], 1)
        self.assertEqual(result[0]["tracks_schema"], vg.TRACKS_SCHEMA_VERSION)
        self.assertEqual(result[0]["tracks"][0]["position"], "A1")
        self.assertEqual(result[0]["tracks"][-1]["position"], "B5")
        self.assertNotIn("_stale_tracks", result[0])
        saved = json.loads(self.cache.read_text(encoding="utf-8"))
        self.assertEqual(saved[0]["tracks_schema"], vg.TRACKS_SCHEMA_VERSION)
        self.assertNotIn("_stale_tracks", saved[0])

    def test_current_cache_is_not_refetched(self):
        self._write_cache([self._current_release()])
        result = self._sync(AssertionError("network must not be used"))
        self.assertEqual(result[0]["tracks"][0]["position"], "A1")

    def test_force_sync_reuses_current_tracklists(self):
        self._write_cache([self._current_release()])
        fake_get, calls = self._router(FakeResponse(500))
        result = self._sync(fake_get, force=True)
        self.assertEqual(calls["collection"], 1)
        self.assertEqual(calls["tracklist"], 0)
        self.assertEqual(result[0]["tracks"][0]["position"], "A1")
        self.assertEqual(result[0]["tracks_schema"], vg.TRACKS_SCHEMA_VERSION)

    def test_failed_refetch_keeps_stale_tracks_unstamped_so_it_retries(self):
        self._write_cache([self._stale_release()])
        fake_get, _ = self._router(FakeResponse(429))
        result = self._sync(fake_get)
        self.assertEqual(result[0]["tracks"][0]["title"], "Intro")
        self.assertNotIn("tracks_schema", result[0])
        saved = json.loads(self.cache.read_text(encoding="utf-8"))
        self.assertNotIn("tracks_schema", saved[0])

    def test_no_token_returns_stale_cache_instead_of_empty(self):
        self._write_cache([self._stale_release()])
        with mock.patch.object(vg, "DISCOGS_TOKEN", ""):
            result = vg.sync_discogs_collection(force=False, log_fn=lambda *_: None)
        self.assertEqual(len(result), 1)


class MatchCollectionTests(unittest.TestCase):
    def _collection(self, tracks):
        return [
            {
                "id": 1,
                "title": "Hall & Nash",
                "artist": "Westside Gunn",
                "norm_title": "hall nash",
                "norm_artist": "westside gunn",
                "format_str": "Vinyl, LP",
                "cover_image": "",
                "tracks": tracks,
                "tracks_schema": vg.TRACKS_SCHEMA_VERSION,
            }
        ]

    def test_empty_norm_track_does_not_match_everything(self):
        coll = self._collection([{"title": "(Untitled)", "norm": "", "position": "A1"}])
        self.assertIsNone(vg.match_collection("Westside Gunn", "", "Some Random Song", coll))

    def test_track_match_returns_original_title(self):
        coll = self._collection([{"title": "Dinner Plate", "norm": "dinner plate", "position": "A2"}])
        match = vg.match_collection("Westside Gunn", "", "Dinner Plate", coll)
        self.assertEqual(match["matched_track"], "Dinner Plate")


class InferSideLabelTests(unittest.TestCase):
    """Tests for _infer_side_label per 00_Project_Context.md and 03_Plan_and_Tasks.md Task 1."""

    def test_1x_lp_stays_at_2_sides(self):
        """Position-less 1×LP -> balanced A/B (2 sides), never 4 sides for a single LP."""
        results = [vg._infer_side_label("", i, 6, format_str="Vinyl, 1× VINYL") for i in range(6)]
        self.assertEqual(results, ["Side A"] * 3 + ["Side B"] * 3)

    def test_2x_lp_distributes_across_4_sides(self):
        """Test 2×LP -> A-D (4 sides)."""
        # Explicit side letters use their own label, blank positions balance across sides
        results = [vg._infer_side_label("", i, 8, format_str="Vinyl, 2× VINYL") for i in range(8)]
        self.assertEqual(results, ["Side A"] * 2 + ["Side B"] * 2 + ["Side C"] * 2 + ["Side D"] * 2)

    def test_position_less_with_9_tracks(self):
        """Test position-less 9-track 1×LP -> fill first side then second."""
        results = [vg._infer_side_label("", i, 9, format_str="Vinyl, LP") for i in range(9)]
        # 9 tracks across 2 sides: fill Side A completely (4-5), then Side B gets remainder
        # With base=4 per side, first 4 rounds go to A/B alternating, remainder fills A
        self.assertEqual(results, ["Side A"] * 5 + ["Side B"] * 4)

    def test_fill_first_behavior(self):
        """Test that fill-first works: all tracks on Side A before Side B."""
        # 6 tracks, default 2 sides -> 3 per side
        results = [vg._infer_side_label("", i, 6, "") for i in range(6)]
        self.assertEqual(results, ["Side A"] * 3 + ["Side B"] * 3)

    def test_fill_first_uneven_split(self):
        """Test uneven split when tracks don't divide evenly."""
        # 7 tracks on 2 sides -> side A gets 4, side B gets 3
        results = [vg._infer_side_label("", i, 7, "") for i in range(7)]
        self.assertEqual(results, ["Side A"] * 4 + ["Side B"] * 3)

    def test_fill_first_10_tracks(self):
        """10 position-less tracks with no format info are 1 disc -> 2 sides (never 4+)."""
        results = [vg._infer_side_label("", i, 10, "") for i in range(10)]
        self.assertEqual(results, ["Side A"] * 5 + ["Side B"] * 5)

    def test_multi_letter_sides(self):
        """Test AA1 -> Side AA."""
        self.assertEqual(vg._infer_side_label("AA1", 0, 4), "Side AA")
        self.assertEqual(vg._infer_side_label("AAA1", 0, 6), "Side AAA")

    def test_disc_positions(self):
        """Test CD/DISC positions are parsed before side letters."""
        self.assertEqual(vg._infer_side_label("CD1", 0, 20, ""), "Disc 1")
        self.assertEqual(vg._infer_side_label("DISC 2", 5, 20, ""), "Disc 2")

    def test_blank_position_inherits_fallback(self):
        """Test blank position uses balanced fallback with 2 sides."""
        results = [vg._infer_side_label("", i, 8, "") for i in range(8)]
        self.assertEqual(results, ["Side A"] * 4 + ["Side B"] * 4)

    def test_digits_only_position_fallback(self):
        """Test digits-only position (e.g., '1') uses balanced fallback."""
        results = [vg._infer_side_label("1", i, 6, "") for i in range(6)]
        self.assertEqual(results, ["Side A"] * 3 + ["Side B"] * 3)

    def test_simple_position_without_format(self):
        """Test simple position like 'A' parses correctly."""
        # 'A' should match the side letter pattern
        self.assertEqual(vg._infer_side_label("A", 0, 5), "Side A")
        self.assertEqual(vg._infer_side_label("B", 1, 5), "Side B")

    def test_position_variants_map_to_side_a(self):
        for pos in ("A1", "A", "a1", " A2 ", "A1a", "A1.1", "A1-1"):
            with self.subTest(pos=pos):
                self.assertEqual(vg._infer_side_label(pos, 0, 10), "Side A")

    def test_cd_disc_checked_before_side_regex(self):
        self.assertEqual(vg._infer_side_label("CD1-1", 0, 20), "Disc 1")
        self.assertEqual(vg._infer_side_label("CD2-3", 0, 20), "Disc 2")
        self.assertEqual(vg._infer_side_label("DISC2", 0, 20), "Disc 2")

    def test_explicit_position_ignores_previous_side(self):
        self.assertEqual(vg._infer_side_label("B1", 4, 9, previous_side="Side A"), "Side B")

    def test_blank_and_digits_inherit_previous_side(self):
        self.assertEqual(vg._infer_side_label("", 3, 9, previous_side="Side B"), "Side B")
        self.assertEqual(vg._infer_side_label("3", 3, 9, previous_side="Side C"), "Side C")

    def test_hall_and_nash_positions_give_a4_b5(self):
        positions = ["A1", "A2", "A3", "A4", "B1", "B2", "B3", "B4", "B5"]
        results = [vg._infer_side_label(p, i, 9, "Vinyl, LP, Album") for i, p in enumerate(positions)]
        self.assertEqual(results, ["Side A"] * 4 + ["Side B"] * 5)

    def test_2x_lp_explicit_sides_a_to_d(self):
        positions = ["A1", "A2", "B1", "B2", "C1", "C2", "D1", "D2"]
        results = [vg._infer_side_label(p, i, 8, "2×Vinyl, LP, Album, Reissue") for i, p in enumerate(positions)]
        self.assertEqual(results, ["Side A"] * 2 + ["Side B"] * 2 + ["Side C"] * 2 + ["Side D"] * 2)

    def test_2x_lp_fallback_handles_cache_format_without_space(self):
        results = [vg._infer_side_label("", i, 8, "2×Vinyl, LP, Album, Reissue") for i in range(8)]
        self.assertEqual(results, ["Side A"] * 2 + ["Side B"] * 2 + ["Side C"] * 2 + ["Side D"] * 2)

    def test_fallback_never_exceeds_two_sides_for_single_lp(self):
        for total in (1, 2, 9, 12, 20):
            with self.subTest(total=total):
                labels = {vg._infer_side_label("", i, total, "Vinyl, LP, Album") for i in range(total)}
                self.assertLessEqual(len(labels), 2)

    def test_fallback_with_zero_total_tracks_does_not_crash(self):
        self.assertEqual(vg._infer_side_label("", 0, 0, ""), "Side A")


if __name__ == "__main__":
    unittest.main()
