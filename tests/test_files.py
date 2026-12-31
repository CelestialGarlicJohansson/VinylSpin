import base64
import os
import struct
import sys
import tempfile
import time
import unittest
import wave
from pathlib import Path
from unittest import mock

os.environ["APPDATA"] = tempfile.mkdtemp(prefix="vinylspin_test_")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np  # noqa: E402

import offline  # noqa: E402,F401 - before vinyl_gui
import vinyl_gui as vg  # noqa: E402
import vinyl_engine  # noqa: E402
from file_player import PlayCounter  # noqa: E402
from local_files import NothingToPlay, open_music  # noqa: E402

JPEG = b"\xff\xd8\xff\xe0 a picture"


def flac(path, seconds=200, picture=None, **tags):
    """A FLAC file with everything but the music."""
    rate, bits = 48000, 24
    info = struct.pack(">HH", 4096, 4096) + bytes(6)
    info += ((rate << 44) | (1 << 41) | ((bits - 1) << 36) | (rate * seconds)).to_bytes(8, "big") + bytes(16)
    lines = [f"{k}={v}".encode() for k, v in tags.items()]
    comment = struct.pack("<I", 0) + struct.pack("<I", len(lines)) + b"".join(struct.pack("<I", len(x)) + x for x in lines)
    blocks = [(0, info), (4, comment)]
    if picture:
        kind = b"image/jpeg"
        blocks.append((6, struct.pack(">II", 3, len(kind)) + kind + bytes(20) + struct.pack(">I", len(picture)) + picture))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"fLaC" + b"".join(
        bytes([number | (0x80 if i == len(blocks) - 1 else 0)]) + len(data).to_bytes(3, "big") + data
        for i, (number, data) in enumerate(blocks)
    ))
    return path


def wav(path, seconds=1):
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(bytes(16000 * seconds))
    return path


class FolderCase(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="vinylspin_files_")))

    def album(self, name="Album", count=3, **tags):
        for n in range(1, count + 1):
            flac(self.folder / name / f"{n}.flac", **{
                "TITLE": f"{name} {n}", "ARTIST": "Ulver", "ALBUM": name, "TRACKNUMBER": n, "DATE": "2026-12-31", **tags,
            })
        return self.folder / name


class OpenMusicTests(FolderCase):
    def titles(self, *paths):
        return [t.title for t in open_music(paths or [self.folder]).tracks]

    def test_an_album_with_tags(self):
        album = open_music([self.album("Neverland II")])
        self.assertEqual((album.artist, album.title, album.year, album.sides()), ("Ulver", "Neverland II", "2026", ["Album"]))
        t = album.tracks[1]
        self.assertEqual((t.title, t.artist, t.album, t.number), ("Neverland II 2", "Ulver", "Neverland II", 2))
        self.assertEqual((t.length, t.kind, t.quality), (200, "FLAC", "24-bit / 48 kHz"))

    def test_the_track_number_decides_not_the_name_or_the_order_they_were_dropped_in(self):
        a = flac(self.folder / "z.flac", TITLE="First", TRACKNUMBER="1")
        b = flac(self.folder / "a.flac", TITLE="Tenth", TRACKNUMBER="10")
        c = flac(self.folder / "m.flac", TITLE="Second", TRACKNUMBER="2/10")
        self.assertEqual(self.titles(b, c, a), ["First", "Second", "Tenth"])

    def test_the_same_file_in_a_folder_and_by_itself_is_listed_once(self):
        folder = self.album()
        self.assertEqual(len(self.titles(folder, folder / "1.flac")), 3)

    def test_discs_from_tags_or_from_folders(self):
        flac(self.folder / "Tags" / "1.flac", TITLE="Two", ALBUM="Tags", TRACKNUMBER=1, DISCNUMBER=2)
        flac(self.folder / "Tags" / "2.flac", TITLE="One", ALBUM="Tags", TRACKNUMBER=1, DISCNUMBER=1)
        album = open_music([self.folder / "Tags"])
        self.assertEqual([(t.side, t.title) for t in album.tracks], [("Disc 1", "One"), ("Disc 2", "Two")])
        flac(self.folder / "Folders" / "CD 2" / "1.flac", TITLE="Two", ALBUM="Folders", TRACKNUMBER=1)
        flac(self.folder / "Folders" / "CD 1" / "1.flac", TITLE="One", ALBUM="Folders", TRACKNUMBER=1)
        album = open_music([self.folder / "Folders"])
        self.assertEqual([(t.side, t.title) for t in album.tracks], [("Disc 1", "One"), ("Disc 2", "Two")])

    def test_several_albums_are_tabs(self):
        self.album("Bergtatt", 1)
        self.album("Kveldssanger", 2)
        album = open_music([self.folder])
        self.assertEqual((album.title, album.artist, album.sides()), ("2 albums", "", ["Bergtatt", "Kveldssanger"]))
        self.assertEqual({t.album_artist for t in album.tracks}, {"Ulver"})

    def test_a_compilation_stays_one_album(self):
        for n, artist in enumerate(("A", "B"), 1):
            flac(self.folder / f"{n}.flac", TITLE="T", ARTIST=artist, ALBUM="Hits", TRACKNUMBER=n)
        album = open_music([self.folder])
        self.assertEqual((album.artist, album.title, len(album.tracks)), ("Various Artists", "Hits", 2))

    def test_without_tags_the_names_say_it(self):
        for name, expected in {
            "Ulver - Neverland II - 03 Aschenkraut": ("Ulver", "Neverland II", 3, "Aschenkraut"),
            "03 - Ulver - Aschenkraut": ("Ulver", "", 3, "Aschenkraut"),
            "3. Aschenkraut": ("", "", 3, "Aschenkraut"),
            "03 Aschenkraut": ("", "", 3, "Aschenkraut"),
            "Ulver - Aschenkraut": ("Ulver", "", 1, "Aschenkraut"),
            "7 Seconds": ("", "", 1, "7 Seconds"),
            "Aschenkraut": ("", "", 1, "Aschenkraut"),
        }.items():
            with self.subTest(name):
                t = open_music([wav(self.folder / f"{name}.wav")]).tracks[0]
                self.assertEqual((t.artist, t.album, t.number, t.title), expected)

    def test_the_cover_comes_from_the_file_or_from_beside_it(self):
        url = "data:image/jpeg;base64," + base64.b64encode(JPEG).decode()
        inside = flac(self.folder / "a" / "1.flac", picture=JPEG, TITLE="T")
        self.assertEqual(open_music([inside]).tracks[0].cover, url)
        beside = flac(self.folder / "b" / "CD1" / "1.flac", TITLE="T")
        self.assertEqual(open_music([beside]).tracks[0].cover, "")
        (self.folder / "b" / "Cover.JPG").write_bytes(JPEG)
        self.assertEqual(open_music([beside]).tracks[0].cover, url)

    def test_what_cannot_be_played_is_counted_and_the_rest_plays(self):
        folder = self.album(count=1)
        (folder / "2.aiff").write_bytes(b"x")
        (folder / "3.flac").write_bytes(b"not a flac")
        (folder / "._1.flac").write_bytes(b"left over by a Mac")
        (folder / "notes.txt").write_bytes(b"x")
        album = open_music([folder])
        self.assertEqual((len(album.tracks), album.skipped, album.unreadable), (1, {"AIFF": 1}, 1))

    def test_it_says_why_there_is_nothing_to_play(self):
        for name, text in {"a.wma": "WMA", "b.flac": "damaged", "c.zip": "Extract All", "d.txt": "no music"}.items():
            (self.folder / name[0]).mkdir()
            (self.folder / name[0] / name).write_bytes(b"x")
            with self.subTest(name), self.assertRaisesRegex(NothingToPlay, text):
                open_music([self.folder / name[0]])
        with self.assertRaisesRegex(NothingToPlay, "Extract All"):
            open_music([self.folder / "c" / "c.zip"])

    def test_a_huge_folder_is_cut_off(self):
        with mock.patch("local_files.MAX_FILES", 2):
            album = open_music([self.album(count=3)])
        self.assertEqual((len(album.tracks), album.more), (2, True))


class PlayCounterTests(unittest.TestCase):
    def listen(self, play, start, seconds, now):
        """One report a second, as the page sends them. The number of times the track counted."""
        return sum(play.tick(start + s, now + s) for s in range(1, seconds + 1))

    def test_half_of_it_counts_once(self):
        play = PlayCounter(200, 1000)
        self.assertEqual(self.listen(play, 0, 99, 1000), 0)
        self.assertEqual(self.listen(play, 99, 101, 1099), 1)

    def test_four_minutes_of_a_long_track_count(self):
        play = PlayCounter(3600, 1000)
        self.assertEqual(self.listen(play, 0, 239, 1000), 0)
        self.assertEqual(self.listen(play, 239, 1, 1239), 1)

    def test_jumping_ahead_is_not_listening(self):
        play = PlayCounter(200, 1000)
        self.listen(play, 0, 10, 1000)
        play.move(150, 1010)
        self.assertEqual(self.listen(play, 150, 50, 1010), 0)
        self.assertEqual(play.heard, 60)
        # Even if the page did not say that it jumped.
        play = PlayCounter(200, 1000)
        self.assertFalse(play.tick(199, 1001))
        self.assertEqual(play.heard, 0)

    def test_a_pause_does_not_count_and_does_not_reset(self):
        play = PlayCounter(200, 1000)
        self.listen(play, 0, 60, 1000)
        play.move(60, 1060)
        play.move(60, 5000)
        self.assertEqual(self.listen(play, 60, 39, 5000), 0)
        self.assertEqual(self.listen(play, 99, 1, 5039), 1)

    def test_late_reports_from_a_busy_or_minimized_window_count(self):
        play = PlayCounter(200, 1000)
        self.assertTrue(play.tick(100.4, 1100))

    def test_very_short_tracks_do_not_count(self):
        self.assertEqual(self.listen(PlayCounter(30, 1000), 0, 30, 1000), 0)
        self.assertEqual(self.listen(PlayCounter(0, 1000), 0, 300, 1000), 0)  # Length not known.


class PlayerTests(FolderCase):
    def setUp(self):
        super().setUp()
        self.events = []
        self.eng = vinyl_engine.VinylEngine(lambda ev, data: self.events.append((ev, data)))
        self.eng.collection = []
        self.player = self.eng.files
        self.listenbrainz = mock.Mock(return_value=True)
        self.now = 1_800_000_000.0
        self.discord = []

        async def link(done):  # The real one is tested in test_discord_link.py.
            while not done.is_set():
                if self.discord[-1:] != [self.player._activity]:
                    self.discord.append(self.player._activity)
                await vinyl_engine.asyncio.sleep(0.005)

        for p in (
            mock.patch.object(vg, "MEDIA_FORMAT", "vinyl"),
            mock.patch.object(vinyl_engine, "set_key"),
            mock.patch.dict(os.environ, {"MEDIA_FORMAT": "vinyl"}),
            mock.patch.object(vg, "submit_listenbrainz", self.listenbrainz),
            mock.patch.object(vg, "record_scrobble_timestamp"),
            mock.patch.object(vg, "is_in_cooldown", return_value=(False, 0)),
            mock.patch.object(self.eng, "set_list"),
            mock.patch.object(self.player, "_discord", link),
            mock.patch("file_player.time.time", lambda: self.now),
        ):
            self.enterContext(p)
        self.addCleanup(self.player.leave)

    def named(self, event):
        return [d for ev, d in self.events if ev == event]

    def logs(self):
        return [d["message"] for d in self.named("log")]

    def wait_for(self, what):
        end = time.monotonic() + 5
        while not what():
            self.assertLess(time.monotonic(), end, "Waited too long")
            time.sleep(0.002)

    def play(self, index, seconds, start=0):
        """As the page reports it."""
        if not start:
            self.player.report("started", index, 0, 200)
        for s in range(start + 1, start + seconds + 1):
            self.now += 1
            self.player.report("tick", index, s, 200)

    def test_opening_files_leaves_the_record_and_shows_the_album(self):
        with mock.patch.object(self.eng, "stop_listening") as stop:
            self.assertEqual(self.player.open([self.album("Neverland II")]), {"ok": True})
        stop.assert_called_once()
        self.assertEqual(vg.MEDIA_FORMAT, "files")
        files = self.named("files")[-1]
        self.assertTrue(files["play"])
        self.assertTrue(files["album"]["tracks"][0]["url"].startswith("file:///"))
        shown = self.named("tracklist")[-1]["tracklist"]
        self.assertEqual((shown["artist"], shown["title"], shown["sides"]), ("Ulver", "Neverland II", ["Album"]))
        self.assertEqual([t["title"] for t in shown["tracks"]], ["Neverland II 1", "Neverland II 2", "Neverland II 3"])

    def test_nothing_changes_if_there_is_nothing_to_play(self):
        self.assertIn("no music", self.player.open([self.folder])["error"])
        self.assertEqual((vg.MEDIA_FORMAT, self.player.state()), ("vinyl", None))

    def test_a_track_is_scrobbled_once_with_the_time_it_started(self):
        self.player.open([self.album("Neverland II")])
        started = self.now
        self.play(1, 200)
        self.wait_for(lambda: self.named("scrobbled"))
        self.listenbrainz.assert_called_once()
        self.assertEqual(self.listenbrainz.call_args.args, ("Ulver", "Neverland II 2", "Neverland II"))
        sent = self.listenbrainz.call_args.kwargs
        self.assertEqual((sent["listened_at"], sent["album_artist"], sent["release_id"]), (started, "Ulver", None))
        self.assertEqual(sent["file_info"], {"duration_ms": 200000, "tracknumber": "2"})
        self.assertEqual(self.named("scrobbled"), [{"release_id": "files:1", "track_index": 1}])
        self.eng.set_list.add.assert_called_once_with(started, "Ulver", "Neverland II 2", "Neverland II")

    def test_the_same_track_again_is_another_listen(self):
        self.player.open([self.album()])
        self.play(0, 150)
        self.wait_for(lambda: self.listenbrainz.call_count == 1)
        self.play(0, 150)
        self.wait_for(lambda: self.listenbrainz.call_count == 2)

    def test_without_an_artist_it_plays_but_is_not_scrobbled(self):
        self.player.open([wav(self.folder / "01 Demo.wav", 60)])
        self.assertTrue(any("do not say who the artist is" in line for line in self.logs()))
        self.play(0, 60)
        self.assertTrue(self.player._play.counted)
        self.listenbrainz.assert_not_called()

    def test_discord_shows_it_while_it_plays(self):
        self.player.open([self.album("Neverland II")])
        self.play(0, 5)
        self.wait_for(lambda: self.discord)
        shown = self.discord[-1]
        self.assertEqual((shown["details"], shown["state"]), ("Ulver - Neverland II 1 - FLAC", "FLAC \u2022 24-bit / 48 kHz"))
        self.assertEqual(shown["start"], self.now - 5)
        self.player.report("paused", 0, 5, 200)
        self.wait_for(lambda: self.discord[-1] is None)
        self.now += 60
        self.player.report("resumed", 0, 5, 200)
        self.wait_for(lambda: self.discord[-1])
        self.assertEqual(self.discord[-1]["start"], self.now - 5)  # The time on Discord fits the music.

    def test_discord_gets_a_cover_only_for_an_album_in_the_collection(self):
        record = {"id": 7, "artist": "Ulver", "title": "Neverland II", "cover_image": "https://i.discogs.com/7.jpg", "tracks": [],
                  "norm_artist": "ulver", "norm_title": "neverland ii", "format_str": "File"}
        self.eng.collection = [record]
        self.player.open([self.album("Neverland II")])
        self.assertEqual(self.player._discord_cover, "https://i.discogs.com/7.jpg")
        self.player.open([self.album("Bergtatt")])
        self.assertEqual(self.player._discord_cover, "")

    def test_a_file_that_does_not_play_is_named(self):
        self.player.open([self.album()])
        self.play(0, 3)
        self.player.report("failed", 1, 0, 0)
        self.assertFalse(self.player.playing)
        self.assertIn("[!] Could not play '2.flac'. Was it moved, or is it damaged?", self.logs())

    def test_another_format_ends_it_and_files_brings_the_album_back(self):
        self.player.open([self.album()])
        self.play(1, 150)
        self.wait_for(lambda: self.named("scrobbled"))
        self.eng.set_medium("cd")
        self.assertFalse(self.player.playing or self.player.on_discord())
        self.assertIsNone(self.eng.tracklist)
        self.assertFalse(self.player.report("tick", 1, 151, 200)["ok"])  # The page was still on its way.
        self.events.clear()
        self.eng.set_medium("files")
        self.assertFalse(self.named("files")[-1]["play"])
        self.assertEqual(self.named("now")[-1]["track_index"], 1)
        self.assertEqual(self.named("scrobbled"), [{"release_id": "files:1", "track_index": 1}])

    def test_choosing_files_ends_a_lock_and_a_picked_record_ends_the_files(self):
        self.eng.collection = [{
            "id": 7, "artist": "A", "title": "B", "formats": ["Vinyl"], "tracks": [{"position": "A1", "title": "T", "type_": "track"}],
        }]
        self.assertTrue(self.eng.lock_release(7)["ok"])
        self.player.open([self.album()])
        self.assertFalse(self.eng.session.hard_lock)
        self.assertTrue(self.named("unlocked"))
        self.assertTrue(self.eng.lock_release(7)["ok"])
        self.assertEqual(vg.MEDIA_FORMAT, "vinyl")
        self.assertEqual(self.eng.tracklist["release_id"], 7)
        self.assertEqual(self.named("tracklist")[-1]["tracklist"]["release_id"], 7)

    def test_nothing_is_listened_to_while_files_play(self):
        self.player.open([self.album()])
        self.assertFalse(self.eng.start_listening()["ok"])
        self.assertFalse(self.eng.is_listening())

    def test_the_sound_reaches_the_tempo_only_while_it_plays(self):
        self.player.open([self.album()])
        data = base64.b64encode(np.array([0, 16384, -32768], dtype="<i2").tobytes()).decode()
        with mock.patch.object(self.eng.tempo, "add") as add:
            self.player.sound(data, 22050)
            add.assert_not_called()
            self.play(0, 1)
            self.player.sound(data, 22050)
            self.player.sound("%%%", 22050)
            self.player.sound(data, 0)
        add.assert_called_once()
        samples, rate = add.call_args.args
        self.assertEqual((samples.tolist(), rate), ([0, 0.5, -1], 22050))

    def test_strange_reports_do_no_harm(self):
        self.assertFalse(self.player.report("started", 0, 0, 0)["ok"])  # Nothing is open.
        self.player.open([self.album()])
        for index in (-1, 3):
            self.assertFalse(self.player.report("started", index, 0, 0)["ok"])
        self.assertTrue(self.player.report("tick", 0, 5, 200)["ok"])  # Never started.
        self.assertIsNone(self.player._play)


if __name__ == "__main__":
    unittest.main()
