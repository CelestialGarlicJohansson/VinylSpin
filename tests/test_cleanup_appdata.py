import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import cleanup_appdata as cl  # noqa: E402


def fp(key, artist, track, album="Alb", vector=None, **extra):
    item = {
        "key": key,
        "artist": artist,
        "track": track,
        "album": album,
        "cover": "",
        "vector": vector if vector is not None else [1.0, 0.0, 0.0],
        "updated_at": "2026-12-14T00:00:00+00:00",
    }
    item.update(extra)
    return item


CACHE = [
    {"norm_title": "a pale white dot", "norm_artist": "periphery", "title": "A Pale White Dot", "artist": "Periphery"},
    {"norm_title": "hall nash", "norm_artist": "westside gunn conway", "title": "Hall & Nash", "artist": "Westside Gunn"},
]


class NormalizeAndPurgeTests(unittest.TestCase):
    def test_normalize_matches_app_rules(self):
        self.assertEqual(cl.normalize("Project Baby Pop (feat. X)"), "project baby pop")
        self.assertEqual(cl.normalize("  Tribal  Gaze!! "), "tribal gaze")

    def test_is_purged_by_artist_and_by_key_fallback(self):
        self.assertTrue(cl.is_purged({"artist": "Project Baby Pop", "key": "x"}))
        self.assertTrue(cl.is_purged({"key": "project baby pop::nwo"}))
        self.assertFalse(cl.is_purged({"artist": "Periphery", "key": "periphery::blackwall"}))


class InDiscogsTests(unittest.TestCase):
    def test_matches_same_album_and_artist(self):
        self.assertTrue(cl.in_discogs({"album": "A Pale White Dot", "artist": "Periphery & Will Ramos"}, CACHE))

    def test_different_album_is_not_matched(self):
        self.assertFalse(cl.in_discogs({"album": "Other Record", "artist": "Periphery"}, CACHE))

    def test_missing_album_or_artist_is_not_matched(self):
        self.assertFalse(cl.in_discogs({"album": "", "artist": "Periphery"}, CACHE))
        self.assertFalse(cl.in_discogs({"album": "A Pale White Dot", "artist": ""}, CACHE))

    def test_collab_credit_with_shared_artist_word_matches(self):
        self.assertTrue(cl.in_discogs({"album": "Hall & Nash", "artist": "K Sluggah & Westside Gunn"}, CACHE))

    def test_bad_release_rows_are_ignored(self):
        self.assertFalse(cl.in_discogs({"album": "A Pale White Dot", "artist": "Periphery"}, ["junk", None]))


class DedupeTests(unittest.TestCase):
    def test_one_entry_per_key_with_summed_hits_and_earliest_created(self):
        a = fp("k::t", "K", "T", vector=[1.0, 0.0], hits=2, created_at="2026-01-02", updated_at="2026-01-05")
        b = fp("k::t", "K", "T", vector=[0.0, 1.0], hits=1, created_at="2026-01-01", updated_at="2026-01-03")
        out, report = cl.dedupe_fingerprints([a, b])
        self.assertEqual(len(out), 1)
        self.assertEqual(report, [("k::t", 2)])
        self.assertEqual(out[0]["hits"], 3)
        self.assertEqual(out[0]["created_at"], "2026-01-01")
        self.assertEqual(out[0]["updated_at"], "2026-01-05")

    def test_merged_vector_is_hit_weighted_and_unit_length(self):
        a = fp("k::t", "K", "T", vector=[1.0, 0.0], hits=3)
        b = fp("k::t", "K", "T", vector=[0.0, 1.0], hits=1)
        (merged,), _ = cl.dedupe_fingerprints([a, b])
        self.assertAlmostEqual(merged["vector"][0], 3 / (10 ** 0.5), places=5)
        self.assertAlmostEqual(merged["vector"][1], 1 / (10 ** 0.5), places=5)
        self.assertAlmostEqual(sum(x * x for x in merged["vector"]), 1.0, places=5)

    def test_single_entries_pass_through_untouched(self):
        a = fp("k::t", "K", "T")
        out, report = cl.dedupe_fingerprints([a])
        self.assertEqual(out, [a])
        self.assertEqual(report, [])

    def test_missing_album_is_filled_from_another_copy(self):
        a = fp("k::t", "K", "T", album="")
        b = fp("k::t", "K", "T", album="Real Album")
        (merged,), _ = cl.dedupe_fingerprints([a, b])
        self.assertEqual(merged["album"], "Real Album")

    def test_entry_without_key_gets_one_from_artist_and_track(self):
        a = {"artist": "Foo Bar", "track": "Baz", "vector": [1.0]}
        out, _ = cl.dedupe_fingerprints([a])
        self.assertEqual(out[0]["artist"], "Foo Bar")

class PlanFingerprintsTests(unittest.TestCase):
    def test_removes_baby_pop_dedupes_and_lists_unmatched(self):
        entries = [
            fp("periphery::a pale white dot track", "Periphery", "Track", album="A Pale White Dot"),
            fp("periphery::blackwall", "Periphery", "Blackwall", album="Unknown LP"),
            fp("periphery::blackwall", "Periphery", "Blackwall", album="Unknown LP"),
            fp("project baby pop::nwo", "Project Baby Pop", "nwo", album="Not For Kids"),
            "junk",
        ]
        plan = cl.plan_fingerprints(entries, CACHE)
        self.assertEqual([e["key"] for e in plan["purged"]], ["project baby pop::nwo"])
        self.assertEqual(plan["invalid_count"], 1)
        self.assertEqual(plan["merged"], [("periphery::blackwall", 2)])
        keys = [e["key"] for e in plan["new_entries"]]
        self.assertNotIn("project baby pop::nwo", keys)
        self.assertEqual(keys.count("periphery::blackwall"), 1)
        self.assertTrue(plan["changed"])
        # Unmatched entries are reported but still kept.
        unmatched_keys = [e["key"] for e in plan["unmatched"]]
        self.assertIn("periphery::blackwall", unmatched_keys)
        self.assertIn("periphery::a pale white dot track", keys)
        self.assertNotIn("periphery::a pale white dot track", unmatched_keys)

    def test_clean_input_is_not_changed(self):
        plan = cl.plan_fingerprints([fp("periphery::x", "Periphery", "X")], CACHE)
        self.assertFalse(plan["changed"])


class PlanMissingTests(unittest.TestCase):
    def test_removes_only_baby_pop(self):
        entries = [
            {"key": "boris merzbow::feedbacker", "artist": "Boris & Merzbow"},
            {"key": "project baby pop::not for kids", "artist": "Project Baby Pop"},
        ]
        plan = cl.plan_missing(entries)
        self.assertEqual(len(plan["purged"]), 1)
        self.assertEqual([e["artist"] for e in plan["new_entries"]], ["Boris & Merzbow"])
        self.assertTrue(plan["changed"])

    def test_no_baby_pop_means_no_change(self):
        self.assertFalse(cl.plan_missing([{"key": "x::y", "artist": "X"}])["changed"])

class RunTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="vinylspin_cleanup_test_")
        self.dir = Path(self._tmp.name)
        self.fp_path = self.dir / cl.FINGERPRINTS_FILE
        self.missing_path = self.dir / cl.MISSING_FILE
        self.cache_path = self.dir / cl.CACHE_FILE
        self.fp_path.write_text(
            json.dumps(
                [
                    fp("project baby pop::nwo", "Project Baby Pop", "nwo"),
                    fp("periphery::blackwall", "Periphery", "Blackwall"),
                    fp("periphery::blackwall", "Periphery", "Blackwall"),
                ]
            ),
            encoding="utf-8",
        )
        self.missing_path.write_text(
            json.dumps(
                [
                    {"key": "boris merzbow::feedbacker", "artist": "Boris & Merzbow"},
                    {"key": "project baby pop::not for kids", "artist": "Project Baby Pop"},
                ]
            ),
            encoding="utf-8",
        )
        self.cache_path.write_text(json.dumps(CACHE), encoding="utf-8")

    def tearDown(self):
        self._tmp.cleanup()

    def _run(self, apply: bool, running: bool = False) -> int:
        with mock.patch.object(cl, "app_running", return_value=running):
            return cl.run(self.dir, apply=apply)

    def test_dry_run_writes_nothing_and_makes_no_backup(self):
        before_fp = self.fp_path.read_text(encoding="utf-8")
        before_missing = self.missing_path.read_text(encoding="utf-8")
        self.assertEqual(self._run(apply=False), 0)
        self.assertEqual(self.fp_path.read_text(encoding="utf-8"), before_fp)
        self.assertEqual(self.missing_path.read_text(encoding="utf-8"), before_missing)
        self.assertFalse((self.dir / cl.BACKUP_DIRNAME).exists())

    def test_apply_backs_up_then_writes_cleaned_files(self):
        original_fp = self.fp_path.read_text(encoding="utf-8")
        self.assertEqual(self._run(apply=True), 0)

        backups = list((self.dir / cl.BACKUP_DIRNAME).glob("cleanup-*"))
        self.assertEqual(len(backups), 1)
        self.assertEqual((backups[0] / cl.FINGERPRINTS_FILE).read_text(encoding="utf-8"), original_fp)
        self.assertTrue((backups[0] / cl.MISSING_FILE).exists())

        fps = json.loads(self.fp_path.read_text(encoding="utf-8"))
        self.assertEqual([e["key"] for e in fps], ["periphery::blackwall"])
        self.assertEqual(fps[0]["hits"], 2)
        missing = json.loads(self.missing_path.read_text(encoding="utf-8"))
        self.assertEqual([e["artist"] for e in missing], ["Boris & Merzbow"])
        self.assertFalse(self.fp_path.with_suffix(".json.tmp").exists())

    def test_apply_refused_while_app_running(self):
        before = self.fp_path.read_text(encoding="utf-8")
        self.assertEqual(self._run(apply=True, running=True), 2)
        self.assertEqual(self.fp_path.read_text(encoding="utf-8"), before)
        self.assertFalse((self.dir / cl.BACKUP_DIRNAME).exists())

    def test_dry_run_allowed_while_app_running(self):
        self.assertEqual(self._run(apply=False, running=True), 0)

    def test_corrupt_json_aborts_without_writing(self):
        self.fp_path.write_text("{not json", encoding="utf-8")
        before = self.missing_path.read_text(encoding="utf-8")
        self.assertEqual(self._run(apply=True), 1)
        self.assertEqual(self.missing_path.read_text(encoding="utf-8"), before)
        self.assertFalse((self.dir / cl.BACKUP_DIRNAME).exists())

    def test_wrong_top_level_type_aborts(self):
        self.fp_path.write_text(json.dumps({"not": "a list"}), encoding="utf-8")
        self.assertEqual(self._run(apply=True), 1)

    def test_missing_data_dir_returns_error(self):
        with mock.patch.object(cl, "app_running", return_value=False):
            self.assertEqual(cl.run(self.dir / "does_not_exist", apply=False), 1)

    def test_nothing_to_change_makes_no_backup(self):
        self.fp_path.write_text(json.dumps([fp("periphery::x", "Periphery", "X")]), encoding="utf-8")
        self.missing_path.write_text(json.dumps([{"key": "x::y", "artist": "X"}]), encoding="utf-8")
        self.assertEqual(self._run(apply=True), 0)
        self.assertFalse((self.dir / cl.BACKUP_DIRNAME).exists())


class MainTests(unittest.TestCase):
    def test_default_is_dry_run(self):
        with mock.patch.object(cl, "run", return_value=0) as run_mock:
            cl.main([])
        self.assertFalse(run_mock.call_args.kwargs["apply"])

    def test_apply_flag_and_data_dir_are_passed_through(self):
        with mock.patch.object(cl, "run", return_value=0) as run_mock:
            cl.main(["--apply", "--data-dir", "C:\\tmp\\x"])
        self.assertTrue(run_mock.call_args.kwargs["apply"])
        self.assertEqual(run_mock.call_args.args[0], Path("C:\\tmp\\x"))

    def test_default_data_dir_is_appdata_vinylspin(self):
        with mock.patch.dict(os.environ, {"APPDATA": "C:\\Roaming"}), mock.patch.object(
            cl, "run", return_value=0
        ) as run_mock:
            cl.main([])
        self.assertEqual(run_mock.call_args.args[0], Path("C:\\Roaming") / "VinylSpin")


if __name__ == "__main__":
    unittest.main()
