import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_TMP = tempfile.mkdtemp(prefix="vinylspin_api_test_")
os.environ["APPDATA"] = _TMP
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import offline  # noqa: E402,F401 - before vinyl_gui
import vinyl_api  # noqa: E402
import vinyl_gui as vg  # noqa: E402


class FakeEngine:
    """Stands in for VinylEngine so the api is tested without audio, threads, or network."""

    def __init__(self, emit):
        self.emit_cb = emit
        self.status = "idle"
        self.files = mock.Mock(**{"state.return_value": None})
        self.tracklist = None
        self.collection = []
        self.logs: list[str] = []

    def log(self, msg):
        self.logs.append(msg)

    def list_inputs(self, rescan=False):
        return {"items": [{"id": "2", "label": "[2] Line In (Behringer UCA202)", "group": "Line-In"}], "selected": "2"}

    def services(self):
        return {"lastfm": {"on": False, "text": "Last.fm: Off"}}

    def publish_services(self):
        pass

    def log_config_status(self):
        pass

    def startup(self):
        pass

    def get_level(self):
        return {"db": -25.0, "signal": "active"}

    def shutdown(self):
        pass

    def search_collection(self, query):
        return []

    def lock_release(self, release_id, track_index=None):
        return {"ok": True}

    def forget_album(self, release_id):
        return {"ok": True}

    def prints_info(self):
        return {"folder": "C:\\prints", "default_folder": "C:\\prints", "picked": False, "available": True}

    def set_prints_folder(self, folder):
        self.prints_folder = folder
        return {"ok": True} if folder != "bad" else {"ok": False, "error": "no such folder"}

    def unlock(self):
        return {"ok": True}

    def locked_release(self):
        return None

    def follow_state(self):
        return {"state": "off"}

    def off_collection_prompt(self):
        return None

    def preview_release(self, release_id):
        return None


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.api = vinyl_api.VinylApi(engine_factory=FakeEngine)

    def test_public_surface_has_no_engine_or_window(self):
        public = [n for n in dir(self.api) if not n.startswith("_")]
        for leaked in ("engine", "window", "lock"):
            self.assertNotIn(leaked, public)
        for expected in ("ready", "get_state", "start_listening", "sample_now", "get_level", "save_settings"):
            self.assertIn(expected, public)

    def test_url_allow_list(self):
        self.assertTrue(vinyl_api.is_allowed_url("https://www.discogs.com/release/1"))
        self.assertTrue(vinyl_api.is_allowed_url("https://buymeacoffee.com/CelestialGarlic"))
        self.assertFalse(vinyl_api.is_allowed_url("http://www.discogs.com/release/1"))
        self.assertFalse(vinyl_api.is_allowed_url("https://evil.example.com/"))
        self.assertFalse(vinyl_api.is_allowed_url("file:///C:/Windows/system32"))
        self.assertFalse(vinyl_api.is_allowed_url("javascript:alert(1)"))
        self.assertFalse(self.api.open_url("https://evil.example.com/")["ok"])

    def test_dropped_files_are_opened_and_a_problem_is_logged(self):
        files, log = self.api._engine.files, mock.Mock()
        self.api._engine.log = log
        files.open.return_value = {"ok": True}
        self.api._on_drop({"dataTransfer": {"files": [{"name": "x"}, {"pywebviewFullPath": "C:\\Music\\a.flac"}]}})
        files.open.assert_called_once_with(["C:\\Music\\a.flac"])
        log.assert_not_called()
        files.open.return_value = {"ok": False, "error": "There is no music in there."}
        self.api._on_drop({"dataTransfer": {"files": [{"pywebviewFullPath": "C:\\a.txt"}]}})
        log.assert_called_once_with("[!] There is no music in there.")
        self.api._on_drop({"dataTransfer": None})  # A piece of text was dropped.
        self.assertEqual(files.open.call_count, 2)

    def test_open_music_folder(self):
        files = self.api._engine.files
        self.api._window = mock.Mock()
        choose = self.api._window.create_file_dialog
        with mock.patch.dict(sys.modules, {"webview": mock.Mock()}), mock.patch.object(vinyl_api, "set_key") as set_key, \
                mock.patch.dict(os.environ, {"MUSIC_FOLDER": ""}):
            choose.return_value = None  # Cancelled.
            self.assertEqual(self.api.open_music_folder(), {"ok": True, "opened": False})
            choose.return_value = ("C:\\Music\\Ulver",)
            files.open.return_value = {"ok": False, "error": "no"}
            self.assertEqual(self.api.open_music_folder(), {"ok": False, "error": "no", "opened": False})
            set_key.assert_not_called()
            files.open.return_value = {"ok": True}
            self.assertEqual(self.api.open_music_folder(), {"ok": True, "opened": True})
            self.assertEqual(set_key.call_args.args[1:], ("MUSIC_FOLDER", "C:/Music"))
            choose.side_effect = OSError("gone")
            self.assertFalse(self.api.open_music_folder()["ok"])

    def test_the_volume_is_kept_for_the_next_time(self):
        with mock.patch.object(vinyl_api, "set_key") as set_key, mock.patch.dict(os.environ):
            os.environ.pop("PLAYER_VOLUME", None)
            self.assertEqual(self.api.get_state()["volume"], "100")
            for percent, kept in ((40, "40"), (0, "0"), (900, "100")):
                self.api.set_volume(percent)
                self.assertEqual((set_key.call_args.args[2], self.api.get_state()["volume"]), (kept, kept))

    def test_reports_of_the_player_with_nonsense_are_refused(self):
        self.api._engine.files.report.return_value = {"ok": True}
        self.assertTrue(self.api.report_playing("tick", 1, None, 200)["ok"])
        self.api._engine.files.report.assert_called_once_with("tick", 1, 0.0, 200.0)
        self.assertFalse(self.api.report_playing("tick", None)["ok"])

    def test_validate_settings(self):
        self.assertIsNone(vinyl_api.validate_settings({"RECORD_SECONDS": "12"}))
        self.assertIn("RECORD_SECONDS", vinyl_api.validate_settings({"RECORD_SECONDS": "0"}))
        self.assertIn("LISTEN_INTERVAL_SEC", vinyl_api.validate_settings({"LISTEN_INTERVAL_SEC": "abc"}))

    def test_get_settings_never_returns_secret_values(self):
        with mock.patch.object(vg, "LISTENBRAINZ_TOKEN", "super-secret-token"), mock.patch.object(
            vg, "LASTFM_API_SECRET", "another-secret"
        ):
            out = self.api.get_settings()
        flat = repr(out)
        self.assertNotIn("super-secret-token", flat)
        self.assertNotIn("another-secret", flat)
        self.assertTrue(out["secrets"]["LISTENBRAINZ_TOKEN"])

    def test_save_settings_rejects_bad_numbers_and_writes_nothing(self):
        with mock.patch.object(vinyl_api, "set_key") as set_key:
            res = self.api.save_settings({"values": {"RECORD_SECONDS": "-3"}, "secrets": {}})
        self.assertFalse(res["ok"])
        set_key.assert_not_called()

    def test_save_settings_blank_secret_keeps_stored_value(self):
        with mock.patch.object(vinyl_api, "set_key") as set_key, mock.patch.object(vg, "reload_config"):
            res = self.api.save_settings(
                {"values": {"RECORD_SECONDS": "10"}, "secrets": {"LISTENBRAINZ_TOKEN": "", "DISCOGS_TOKEN": "tok"}}
            )
        self.assertTrue(res["ok"])
        written = {c.args[1] for c in set_key.call_args_list}
        self.assertIn("RECORD_SECONDS", written)
        self.assertIn("DISCOGS_TOKEN", written)
        self.assertNotIn("LISTENBRAINZ_TOKEN", written)

    def test_save_settings_moves_the_fingerprint_folder_only_when_asked(self):
        with mock.patch.object(vinyl_api, "set_key"), mock.patch.object(vg, "reload_config"):
            self.assertTrue(self.api.save_settings({"values": {}})["ok"])
            self.assertFalse(hasattr(self.api._engine, "prints_folder"))
            self.assertTrue(self.api.save_settings({"values": {}, "prints_folder": ""})["ok"])
        self.assertEqual(self.api._engine.prints_folder, "")

    def test_a_fingerprint_folder_that_cannot_be_used_saves_nothing(self):
        with mock.patch.object(vinyl_api, "set_key") as set_key:
            res = self.api.save_settings({"values": {"RECORD_SECONDS": "10"}, "prints_folder": "bad"})
        self.assertEqual(res, {"ok": False, "error": "no such folder"})
        set_key.assert_not_called()

    def test_choosing_a_folder_only_reports_it(self):
        fake = mock.Mock(FileDialog=mock.Mock(FOLDER=20))
        self.api._window = mock.Mock()
        with mock.patch.dict(sys.modules, {"webview": fake}):
            self.api._window.create_file_dialog.return_value = ("D:\\Music",)
            self.assertEqual(self.api.choose_prints_folder(), {"ok": True, "folder": "D:\\Music"})
            self.api._window.create_file_dialog.return_value = None  # Cancelled.
            self.assertEqual(self.api.choose_prints_folder(), {"ok": True, "folder": ""})
            self.api._window.create_file_dialog.side_effect = RuntimeError("closed")
            self.assertFalse(self.api.choose_prints_folder()["ok"])
        self.assertFalse(hasattr(self.api._engine, "prints_folder"))

    def test_skin_and_tutorial_choice_survive_a_restart(self):
        with tempfile.TemporaryDirectory(prefix="vinylspin_look_test_") as tmp, mock.patch.dict(os.environ):
            env = Path(tmp) / ".env"  # Its own settings file. Never the one the app would use.
            env.touch()
            for key in ("UI_SKIN", "SHOW_GUIDE"):
                os.environ.pop(key, None)
            with mock.patch.object(vg, "ENV_PATH", env):
                vg.reload_config()
                state = self.api.get_state()
                self.assertEqual((state["skin"], state["show_guide"]), ("", True))
                self.assertTrue(self.api.save_settings({"values": {"UI_SKIN": "dark-olive"}})["ok"])
                self.assertTrue(self.api.set_show_guide(False)["ok"])
                self.assertFalse(self.api.get_state()["show_guide"])
                for key in ("UI_SKIN", "SHOW_GUIDE"):
                    os.environ.pop(key, None)
                vg.reload_config()  # What a new start reads.
                state = self.api.get_state()
                self.assertEqual((state["skin"], state["show_guide"]), ("dark-olive", False))
                self.api.set_show_guide(True)
                vg.reload_config()
                self.assertTrue(self.api.get_state()["show_guide"])
        vg.reload_config()

    def test_settings_without_a_skin_leave_it_alone(self):
        with mock.patch.object(vinyl_api, "set_key") as set_key, mock.patch.object(vg, "reload_config"):
            self.api.save_settings({"values": {"RECORD_SECONDS": "10"}})
        self.assertNotIn("UI_SKIN", {c.args[1] for c in set_key.call_args_list})

    def test_events_are_cached_and_not_sent_before_ready(self):
        window = mock.Mock()
        self.api._window = window
        self.api._on_event("log", {"message": "hello", "level": "info", "time": "00:00:00"})
        self.api._on_event("now", {"track": "Rain"})
        window.evaluate_js.assert_not_called()
        state = self.api.get_state()
        self.assertEqual(state["log"][0]["message"], "hello")
        self.assertEqual(state["now"]["track"], "Rain")

    def test_events_reach_the_page_after_ready_and_cleared_drops_now(self):
        window = mock.Mock()
        self.api._window = window
        with mock.patch("threading.Thread"):
            self.api.ready()
        self.api._on_event("now", {"track": "Rain"})
        self.api._on_event("cleared", {})
        self.assertEqual(window.evaluate_js.call_count, 2)
        self.assertIn("VinylBridge", window.evaluate_js.call_args_list[0].args[0])
        self.assertIsNone(self.api.get_state()["now"])

    def test_remove_missing_records_round_trip(self):
        vg.MISSING_FILE.write_text(
            json.dumps([{"key": "a::b", "artist": "A", "album": "B", "detected_track": "T"}]), encoding="utf-8"
        )
        rows = self.api.get_missing_records()
        self.assertEqual(rows[0]["key"], "a::b")
        res = self.api.remove_missing_records(["a::b"])
        self.assertEqual(res["removed"], 1)
        self.assertEqual(res["rows"], [])

    def test_lastfm_finish_requires_begin(self):
        self.assertFalse(self.api.lastfm_finish_auth()["ok"])

    def test_picker_api_is_public_and_delegates_to_engine(self):
        public = [n for n in dir(self.api) if not n.startswith("_")]
        for name in ("search_collection", "lock_release", "unlock_release", "forget_album"):
            self.assertIn(name, public)
        with mock.patch.object(self.api._engine, "search_collection", return_value=[{"id": 7}]) as s:
            self.assertEqual(self.api.search_collection("tool"), [{"id": 7}])
            s.assert_called_once_with("tool")
        with mock.patch.object(self.api._engine, "lock_release", return_value={"ok": True}) as lock:
            self.assertTrue(self.api.lock_release(7, 2)["ok"])
            lock.assert_called_once_with(7, 2)
        with mock.patch.object(self.api._engine, "unlock", return_value={"ok": True}) as unlock:
            self.assertTrue(self.api.unlock_release()["ok"])
            unlock.assert_called_once_with()
        with mock.patch.object(self.api._engine, "forget_album", return_value={"ok": True}) as forget:
            self.assertTrue(self.api.forget_album(7)["ok"])
            forget.assert_called_once_with(7)

    def test_search_collection_handles_none_query(self):
        with mock.patch.object(self.api._engine, "search_collection", return_value=[]) as s:
            self.api.search_collection(None)
            s.assert_called_once_with("")


if __name__ == "__main__":
    unittest.main()
