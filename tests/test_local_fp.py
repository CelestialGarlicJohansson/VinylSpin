import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

# vinyl_gui has import-time side effects (creates %APPDATA%\VinylSpin, copies files), so isolate it first.
_TMP_APPDATA = tempfile.mkdtemp(prefix="vinylspin_fp_test_")
os.environ["APPDATA"] = _TMP_APPDATA
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import offline  # noqa: E402,F401 - before vinyl_gui
import numpy as np  # noqa: E402

import vinyl_gui as vg  # noqa: E402

DIM = 24
TILT = np.linspace(1.0, -1.0, DIM)  # Shared spectral tilt: dominates every raw vector.


def make_vec(seed: int, noise: float = 0.0, noise_seed: int = 0) -> list[float]:
    """A tilt-dominated unit vector with a per-track component (like real fingerprints)."""
    rng = np.random.default_rng(seed)
    base = TILT * 5.0 + rng.normal(size=DIM)
    if noise:
        base = base + np.random.default_rng(1000 + noise_seed).normal(size=DIM) * noise
    base = base / np.linalg.norm(base)
    return [round(float(x), 6) for x in base]


def entry(seed: int, artist: str = None, track: str = None, **extra) -> dict:
    artist = artist or f"Artist{seed}"
    track = track or f"Track{seed}"
    item = {
        "key": vg.make_track_key(artist, track),
        "artist": artist,
        "track": track,
        "album": f"Album{seed}",
        "cover": "",
        "vector": make_vec(seed),
    }
    item.update(extra)
    return item


class FpTestBase(unittest.TestCase):
    def setUp(self):
        self.path = Path(_TMP_APPDATA) / "fp_case.json"
        if self.path.exists():
            self.path.unlink()
        self._orig = vg.LOCAL_FINGERPRINTS_FILE
        vg.LOCAL_FINGERPRINTS_FILE = self.path

    def tearDown(self):
        vg.LOCAL_FINGERPRINTS_FILE = self._orig
        for p in (self.path, self.path.with_suffix(".json.tmp")):
            if p.exists():
                p.unlink()

    def read(self) -> list[dict]:
        return json.loads(self.path.read_text(encoding="utf-8"))

    def save(self, vec, artist="A", track="T", **kw):
        kw.setdefault("confirmed", True)
        return vg.save_local_fingerprint(vec, artist, track, "Alb", "", log_fn=lambda m: None, **kw)


class SaveTests(FpTestBase):
    def test_unconfirmed_is_not_saved(self):
        self.assertFalse(self.save(make_vec(1), confirmed=False))
        self.assertFalse(self.path.exists())

    def test_default_is_not_confirmed(self):
        self.assertFalse(vg.save_local_fingerprint(make_vec(1), "A", "T", log_fn=lambda m: None))
        self.assertFalse(self.path.exists())

    def test_local_fp_source_is_never_saved(self):
        self.assertFalse(self.save(make_vec(1), source="local_fp"))
        self.assertFalse(self.path.exists())

    def test_empty_inputs_not_saved(self):
        self.assertFalse(self.save([], artist="A", track="T"))
        self.assertFalse(self.save(make_vec(1), artist="", track="T"))
        self.assertFalse(self.save(make_vec(1), artist="A", track=""))
        self.assertFalse(self.save([0.0] * DIM))

    def test_first_save_has_provenance(self):
        self.assertTrue(self.save(make_vec(1), source="shazam", release_id=42))
        (e,) = self.read()
        self.assertEqual(e["key"], vg.make_track_key("A", "T"))
        self.assertTrue(e["confirmed"])
        self.assertEqual(e["source"], "shazam")
        self.assertEqual(e["release_id"], 42)
        self.assertEqual(e["hits"], 1)
        self.assertTrue(e["created_at"])
        self.assertTrue(e["updated_at"])

    def test_upsert_by_key_keeps_one_entry(self):
        for i in range(4):
            self.assertTrue(self.save(make_vec(1, noise=0.1, noise_seed=i)))
        entries = self.read()
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["hits"], 4)

    def test_upsert_preserves_created_at_and_source(self):
        self.save(make_vec(1), source="manual", release_id=7)
        first = self.read()[0]
        self.save(make_vec(1, noise=0.1, noise_seed=1), source="shazam", release_id=None)
        second = self.read()[0]
        self.assertEqual(second["created_at"], first["created_at"])
        self.assertEqual(second["source"], "manual")
        self.assertEqual(second["release_id"], 7)

    def test_upserted_vector_is_unit_length(self):
        self.save(make_vec(1))
        self.save(make_vec(1, noise=0.2, noise_seed=2))
        v = np.asarray(self.read()[0]["vector"])
        self.assertAlmostEqual(float(np.linalg.norm(v)), 1.0, places=4)

    def test_different_keys_stay_separate(self):
        self.save(make_vec(1), track="One")
        self.save(make_vec(2), track="Two")
        self.assertEqual(len(self.read()), 2)

    def test_legacy_duplicates_are_merged_on_next_save(self):
        key = vg.make_track_key("A", "T")
        legacy = [
            {"key": key, "artist": "A", "track": "T", "album": "Old", "cover": "c",
             "vector": make_vec(1), "updated_at": "2026-01-01T00:00:00+00:00"},
            {"key": key, "artist": "A", "track": "T", "album": "Old", "cover": "c",
             "vector": make_vec(1, 0.1, 1), "updated_at": "2026-02-01T00:00:00+00:00"},
            {"key": "other", "artist": "B", "track": "X", "vector": make_vec(2)},
        ]
        self.path.write_text(json.dumps(legacy), encoding="utf-8")
        self.save(make_vec(1, 0.1, 2))
        entries = self.read()
        self.assertEqual(len(entries), 2)
        merged = [e for e in entries if e["key"] == key][0]
        self.assertEqual(merged["hits"], 3)
        self.assertEqual(merged["created_at"], "2026-01-01T00:00:00+00:00")
        self.assertEqual(merged["album"], "Alb")  # the newly supplied album wins
        self.assertEqual(merged["cover"], "c")  # cover kept from legacy

    def test_cap_evicts_oldest(self):
        original = vg.MAX_LOCAL_FINGERPRINTS
        vg.MAX_LOCAL_FINGERPRINTS = 3
        try:
            for i in range(5):
                self.save(make_vec(i), track=f"T{i}")
        finally:
            vg.MAX_LOCAL_FINGERPRINTS = original
        tracks = [e["track"] for e in self.read()]
        self.assertEqual(tracks, ["T2", "T3", "T4"])

    def test_corrupt_file_is_replaced_not_crashing(self):
        self.path.write_text("{not json", encoding="utf-8")
        self.assertTrue(self.save(make_vec(1)))
        self.assertEqual(len(self.read()), 1)


class RankTests(unittest.TestCase):
    def library(self, n=8):
        return [entry(i) for i in range(1, n + 1)]

    def test_exact_repeat_matches_correct_track(self):
        lib = self.library()
        best, score, second = vg.rank_local_fingerprint(make_vec(3, noise=0.05, noise_seed=1), lib)
        self.assertIsNotNone(best)
        self.assertEqual(best["track"], "Track3")
        self.assertGreater(score - second, vg.LOCAL_FP_MARGIN)

    def test_unrelated_sound_does_not_match(self):
        best, _, _ = vg.rank_local_fingerprint(make_vec(999), self.library())
        self.assertIsNone(best)

    def test_raw_tilt_alone_does_not_match(self):
        tilt = (TILT / np.linalg.norm(TILT)).tolist()
        best, _, _ = vg.rank_local_fingerprint(tilt, self.library())
        self.assertIsNone(best)

    def test_too_few_distinct_keys_never_matches(self):
        lib = self.library(vg.LOCAL_FP_MIN_KEYS - 1)
        best, _, _ = vg.rank_local_fingerprint(lib[0]["vector"], lib)
        self.assertIsNone(best)

    def test_margin_rejects_near_duplicate_keys(self):
        lib = self.library()
        twin = dict(lib[2])
        twin["key"] = "twin|track"
        twin["track"] = "Twin"
        twin["vector"] = make_vec(3, noise=0.01, noise_seed=9)
        best, _, _ = vg.rank_local_fingerprint(lib[2]["vector"], lib + [twin])
        self.assertIsNone(best)

    def test_duplicate_entries_for_one_key_do_not_trip_margin(self):
        lib = self.library()
        lib.append(entry(3, vector=make_vec(3, noise=0.02, noise_seed=4)))
        best, _, _ = vg.rank_local_fingerprint(make_vec(3, noise=0.03, noise_seed=5), lib)
        self.assertIsNotNone(best)
        self.assertEqual(best["track"], "Track3")

    def test_unconfirmed_entries_are_ignored(self):
        lib = self.library()
        lib[2]["confirmed"] = False
        best, _, _ = vg.rank_local_fingerprint(make_vec(3), lib)
        self.assertIsNone(best)

    def test_legacy_entries_without_provenance_are_used(self):
        lib = self.library()
        self.assertNotIn("confirmed", lib[0])
        best, _, _ = vg.rank_local_fingerprint(make_vec(1, 0.03, 1), lib)
        self.assertIsNotNone(best)

    def test_bad_entries_are_skipped(self):
        lib = self.library() + [
            {"key": "bad1", "vector": "nope"},
            {"key": "bad2", "vector": [1.0, 2.0]},
            {"key": "bad3", "vector": [0.0] * DIM},
            {"key": "bad4", "vector": None},
            "not a dict",
        ]
        best, _, _ = vg.rank_local_fingerprint(make_vec(2, 0.03, 1), lib)
        self.assertEqual(best["track"], "Track2")

    def test_empty_or_bad_query(self):
        lib = self.library()
        for q in ([], [0.0] * DIM, None, [1.0, 2.0]):
            best, _, _ = vg.rank_local_fingerprint(q, lib)
            self.assertIsNone(best)


class MatchFileTests(FpTestBase):
    def test_match_returns_local_fp_candidate_with_provenance(self):
        lib = [entry(i, release_id=100 + i, confirmed=True) for i in range(1, 8)]
        self.path.write_text(json.dumps(lib), encoding="utf-8")
        result = vg.match_local_fingerprint(make_vec(4, 0.03, 1), log_fn=lambda m: None)
        self.assertEqual(result["source"], "local_fp")
        self.assertEqual(result["title"], "Track4")
        self.assertEqual(result["release_id"], 104)

    def test_match_missing_or_corrupt_file(self):
        self.assertIsNone(vg.match_local_fingerprint(make_vec(1), log_fn=lambda m: None))
        self.path.write_text("garbage", encoding="utf-8")
        self.assertIsNone(vg.match_local_fingerprint(make_vec(1), log_fn=lambda m: None))
        self.path.write_text("{}", encoding="utf-8")
        self.assertIsNone(vg.match_local_fingerprint(make_vec(1), log_fn=lambda m: None))

    def test_local_fp_result_is_never_discogs_confirmed(self):
        from vinyl_session import is_discogs_confirmed

        lib = [entry(i) for i in range(1, 8)]
        self.path.write_text(json.dumps(lib), encoding="utf-8")
        result = vg.match_local_fingerprint(make_vec(4, 0.03, 1), log_fn=lambda m: None)
        self.assertFalse(is_discogs_confirmed({"matched_track": "Track4"}, result["source"]))

    def test_save_then_match_roundtrip(self):
        for i in range(1, 8):
            self.save(make_vec(i), artist=f"Artist{i}", track=f"Track{i}")
        result = vg.match_local_fingerprint(make_vec(5, 0.03, 1), log_fn=lambda m: None)
        self.assertEqual(result["title"], "Track5")


class ManualFingerprintAgeTests(unittest.TestCase):
    def test_default_limit_is_20_seconds(self):
        self.assertEqual(vg.MANUAL_FP_MAX_AGE_SEC, 20.0)

    def test_fresh_fingerprint_is_used(self):
        self.assertEqual(vg.fresh_manual_fingerprint([0.1, 0.2], 1000.0, 1015.0), [0.1, 0.2])

    def test_boundary_is_inclusive(self):
        self.assertEqual(vg.fresh_manual_fingerprint([0.1], 1000.0, 1020.0), [0.1])

    def test_stale_fingerprint_is_dropped(self):
        self.assertEqual(vg.fresh_manual_fingerprint([0.1], 1000.0, 1020.5), [])
        self.assertEqual(vg.fresh_manual_fingerprint([0.1], 1000.0, 1089.0), [])

    def test_never_captured_or_empty(self):
        self.assertEqual(vg.fresh_manual_fingerprint([0.1], 0.0, 5.0), [])
        self.assertEqual(vg.fresh_manual_fingerprint([], 1000.0, 1001.0), [])

    def test_returns_a_copy(self):
        original = [0.1, 0.2]
        out = vg.fresh_manual_fingerprint(original, 1000.0, 1001.0)
        out.append(9.9)
        self.assertEqual(original, [0.1, 0.2])


if __name__ == "__main__":
    unittest.main()
