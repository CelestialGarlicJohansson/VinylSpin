import os
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

_TMP = tempfile.mkdtemp(prefix="vinylspin_sessionlog_test_")
os.environ["APPDATA"] = _TMP
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import session_log  # noqa: E402


class SessionLogTests(unittest.TestCase):
    def setUp(self):
        session_log.reset_for_tests()

    def tearDown(self):
        session_log.reset_for_tests()

    def test_filename_is_timestamped(self):
        self.assertEqual(session_log.session_filename(datetime(2026, 12, 19, 13, 44, 1)), "session-20261219-134401.txt")

    def test_line_format_keeps_timestamp_and_message(self):
        self.assertEqual(session_log.format_line("13:44:01", "[Gate] lock=off"), "13:44:01 [Gate] lock=off")

    def test_writes_utf8_lines_to_one_file_per_run(self):
        session_log.write("13:44:01", "A \u2022 B \u2014 C")
        session_log.write("13:44:02", "second")
        path = session_log.current_path()
        self.assertEqual(path.parent, Path(_TMP) / "VinylSpin" / "logs")
        text = path.read_text(encoding="utf-8")
        self.assertEqual(text.splitlines(), ["13:44:01 A \u2022 B \u2014 C", "13:44:02 second"])

    def test_same_path_is_reused_within_a_run(self):
        self.assertEqual(session_log.current_path(), session_log.current_path())

    def test_write_never_raises_when_the_folder_is_unwritable(self):
        with mock.patch.object(session_log, "logs_dir", side_effect=OSError("denied")):
            session_log.write("13:44:01", "still fine")  # Must not raise.


if __name__ == "__main__":
    unittest.main()
