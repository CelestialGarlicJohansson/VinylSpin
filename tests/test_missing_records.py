import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ["APPDATA"] = tempfile.mkdtemp(prefix="vinylspin_test_")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import offline  # noqa: E402,F401 - before vinyl_gui
import vinyl_gui as vg


def entry(key, artist, album, track="Track"):
    return {
        "key": key,
        "artist": artist,
        "album": album,
        "detected_track": track,
        "first_spun": "2026-12-17T00:00:00+00:00",
    }


class RemoveMissingRecordsTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="vinylspin_missing_")
        self._orig_file = vg.MISSING_FILE
        vg.MISSING_FILE = Path(self._tmp.name) / "missing_from_discogs.json"

    def tearDown(self):
        vg.MISSING_FILE = self._orig_file
        self._tmp.cleanup()

    def _write(self, items):
        vg.MISSING_FILE.write_text(json.dumps(items), encoding="utf-8")

    def _read(self):
        return json.loads(vg.MISSING_FILE.read_text(encoding="utf-8"))

    def test_removes_only_the_selected_keys_and_keeps_order(self):
        self._write([entry("a::x", "A", "X"), entry("b::y", "B", "Y"), entry("c::z", "C", "Z")])
        removed = vg.remove_missing_records({"b::y"})
        self.assertEqual(removed, 1)
        self.assertEqual([e["key"] for e in self._read()], ["a::x", "c::z"])

    def test_removes_multiple_keys_in_one_call(self):
        self._write([entry("a::x", "A", "X"), entry("b::y", "B", "Y"), entry("c::z", "C", "Z")])
        self.assertEqual(vg.remove_missing_records({"a::x", "c::z"}), 2)
        self.assertEqual([e["key"] for e in self._read()], ["b::y"])

    def test_empty_or_unknown_keys_change_nothing(self):
        self._write([entry("a::x", "A", "X")])
        original = self._read()
        self.assertEqual(vg.remove_missing_records(set()), 0)
        self.assertEqual(vg.remove_missing_records({"nope::nope"}), 0)
        self.assertEqual(self._read(), original)

    def test_entries_without_key_are_never_removed(self):
        keyless = {"artist": "Ghost", "album": "No Key"}
        self._write([keyless, entry("a::x", "A", "X")])
        self.assertEqual(vg.remove_missing_records({"a::x"}), 1)
        self.assertEqual(self._read(), [keyless])

    def test_removing_when_file_missing_returns_zero_without_writing(self):
        self.assertEqual(vg.remove_missing_records({"a::x"}), 0)
        self.assertFalse(vg.MISSING_FILE.exists())

    def test_corrupt_file_reads_as_empty_and_is_not_overwritten(self):
        vg.MISSING_FILE.write_text("{not json", encoding="utf-8")
        self.assertEqual(vg.load_missing_records(), [])
        self.assertEqual(vg.remove_missing_records({"a::x"}), 0)
        self.assertEqual(vg.MISSING_FILE.read_text(encoding="utf-8"), "{not json")

    def test_no_temp_file_left_behind_after_save(self):
        self._write([entry("a::x", "A", "X"), entry("b::y", "B", "Y")])
        vg.remove_missing_records({"a::x"})
        self.assertFalse(vg.MISSING_FILE.with_suffix(".json.tmp").exists())


if __name__ == "__main__":
    unittest.main()
