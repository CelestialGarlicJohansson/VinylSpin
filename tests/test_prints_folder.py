"""The folder of the learned albums: moving it, and a picked folder whose drive is not connected.

Every file here is inside a temporary directory made for one test, also the settings file and the default folder.
"""
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ["APPDATA"] = tempfile.mkdtemp(prefix="vinylspin_folder_test_")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import offline  # noqa: E402,F401 - before vinyl_gui
import numpy as np  # noqa: E402
from dotenv import dotenv_values  # noqa: E402

import album_prints as ap  # noqa: E402
import vinyl_engine  # noqa: E402
import vinyl_gui as vg  # noqa: E402

TITLES = ["one", "two", "three"]
CODES, TIMES = np.arange(500, dtype=np.uint32), np.arange(500, dtype=np.int32)


def teach(store, rid, *tracks):
    for i in tracks:
        store.add(rid, TITLES, i, CODES + i, TIMES, 60)


def names(folder):
    return sorted(p.name for p in folder.iterdir())


class Folders(unittest.TestCase):
    def setUp(self):
        if Path(tempfile.gettempdir()).resolve() not in vg.APP_DATA_DIR.resolve().parents:
            self.fail(f"Refusing to run: {vg.APP_DATA_DIR} is not a temporary data folder.")
        temp = tempfile.TemporaryDirectory(prefix="vinylspin_folder_")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.old, self.new = self.root / "old", self.root / "new"
        self.new.mkdir()
        self.saved = []

    def save(self):
        self.saved.append(names(self.old))  # The old files must still be there at this moment.

    def learned(self, store, rid):
        return sorted(store.lengths(rid, TITLES))


class MoveTests(Folders):
    def setUp(self):
        super().setUp()
        self.store = ap.AlbumPrints(self.old)
        teach(self.store, 5, 0, 1)
        teach(self.store, 6, 2)

    def test_albums_move_and_the_old_files_go_last(self):
        (self.old / "notes.txt").write_text("mine")
        (self.old / "holiday.npz").write_text("mine")
        (self.new / "7.txt").write_text("mine")
        self.assertEqual(self.store.move(self.new, True, self.save), (2, []))
        self.assertEqual(self.saved, [["5.npz", "6.npz", "holiday.npz", "notes.txt"]])
        self.assertEqual(names(self.old), ["holiday.npz", "notes.txt"])
        self.assertEqual(names(self.new), ["5.npz", "6.npz", "7.txt"])
        self.assertEqual((self.learned(self.store, 5), self.learned(self.store, 6)), ([0, 1], [2]))
        teach(self.store, 5, 2)
        self.assertEqual(self.learned(ap.AlbumPrints(self.new), 5), [0, 1, 2])

    def test_there_and_back_again(self):
        self.store.move(self.new, True, self.save)
        self.store.move(self.old, False, lambda: None)
        self.assertEqual((names(self.old), names(self.new)), (["5.npz", "6.npz"], []))

    def test_an_album_in_both_folders_keeps_the_more_complete_one(self):
        there = ap.AlbumPrints(self.new)
        teach(there, 5, 2)
        teach(there, 6, 0, 1)
        teach(there, 8, 0)
        self.assertEqual(self.store.move(self.new, True, self.save), (2, [5, 6]))
        self.assertEqual([self.learned(self.store, r) for r in (5, 6, 8)], [[0, 1], [0, 1], [0]])
        self.assertEqual(names(self.new), ["5.npz", "5.npz.bak", "6.npz", "6.npz.bak", "8.npz"])
        aside = [sorted(ap._read(self.new / f"{r}.npz.bak").tracks) for r in (5, 6)]
        self.assertEqual(aside, [[2], [2]])
        self.assertEqual(names(self.old), [])

    def test_an_older_bak_file_is_not_overwritten(self):
        teach(ap.AlbumPrints(self.new), 5, 2)
        (self.new / "5.npz.bak").write_text("older")
        self.store.move(self.new, True, self.save)
        self.assertEqual((self.new / "5.npz.bak").read_text(), "older")
        self.assertTrue((self.new / "5.npz.bak2").exists())

    def test_a_failed_copy_leaves_both_folders_as_they_were(self):
        teach(ap.AlbumPrints(self.new), 5, 2)
        before = (self.new / "5.npz").read_bytes()
        copy = shutil.copyfile

        def fails_on_second(source, target):
            if Path(source).name == "6.npz":
                Path(target).write_bytes(b"half")
                raise OSError("disk full")
            return copy(source, target)

        with mock.patch.object(ap.shutil, "copyfile", fails_on_second), self.assertRaises(OSError):
            self.store.move(self.new, True, self.save)
        self.assertEqual((names(self.new), (self.new / "5.npz").read_bytes()), (["5.npz"], before))
        self.assertEqual((names(self.old), self.saved), (["5.npz", "6.npz"], []))
        teach(self.store, 6, 0)
        self.assertEqual(self.learned(ap.AlbumPrints(self.old), 6), [0, 2])

    def test_a_copy_that_cannot_be_read_back_is_a_failure(self):
        with mock.patch.object(ap.shutil, "copyfile", lambda s, t: Path(t).write_bytes(b"damaged")):
            with self.assertRaises(OSError):
                self.store.move(self.new, True, self.save)
        self.assertEqual((names(self.new), names(self.old)), ([], ["5.npz", "6.npz"]))

    def test_a_setting_that_cannot_be_saved_is_a_failure(self):
        with self.assertRaises(PermissionError):
            self.store.move(self.new, True, mock.Mock(side_effect=PermissionError))
        self.assertEqual((names(self.new), names(self.old)), ([], ["5.npz", "6.npz"]))
        self.assertEqual(self.store.folder, self.old)

    def test_a_folder_that_does_not_exist_or_is_the_same(self):
        with self.assertRaises(FileNotFoundError):
            self.store.move(self.root / "nowhere", True, self.save)
        self.assertEqual(self.store.move(self.old, True, self.save), (0, []))
        self.assertEqual(names(self.old), ["5.npz", "6.npz"])


class MissingFolderTests(Folders):
    def setUp(self):
        super().setUp()
        teach(ap.AlbumPrints(self.new), 5, 0, 1)
        self.away = self.root / "unplugged"
        self.new.rename(self.away)
        self.store = ap.AlbumPrints(self.new, picked=True)
        self.store.preload()

    def listen(self):
        """What the listening loop does with a sample, some time after the last look for the folder."""
        self.store._looked_at -= ap.LOOK_AGAIN_SEC
        self.store.match(np.zeros(4096, np.float32))

    def test_nothing_is_saved_until_the_folder_is_back_and_then_no_track_is_lost(self):
        self.assertFalse(self.store.available)
        self.assertEqual(self.learned(self.store, 5), [])
        with self.assertRaises(FileNotFoundError):
            teach(self.store, 5, 2)
        self.assertFalse(self.new.exists())  # Not created: it would hide the real one.
        self.away.rename(self.new)
        teach(self.store, 5, 2)
        self.assertTrue(self.store.available)
        self.assertEqual(self.learned(ap.AlbumPrints(self.new), 5), [0, 1, 2])

    def test_listening_looks_again_now_and_then_but_lengths_never_does(self):
        self.away.rename(self.new)
        with mock.patch.object(Path, "is_dir", side_effect=AssertionError("must not look")):
            self.assertEqual(self.learned(self.store, 5), [])
            self.assertIsNone(self.store.match(np.zeros(4096, np.float32)))  # Looked a moment ago.
        self.listen()
        self.assertEqual((self.store.available, self.learned(self.store, 5)), (True, [0, 1]))

    def test_unplugged_while_running_does_not_start_a_new_folder(self):
        self.away.rename(self.new)
        self.listen()
        self.assertEqual(self.learned(self.store, 5), [0, 1])
        self.new.rename(self.away)
        with self.assertRaises(FileNotFoundError):
            teach(self.store, 5, 2)
        self.assertFalse(self.new.exists())

    def test_another_folder_can_be_picked_while_the_old_one_is_gone(self):
        other = self.root / "other"
        other.mkdir()
        self.assertEqual(self.store.move(other, True, lambda: None), (0, []))
        self.assertTrue(self.store.available)
        teach(self.store, 5, 2)
        self.assertEqual((names(other), names(self.away)), (["5.npz"], ["5.npz"]))


class EngineTests(Folders):
    def setUp(self):
        super().setUp()
        self.default, self.env = self.root / "default", self.root / "settings.env"
        self.env.touch()
        for p in (
            mock.patch.object(vg, "DEFAULT_PRINTS_DIR", self.default),
            mock.patch.object(vg, "ENV_PATH", self.env),
            mock.patch.object(vg, "ALBUM_PRINTS_DIR", ""),
            mock.patch.dict(os.environ, {"ALBUM_PRINTS_DIR": ""}),
            mock.patch.object(vinyl_engine.session_log, "write", lambda *_: None),
        ):
            p.start()
            self.addCleanup(p.stop)
        self.events = []
        self.eng = self.engine()

    def engine(self):
        eng = vinyl_engine.VinylEngine(lambda ev, data: self.events.append((ev, data)))
        eng.collection = [{"id": 5, "title": "Nine Lives", "tracks": [{"title": t, "norm": t} for t in TITLES]}]
        return eng

    def logs(self):
        return [d["message"] for ev, d in self.events if ev == "log"]

    def test_the_choice_survives_a_restart_and_default_brings_it_back(self):
        teach(self.eng.prints, 5, 0)
        self.assertEqual(self.eng.set_prints_folder(str(self.new)), {"ok": True})
        self.assertIn("1 learned album moved", self.logs()[-1])
        vg.ALBUM_PRINTS_DIR = os.environ["ALBUM_PRINTS_DIR"] = ""
        vg.reload_config()  # From the settings file, as at the next start.
        again = self.engine()
        self.assertEqual(again.prints_info(), {
            "folder": str(self.new), "default_folder": str(self.default), "picked": True, "available": True,
        })
        again.prints.preload()
        self.assertEqual(self.learned(again.prints, 5), [0])
        self.assertEqual(again.set_prints_folder(""), {"ok": True})
        self.assertFalse(again.prints_info()["picked"])
        self.assertEqual((names(self.new), names(self.default)), ([], ["5.npz"]))
        self.assertEqual(again.set_prints_folder(str(self.default)), {"ok": True})
        self.assertFalse(again.prints_info()["picked"])

    def test_drive_roots_network_folders_and_quotes_survive_the_settings_file(self):
        def only_save(path, picked, save):
            save()
            return 0, []

        with mock.patch.object(self.eng.prints, "move", only_save):
            for folder in ("D:\\", "\\\\server\\share\\Music", "D:\\Garlic's Music\\new #1", "Z:\\\u00c5land"):
                self.assertTrue(self.eng.set_prints_folder(folder)["ok"], folder)
                self.assertEqual(Path(dotenv_values(self.env)["ALBUM_PRINTS_DIR"]), Path(folder))

    def test_refused_while_listening_and_for_unusable_folders(self):
        for status in ("listening", "stopping"):
            self.eng.status = status
            self.assertIn("Stop listening", self.eng.set_prints_folder(str(self.new))["error"])
        self.eng.status = "idle"
        self.assertIn("nothing was changed", self.eng.set_prints_folder(str(self.root / "nowhere"))["error"])
        self.assertFalse(self.eng.set_prints_folder("Music")["ok"])
        self.assertEqual((vg.ALBUM_PRINTS_DIR, self.env.read_text()), ("", ""))

    def test_a_missing_folder_is_reported_once_and_so_is_its_return(self):
        teach(ap.AlbumPrints(self.new), 5, 0, 1)
        away = self.root / "unplugged"
        self.new.rename(away)
        vg.ALBUM_PRINTS_DIR = self.new.as_posix()
        eng = self.engine()
        eng.session.set_hard_lock(5)
        eng.prints.preload()
        for _ in range(2):
            eng._check_prints_folder()
        self.assertEqual(len(self.logs()), 1)
        self.assertIn("not available", self.logs()[0])
        self.assertEqual(self.events[-1], ("learned", {"release_id": 5, "learned": 0, "total": 3, "available": False}))
        away.rename(self.new)
        eng.prints._looked_at -= ap.LOOK_AGAIN_SEC
        eng._match_learned(np.zeros(44100, np.float32))
        self.assertIn("is back", self.logs()[-1])
        self.assertEqual(self.events[-1], ("learned", {"release_id": 5, "learned": 2, "total": 3, "available": True}))


if __name__ == "__main__":
    unittest.main()
