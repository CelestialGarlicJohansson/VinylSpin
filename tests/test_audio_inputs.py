"""Choosing, finding again, and using a sound input, on a made-up PC where things get plugged in and out."""
import asyncio
import contextlib
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

os.environ["APPDATA"] = tempfile.mkdtemp(prefix="vinylspin_inputs_test_")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import offline  # noqa: E402,F401 - before vinyl_gui
import numpy as np  # noqa: E402
from dotenv import dotenv_values  # noqa: E402

import audio_inputs  # noqa: E402
import vinyl_api  # noqa: E402
import vinyl_engine  # noqa: E402
import vinyl_gui as vg  # noqa: E402

MAPPER, HEADSET, WEBCAM = "Sound Mapper", "Microphone (Headset)", "Microphone (Webcam)"
SCARLETT, UCA202 = "Analogue 1 + 2 (Focusrite USB Audio)", "Line In (Behringer UCA202)"
DEFAULT = "Windows default input"
real_sleep = asyncio.sleep


class MadeUpPC:
    """PortAudio as it is on Windows: it lists the inputs when it starts, once for each sound system. An MME number opens
    whatever has that number in Windows right now, even if PortAudio's own list is old."""

    SYSTEMS = ("MME", "Windows DirectSound", "Windows WASAPI", "Windows WDM-KS")

    def __init__(self, *plugged):
        self.plugged = list(plugged)
        self.known: list[tuple[int, str]] = []  # (sound system, complete name)
        self.starts = 0
        self.fail_starts = 0
        self.stopped_while_open: list[str] = []  # PortAudio would crash or hang.
        self.open: list[str] = []  # Names of the inputs that are open now...
        self.used: list[str] = []  # ...and of all that were opened, in order...
        self.through: list[str] = []  # ...with the sound system.
        self.broken: set = set()  # Cannot be opened: a name, or (sound system, name).
        self.mute: set = set()  # The same for those that open, but send no data.
        self.quiet: set[str] = set()  # Send data, but no sound.
        self.block_sec = 0.001  # Much faster than real sound.
        self.restart()

    def windows_inputs(self):
        return [n for n in self.plugged if n != MAPPER]

    def terminate(self):
        if not vg.sd._initialized:
            raise vg.sd.PortAudioError("not initialized")
        self.stopped_while_open += self.open
        vg.sd._initialized = 0

    def restart(self):
        if self.fail_starts:
            self.fail_starts -= 1
            raise vg.sd.PortAudioError("Error initializing PortAudio")
        vg.sd._initialized = 1
        self.known = [(system, n) for system in range(4) for n in self.plugged if system < 2 or n != MAPPER]
        self.starts += 1

    def query_devices(self, number=None):
        rows = [{"name": n if system else n[:31], "hostapi": system, "max_input_channels": 2} for system, n in self.known]
        rows.append({"name": "Speakers", "hostapi": 0, "max_input_channels": 0})
        return rows if number is None else rows[number]

    def query_hostapis(self, number=None):
        rows = [{"name": n} for n in self.SYSTEMS]
        return rows if number is None else rows[number]

    def stream(self, device=None, blocksize=0, callback=None, **_):
        pc, done = self, threading.Event()

        class Stream:
            def __enter__(self):
                system, self.name = pc.known[device]
                if system == 0:
                    self.name = pc.plugged[device] if device < len(pc.plugged) else None
                self.system = pc.SYSTEMS[system].removeprefix("Windows ")
                if self.name not in pc.plugged or {self.name, (self.system, self.name)} & pc.broken:
                    raise vg.sd.PortAudioError("Error opening InputStream: Device unavailable")
                pc.open.append(self.name)
                pc.used.append(self.name)
                pc.through.append(self.system)
                threading.Thread(target=self.feed, daemon=True).start()
                return self

            def feed(self):
                while not done.wait(pc.block_sec) and self.name in pc.plugged:  # Plugged in again, it has to be opened again.
                    if not {self.name, (self.system, self.name)} & pc.mute:
                        level = 0.0 if self.name in pc.quiet else 0.1
                        callback(np.full((blocksize, 1), level, np.float32), blocksize, None, None)

            def __exit__(self, *_):
                done.set()
                pc.open.remove(self.name)
                return False

        return Stream()


class InputCase(unittest.TestCase):
    def setUp(self):
        self.pc = MadeUpPC(MAPPER, HEADSET, SCARLETT)
        folder = tempfile.TemporaryDirectory(prefix="vinylspin_inputs_env_")
        self.addCleanup(folder.cleanup)
        for p in (
            mock.patch.object(vg, "ENV_PATH", Path(folder.name) / ".env"),  # Never the real settings.
            mock.patch.dict(os.environ, {"AUDIO_DEVICE_NAME": "", "AUDIO_DEVICE_INDEX": ""}),
            mock.patch.object(audio_inputs, "windows_inputs", self.pc.windows_inputs),
            mock.patch.object(vinyl_engine.session_log, "write", lambda *_: None),
            mock.patch.object(vg.sd, "_initialized", 1),
            mock.patch.object(vg.sd, "_terminate", self.pc.terminate),
            mock.patch.object(vg.sd, "_initialize", self.pc.restart),
            mock.patch.object(vg.sd, "query_devices", self.pc.query_devices),
            mock.patch.object(vg.sd, "query_hostapis", self.pc.query_hostapis),
            mock.patch.object(vg.sd, "InputStream", self.pc.stream),
        ):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(lambda: self.assertEqual(self.pc.stopped_while_open, []))

    @staticmethod
    def saved():
        return dotenv_values(vg.ENV_PATH).get("AUDIO_DEVICE_NAME")

    def wait_for(self, what, sec=5.0):
        end = time.monotonic() + sec
        while not what():
            self.assertLess(time.monotonic(), end, "Waited too long")
            time.sleep(0.005)


class ChoiceTests(InputCase):
    def setUp(self):
        super().setUp()
        self.logs, self.changes = [], []
        self.inputs = self.app_start()

    def app_start(self):
        """The app is opened. PortAudio starts with it."""
        self.pc.restart()
        return audio_inputs.AudioInputs(self.logs.append, lambda: self.changes.append(1))

    def shown(self):
        state = self.inputs.state()
        return next((i["label"] for i in state["items"] if i["id"] == state["selected"]), None)

    def use(self):
        """Open the chosen input the way the app does. Returns the input that was really opened."""
        for _ in range(3):  # As many as there are ways to open it.
            try:
                with self.inputs.use() as row, vg.open_capture(row["index"], lambda _b: None):
                    return self.pc.open[0]
            except audio_inputs.TryAgain:
                pass
        self.fail("It never gives up")

    def test_the_choice_stays_when_the_numbers_move(self):
        self.inputs.choose(SCARLETT)
        self.pc.plugged.insert(1, WEBCAM)
        self.inputs.rescan()
        self.assertEqual(self.shown(), SCARLETT)
        self.assertEqual(self.use(), SCARLETT)

    def test_an_old_number_is_never_opened(self):
        self.inputs.choose(SCARLETT)
        self.assertEqual(self.use(), SCARLETT)
        self.pc.plugged[:] = [MAPPER, WEBCAM, HEADSET, SCARLETT]  # Nobody presses Refresh.
        self.assertEqual(self.use(), SCARLETT)
        self.pc.plugged[:] = [MAPPER, SCARLETT, WEBCAM, HEADSET]  # Another default input in Windows.
        self.assertEqual(self.use(), SCARLETT)

    def test_a_number_that_changed_just_before_opening_is_given_up(self):
        self.inputs.choose(SCARLETT)
        for plugged, stays in ((True, False), (False, True)):
            with self.inputs.use() as row:
                if plugged:
                    self.pc.plugged.insert(1, WEBCAM)
                with vg.open_capture(row["index"], lambda _b: None):
                    self.assertEqual((self.pc.open == [SCARLETT], not self.inputs.interrupted()), (stays, stays))
                    self.pc.plugged.append(UCA202)  # Later on, this is no reason to stop.
                    self.assertEqual(self.inputs.interrupted(), not stays)

    def test_a_new_list_is_made_only_when_something_changed(self):
        self.inputs.expire()
        before = self.pc.starts
        for _ in range(5):
            self.use()
        self.assertEqual(self.pc.starts, before + 1)

    def test_an_input_that_is_not_connected_stays_chosen(self):
        self.inputs.choose(SCARLETT)
        self.pc.plugged.remove(SCARLETT)
        self.inputs = self.app_start()  # Opened once without the interface.
        self.assertEqual(self.shown(), f"{SCARLETT} (not connected)")
        with self.assertRaisesRegex(vg.InputError, r"Focusrite USB Audio\)' is not connected"):
            self.use()
        self.assertEqual(self.saved(), SCARLETT)
        self.assertEqual(self.pc.used, [])
        self.pc.plugged.append(SCARLETT)
        self.assertEqual(self.use(), SCARLETT)
        self.assertEqual(self.shown(), SCARLETT)

    def test_a_number_saved_by_an_older_version_becomes_a_name(self):
        os.environ["AUDIO_DEVICE_INDEX"] = "2"
        self.assertEqual(self.shown(), SCARLETT)
        self.assertIsNone(self.saved())  # Only looking changes nothing: the interface may not be plugged in yet.
        self.assertEqual(self.use(), SCARLETT)
        self.assertEqual(self.saved(), SCARLETT)
        self.pc.plugged.insert(1, WEBCAM)
        self.assertEqual(self.use(), SCARLETT)

    def test_the_apps_own_choice_is_open_until_it_is_used(self):
        self.assertEqual(self.shown(), DEFAULT)
        self.pc.plugged.append(UCA202)
        self.inputs.rescan()
        self.assertEqual(self.shown(), UCA202)
        self.assertEqual(self.use(), UCA202)
        self.pc.plugged.remove(UCA202)
        self.inputs.rescan()
        self.assertEqual(self.shown(), f"{UCA202} (not connected)")  # Not silently the microphone.

    def test_another_usb_port_is_remembered(self):
        self.pc.plugged[:] = [MAPPER, HEADSET, "Line (USB Audio CODEC )"]
        self.inputs = self.app_start()
        self.inputs.choose("Line (USB Audio CODEC )")
        self.use()
        self.pc.plugged[:] = [MAPPER, HEADSET, "Line (2- USB Audio CODEC )"]
        self.assertEqual(self.use(), "Line (2- USB Audio CODEC )")
        self.assertFalse(self.inputs.interrupted())
        self.assertEqual(self.saved(), "Line (2- USB Audio CODEC )")

    def test_a_renamed_input_in_another_usb_port(self):
        """A name given in Windows belongs to the port: seen with a real UCA202."""
        renamed, plain = "Line In (Behringer UCA202) (USB Audio CODEC )", "Microphone (2- USB Audio CODEC )"
        self.pc.plugged.append(renamed)
        self.inputs.rescan()
        self.inputs.choose(renamed)
        self.assertEqual(self.use(), renamed)
        for old, new in ((renamed, plain), (plain, renamed), (renamed, plain)):  # There and back, after one use each.
            self.pc.plugged.remove(old)
            with self.assertRaisesRegex(vg.InputError, "is not connected"):
                self.use()
            self.pc.plugged.append(WEBCAM)  # Something else does not count.
            with self.assertRaisesRegex(vg.InputError, "is not connected"):
                self.use()
            self.pc.plugged.remove(WEBCAM)
            self.pc.plugged.append(new)
            self.assertEqual(self.use(), new)
            self.assertEqual((self.saved(), self.inputs.state()["selected"]), (new, new))
            self.assertEqual(sum("is now called" in line for line in self.logs), 1)
            self.logs.clear()

    def test_another_input_of_the_same_device_does_not_take_over(self):
        mic, line, stereo = "Microphone (Realtek Audio)", "Line In (Realtek Audio)", "Stereo Mix (Realtek Audio)"
        self.pc.plugged += [mic, line]
        self.inputs.rescan()
        self.inputs.choose(mic)
        self.use()
        self.pc.plugged.remove(mic)
        more = ["Line 1 (Realtek Audio)", stereo]
        for new in ([], more):  # It was there all the time; and one of two is a guess.
            self.pc.plugged += new
            with self.assertRaisesRegex(vg.InputError, "is not connected"):
                self.use()
        self.pc.plugged[:] = [n for n in self.pc.plugged if n not in more]
        self.inputs = self.app_start()  # The app does not know now what was there with the microphone.
        with self.assertRaisesRegex(vg.InputError, "is not connected"):
            self.use()
        self.assertEqual(self.saved(), mic)

    def test_every_name_survives_the_settings_file(self):
        names = [
            "Bob's \"Mixer\"", "Mikrofon (Gerät für Übung)", "マイク (USB)", "In 1 = left # right",
            "Headset (@System32\\drivers\\bthhfenum.sys,#2;%1 Hands-Free%0\r\n;(WH-1000XM3))", "Ends with \\",
        ]
        self.pc.plugged[:] = [MAPPER, *names]
        self.inputs = self.app_start()
        self.assertEqual(len(self.inputs.rows()), len(names) + 1)
        for number, row in enumerate(self.inputs.rows()[:-1]):
            with self.subTest(names[number]):
                self.inputs.choose(row["id"])
                vg.load_dotenv(vg.ENV_PATH, override=True)  # As the app does when it starts or settings are saved.
                self.assertEqual(self.use(), names[number])
                self.assertEqual(self.inputs.interrupted(), False)

    def test_no_input_at_all(self):
        self.pc.plugged.clear()
        self.inputs = self.app_start()
        self.assertEqual(self.inputs.state(), {"items": [], "selected": ""})
        with self.assertRaisesRegex(vg.InputError, "Windows has no sound input"):
            self.use()
        self.pc.plugged.append(HEADSET)
        self.assertEqual(self.use(), HEADSET)

    def test_portaudio_that_did_not_start_is_started_again(self):
        self.inputs.choose(SCARLETT)
        self.pc.fail_starts = 1
        self.inputs.rescan()
        self.assertIn("Could not list the sound inputs", self.logs[-1])
        self.assertIn("not connected", self.shown())
        self.inputs.rescan()
        self.assertEqual(self.use(), SCARLETT)

    def test_a_failing_input_is_looked_up_again_only_now_and_then(self):
        self.inputs.choose(SCARLETT)
        self.pc.broken.add(SCARLETT)
        self.inputs.expire()
        before = self.pc.starts
        for _ in range(5):
            with self.assertRaisesRegex(vg.InputError, r"Focusrite USB Audio\)' does not work \(Error opening"):
                self.use()
        self.assertEqual(self.pc.starts, before + 1)
        with mock.patch.object(audio_inputs, "NEW_LIST_SEC", 0.0):
            for _ in range(3):
                with self.assertRaises(vg.InputError):
                    self.use()
        self.assertGreaterEqual(self.pc.starts, before + 3)

    def test_another_way_to_open_it_is_found_and_kept(self):
        self.inputs.choose(SCARLETT)
        self.pc.broken |= {("MME", SCARLETT), ("DirectSound", SCARLETT)}
        with mock.patch.object(audio_inputs, "NEW_LIST_SEC", 0.0):
            for _ in range(3):
                self.assertEqual(self.use(), SCARLETT)
        self.assertEqual(self.pc.through, ["WASAPI"] * 3)
        told = [line for line in self.logs if "does not work" in line]
        self.assertEqual([line.split(" (Error")[0].split("through ")[1] for line in told], ["MME", "DirectSound"])
        self.assertIn("Trying WASAPI.", told[1])
        # Something was plugged in: maybe the first way works now.
        self.pc.broken.clear()
        self.pc.plugged.append(WEBCAM)
        self.use()
        self.assertEqual(self.pc.through[-1], "MME")

    def test_another_input_starts_with_the_first_way(self):
        self.pc.broken.add(("MME", SCARLETT))
        for name, through in ((SCARLETT, "DirectSound"), (HEADSET, "MME"), (DEFAULT, "MME"), (SCARLETT, "DirectSound")):
            self.inputs.choose(name)
            self.use()
            self.assertEqual(self.pc.through[-1], through)

    def test_a_number_of_any_sound_system_is_understood(self):
        for number, entry in enumerate(self.pc.query_devices()):
            if entry["hostapi"] < 3 and entry["max_input_channels"]:
                os.environ["AUDIO_DEVICE_INDEX"] = str(number)
                self.assertEqual(self.shown(), DEFAULT if entry["name"] == MAPPER else self.pc.known[number][1])

    def test_a_new_list_waits_until_the_input_is_closed(self):
        self.inputs.choose(SCARLETT)
        stop, opened = threading.Event(), []

        def listen():
            while not stop.is_set():
                with self.inputs.use() as row, vg.open_capture(row["index"], lambda _b: None):
                    opened.append(self.pc.open[0])
                    while not stop.is_set() and not self.inputs.interrupted():
                        time.sleep(0.001)

        listener = threading.Thread(target=listen)
        listener.start()
        self.wait_for(lambda: opened)
        before = self.pc.starts
        self.pc.plugged.insert(1, WEBCAM)
        askers = [threading.Thread(target=self.inputs.rescan) for _ in range(4)]  # Refresh, clicked four times.
        for t in askers:
            t.start()
        for t in askers:
            t.join(5)
        self.wait_for(lambda: self.pc.open == [SCARLETT])
        stop.set()
        listener.join(5)
        self.assertFalse(listener.is_alive() or any(t.is_alive() for t in askers))
        self.assertGreaterEqual(self.pc.starts, before + 4)
        self.assertEqual(set(opened), {SCARLETT})
        self.assertFalse(self.inputs.interrupted())

    def test_an_input_that_never_closes_does_not_block_refresh_forever(self):
        with mock.patch.object(audio_inputs, "LET_GO_SEC", 0.2), self.inputs.use():
            self.inputs.rescan()
            self.assertIn("does not respond", self.logs[-1])
            self.assertFalse(self.inputs.interrupted())

    def test_the_page_is_told_only_about_real_changes(self):
        self.inputs.rows()
        self.inputs.rescan()
        self.assertEqual(self.changes, [])
        self.pc.plugged.append(WEBCAM)
        self.inputs.rescan()
        self.assertEqual(self.changes, [1])


class WindowsListTests(unittest.TestCase):
    def test_windows_can_be_asked(self):
        """The real call. Which inputs there are depends on the PC, even whether there are any."""
        names = audio_inputs.windows_inputs()
        self.assertEqual(names, audio_inputs.windows_inputs())
        self.assertTrue(all(isinstance(n, str) and len(n) <= 31 for n in names))


class CaptureTests(InputCase):
    def test_only_wasapi_lets_windows_convert_the_rate(self):
        """WASAPI refuses 44.1 kHz on a device that Windows runs at 48 kHz."""
        asked = []
        with mock.patch.object(vg.sd, "InputStream", lambda **kw: asked.append(kw["extra_settings"])), \
                mock.patch.object(vg.sd, "query_devices", lambda i: {"hostapi": i}), \
                mock.patch.object(vg.sd, "query_hostapis", lambda i: {"name": ["MME", "Windows WASAPI", "Windows WDM-KS"][i]}):
            for number in (0, 1, 2, None):
                vg.open_capture(number, lambda _b: None)
        self.assertEqual([a is not None for a in asked], [False, True, False, False])
        self.assertEqual(asked[1]._streaminfo.flags, vg.sd._lib.paWinWasapiAutoConvert)

    def test_an_input_without_data_ends_the_sample(self):
        self.pc.mute.add(SCARLETT)
        with mock.patch.object(vg, "CAPTURE_STALL_SEC", 0.2), self.assertRaisesRegex(vg.InputError, "no sound data"):
            vg.record_audio_snippet(2, 1, 44100, lambda *_: None, None, lambda: False)
        self.assertEqual(self.pc.open, [])

    def test_an_input_that_stops_in_the_middle_ends_the_sample(self):
        blocks = []

        def level(_db):
            blocks.append(1)
            if len(blocks) == 5:
                self.pc.plugged.remove(SCARLETT)

        with mock.patch.object(vg, "CAPTURE_STALL_SEC", 0.2), self.assertRaises(vg.InputError):
            vg.record_audio_snippet(2, 1, 44100, lambda *_: None, level, lambda: False)
        self.assertEqual(len(blocks), 5)


MIX = {
    "id": 7, "artist": "Various", "norm_artist": "various", "title": "Mix", "norm_title": "mix", "year": 1999,
    "format_str": "CD", "cover_image": "", "track_lengths": True,
    "tracks": [{"title": t, "norm": t.lower(), "position": str(i + 1), "duration": "5:00"} for i, t in enumerate(("One", "Two"))],
}


class ListeningTests(InputCase):
    """The real listen loop, in its real thread, on the made-up PC."""

    def setUp(self):
        super().setUp()
        self.events = []
        self.pause = 0.01  # What a second of waiting takes here.

        async def quick_sleep(sec):
            await real_sleep(min(sec, 1) * self.pause)

        async def connect(*_a, **_k):
            return mock.AsyncMock()

        async def identify(*_a, **_k):
            return None

        for p in (
            mock.patch.object(vinyl_engine.asyncio, "sleep", quick_sleep),
            mock.patch.object(vinyl_engine.Shazam, "__init__", lambda self, *a, **k: None),
            mock.patch.object(vg, "connect_discord_rpc", connect),
            mock.patch.object(vg, "identify_track", identify),
            mock.patch.object(vg, "write_snippet", lambda *_a: "not-written.wav"),
            mock.patch.object(vg, "submit_listenbrainz", mock.Mock(return_value=True)),
            mock.patch.object(vg, "scrobble_lastfm", mock.Mock(return_value=True)),
            mock.patch.object(vg, "RECORD_SECONDS", 1),
            mock.patch.object(vg, "LISTEN_INTERVAL_SEC", 15),
            mock.patch.object(vg, "CAPTURE_STALL_SEC", 0.3),
            mock.patch.object(vg, "DISCOGS_TOKEN", ""),
        ):
            p.start()
            self.addCleanup(p.stop)
        self.api = vinyl_api.VinylApi(self.make_engine)
        self.eng.collection = [MIX]
        self.addCleanup(self.stop)
        self.api.refresh_inputs()
        self.api.select_input(SCARLETT)

    def make_engine(self, emit):
        self.eng = vinyl_engine.VinylEngine(lambda ev, data: (self.events.append((ev, data)), emit(ev, data)))
        return self.eng

    def stop(self):
        self.api.stop_listening()
        if self.eng.worker_thread:
            self.eng.worker_thread.join(5)
            self.assertFalse(self.eng.worker_thread.is_alive(), "Stop did not work")
        self.assertEqual([m for m in self.logs() if m.startswith("[Error]")], [])
        self.assertEqual(self.pc.open, [])

    def logs(self, part=""):
        return [d["message"] for ev, d in self.events if ev == "log" and part in d["message"]]

    def signal(self):
        return self.api.get_level()["signal"]

    def start(self, sampled=True):
        self.assertTrue(self.api.start_listening()["ok"])
        if sampled:
            self.wait_for(lambda: self.logs("Captured"))

    def test_the_signal_is_active_silent_or_missing(self):
        self.assertEqual(self.signal(), "idle")
        self.start()
        self.assertEqual(self.signal(), "active")
        self.pc.quiet.add(SCARLETT)
        self.wait_for(lambda: self.signal() == "silent")
        self.pc.plugged.remove(SCARLETT)
        self.wait_for(lambda: self.signal() == "none")
        self.stop()
        self.assertEqual(self.signal(), "idle")

    def test_sound_from_the_input_before_does_not_count(self):
        self.pc.block_sec = 0.02  # So 3 s of sound data take more than 1 s here.
        self.pc.quiet.add(HEADSET)
        for following in (False, True):
            with self.subTest(following=following):
                self.api.select_input(SCARLETT)
                if following:
                    self.eng.lock_release(7, track_index=0)
                else:
                    self.start(sampled=False)
                self.wait_for(lambda: self.signal() == "active")
                self.api.select_input(HEADSET)
                self.wait_for(lambda: self.pc.open == [HEADSET])
                time.sleep(0.2)
                self.assertEqual(self.signal(), "silent")

    def test_another_input_is_used_at_once(self):
        self.pc.block_sec = 0.2  # A sample takes 4 s: the change has to come in the middle of it.
        self.start(sampled=False)
        self.wait_for(lambda: self.pc.open == [SCARLETT])
        self.api.select_input(HEADSET)
        self.wait_for(lambda: self.pc.open == [HEADSET], 1)
        self.assertEqual(self.pc.used, [SCARLETT, HEADSET])
        self.assertEqual(self.logs("Too quiet"), [])
        self.assertIsNone(self.eng._quiet_since)  # The cut-off sample was not silence.

    def test_another_input_is_used_at_once_in_the_pause_between_samples(self):
        with mock.patch.object(vg, "LISTEN_INTERVAL_SEC", 10**6):  # Without a reason, this pause does not end.
            self.start()
            time.sleep(0.2)
            self.assertEqual((self.pc.used, self.pc.open), ([SCARLETT] * 2, [SCARLETT]))  # Opened again for the pause.
            self.api.select_input(HEADSET)
            self.wait_for(lambda: self.pc.used[:3] == [SCARLETT, SCARLETT, HEADSET], 1)
            self.wait_for(lambda: len(self.logs("Captured")) == 2)
            self.pc.plugged.append(WEBCAM)  # The page gets the new list without a click on Refresh.
            self.wait_for(lambda: WEBCAM in str([d for ev, d in self.events if ev == "inputs"]), 1)
            self.assertEqual(set(self.pc.used[2:]), {HEADSET})

    def test_the_wave_and_the_tempo_go_on_in_the_pause(self):
        with mock.patch.object(vg, "LISTEN_INTERVAL_SEC", 10**6), mock.patch.object(self.eng.tempo, "add") as add:
            self.start()
            self.wait_for(lambda: self.pc.used == [SCARLETT] * 2)
            add.reset_mock()
            self.wait_for(lambda: add.call_count > 5)
            self.assertEqual(self.signal(), "active")
            self.pc.quiet.add(SCARLETT)
            self.wait_for(lambda: self.signal() == "silent")
            self.assertEqual(len(self.logs("Captured")), 1)  # Shazam is not asked more often for it.

    def test_the_tempo_hears_samples_and_pauses_as_one(self):
        """It needs 8 seconds, and both may be shorter than that."""
        with mock.patch.object(self.eng.tempo, "forget") as forget:
            self.start()
            self.wait_for(lambda: len(self.logs("Captured")) == 3)
            forget.assert_not_called()

    def test_refresh_and_stop_work_in_the_pause(self):
        with mock.patch.object(vg, "LISTEN_INTERVAL_SEC", 10**6):
            self.start()
            self.wait_for(lambda: self.pc.used == [SCARLETT] * 2)
            starts = self.pc.starts
            self.api.refresh_inputs()
            self.assertEqual(self.pc.starts, starts + 1)
            self.wait_for(lambda: len(self.logs("Captured")) == 2)
            self.stop()

    def test_an_input_that_fails_in_the_pause_is_tried_again_after_it(self):
        self.start()
        self.pc.broken.add(SCARLETT)
        self.wait_for(lambda: self.signal() == "none" and self.logs("[!]"))
        self.pc.broken.clear()
        self.wait_for(lambda: self.signal() == "active")
        self.assertEqual(len(self.logs("[!]")), 1)

    def test_refresh_works_while_listening(self):
        self.pc.block_sec = 0.2
        self.start(sampled=False)
        self.wait_for(lambda: self.pc.open)
        before = self.pc.starts
        self.pc.plugged.insert(1, WEBCAM)
        result = self.api.refresh_inputs()
        self.assertEqual(self.pc.starts, before + 1)
        self.assertIn(WEBCAM, str(result["items"]))
        self.assertEqual(result["selected"], SCARLETT)
        self.assertEqual(self.logs("refreshed")[-1], "[Audio] Devices refreshed: 4 inputs found.")
        self.wait_for(lambda: self.pc.open == [SCARLETT])
        self.assertEqual(set(self.pc.used), {SCARLETT})

    def test_an_input_that_is_plugged_in_later_is_used_by_itself(self):
        self.pc.plugged.remove(SCARLETT)
        self.start(sampled=False)
        self.wait_for(lambda: self.signal() == "none")
        self.assertEqual(self.eng.status, "listening")
        time.sleep(0.5)  # Several tries.
        self.assertEqual(len(self.logs("is not connected")), 1)
        self.assertEqual(self.pc.used, [])
        self.pc.plugged.append(SCARLETT)
        self.wait_for(lambda: self.logs("Captured"))
        self.assertEqual(self.signal(), "active")
        self.assertEqual(set(self.pc.used), {SCARLETT})
        self.assertEqual([d["selected"] for ev, d in self.events if ev == "inputs"][-1], SCARLETT)
        self.assertFalse([i for i in self.api.get_state()["inputs"]["items"] if i.get("missing")])

    def test_another_usb_port_while_listening(self):
        plain = "Microphone (Focusrite USB Audio)"
        self.pc.block_sec = 0.05  # A sample takes 1 s, so the input is unplugged in the middle of its first one.
        self.start(sampled=False)
        self.wait_for(lambda: self.signal() == "active")
        for old, new in ((SCARLETT, plain), (plain, SCARLETT)):
            self.pc.plugged.remove(old)
            self.wait_for(lambda: self.signal() == "none")
            self.pc.plugged.append(new)
            self.wait_for(lambda: self.signal() == "active")
            self.assertEqual(self.pc.used[-1], new)
            page = [d for ev, d in self.events if ev == "inputs"][-1]
            self.assertEqual(page["selected"], new)
            self.assertFalse([i for i in page["items"] if i.get("missing")])

    def test_unplugging_in_the_middle_is_noticed_and_recovers(self):
        self.pc.block_sec = 0.02
        self.start()
        self.wait_for(lambda: self.pc.open)
        self.pc.plugged.remove(SCARLETT)
        self.wait_for(lambda: self.logs("is not connected"))
        self.assertEqual(self.logs("does not work"), [])  # It is only unplugged.
        self.assertEqual((self.signal(), self.eng.status), ("none", "listening"))
        captured = len(self.logs("Captured"))
        self.pc.plugged.insert(0, SCARLETT)
        self.wait_for(lambda: len(self.logs("Captured")) > captured)
        self.assertEqual(set(self.pc.used), {SCARLETT})

    def test_an_input_that_cannot_be_opened_is_reported_once(self):
        self.pc.broken.add(SCARLETT)
        self.start(sampled=False)
        self.wait_for(lambda: self.signal() == "none")
        time.sleep(0.5)
        self.assertEqual((len(self.logs("[!]")), len(self.logs("Trying"))), (1, 2))
        self.assertEqual(len(self.logs("Sampling")), 1)
        self.assertEqual(self.eng.status, "listening")
        self.api.select_input(HEADSET)
        self.wait_for(lambda: self.signal() == "active")

    def test_no_pause_between_samples_is_no_reason_to_hurry(self):
        self.pc.broken.add(SCARLETT)
        self.pause = 0.1
        tries = []
        use = self.eng.inputs.use
        with mock.patch.object(vg, "LISTEN_INTERVAL_SEC", 0), \
                mock.patch.object(self.eng.inputs, "use", lambda: (tries.append(1), use())[1]):
            self.start(sampled=False)
            time.sleep(0.55)
            self.stop()
        self.assertLessEqual(len(tries), 7 * 3)  # Three ways to open it each time.

    def test_another_way_is_tried_without_a_pause(self):
        self.pc.broken.add(("MME", SCARLETT))
        with mock.patch.object(vg, "LISTEN_INTERVAL_SEC", 10**6):  # Without a reason, this pause does not end.
            self.start()
        self.assertEqual(set(self.pc.through), {"DirectSound"})

    def test_an_input_that_is_silent_one_way_is_opened_another_way(self):
        self.pc.mute.add(("MME", SCARLETT))
        self.start(sampled=False)
        self.wait_for(lambda: self.signal() == "none")
        self.wait_for(lambda: len(self.logs("Captured")) >= 3)
        self.assertEqual(self.signal(), "active")
        self.assertEqual(self.pc.through[:3], ["MME", "DirectSound", "DirectSound"])
        self.assertEqual((len(self.logs("[!]")), len(self.logs("Trying DirectSound"))), (0, 1))

    def test_an_unknown_input_changes_nothing(self):
        self.assertFalse(self.api.select_input("Nothing")["ok"])
        self.assertEqual(self.saved(), SCARLETT)
        self.assertEqual(self.events[-1][0], "inputs")  # The page shows the real choice again.

    def follow(self):
        self.pc.block_sec = 0.01
        self.eng.lock_release(7, track_index=0)
        self.start(sampled=False)
        self.wait_for(lambda: self.eng._take is not None)

    def test_following_goes_on_with_another_input(self):
        self.follow()
        clock, take = self.eng._follow, self.eng._take
        self.api.select_input(HEADSET)
        self.wait_for(lambda: self.pc.open == [HEADSET])
        self.assertIs(self.eng._follow, clock)
        self.wait_for(lambda: self.eng._take is not take)  # There is a gap in it.
        self.assertEqual(len(self.logs("Following the album")), 1)
        before = self.pc.starts
        self.api.refresh_inputs()
        self.assertEqual(self.pc.starts, before + 1)
        self.wait_for(lambda: self.pc.open == [HEADSET])
        self.assertIs(self.eng._follow, clock)

    def test_following_goes_on_when_the_input_is_opened_another_way(self):
        self.follow()
        clock = self.eng._follow
        self.pc.mute.add(("MME", SCARLETT))
        self.wait_for(lambda: self.pc.through[-1] == "DirectSound" and self.signal() == "active")
        self.assertIs(self.eng._follow, clock)
        self.assertEqual(self.logs("Following is off"), [])

    def test_following_ends_when_the_input_is_gone_and_listening_goes_on(self):
        self.follow()
        self.pc.plugged.remove(SCARLETT)
        self.wait_for(lambda: self.logs("is not connected"))
        self.assertIsNone(self.eng._follow)
        self.assertEqual((len(self.logs("does not work")), len(self.logs("Following is off"))), (0, 1))
        self.assertEqual((self.signal(), self.eng.status), ("none", "listening"))
        self.pc.plugged.append(SCARLETT)
        self.wait_for(lambda: self.logs("Captured"))


if __name__ == "__main__":
    unittest.main()
