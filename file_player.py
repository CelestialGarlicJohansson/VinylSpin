"""Music files played in the window itself. The page has the sound; this knows what plays and does the rest: scrobble,
Discord, set list, and tempo. Nothing has to be recognized, because the files say what they are.
"""
from __future__ import annotations

import asyncio
import base64
import binascii
import threading
import time

import numpy as np

import vinyl_gui as vg
from discord_link import DiscordLink
from local_files import Album, NothingToPlay, Track, open_music

SCROBBLE_SEC = 240.0  # A track counts as played after half of it, or after this long...
SHORTEST_SEC = 30.0  # ...and not at all if it is no longer than this. The rules of Last.fm and ListenBrainz.
CALM_SEC = 1.0  # Discord allows few updates, so skipping through an album sends only where it ends.


class PlayCounter:
    """How much of a track was really heard. Moving the slider is not listening."""

    def __init__(self, length: float, now: float) -> None:
        self.length = length
        self.started_at = now
        self.heard = 0.0
        self.position = 0.0
        self.counted = False
        self._at = now

    def move(self, position: float, now: float) -> None:
        """The music goes on from here: after a pause, or after the slider was moved."""
        self.position, self._at = position, now

    def tick(self, position: float, now: float) -> bool:
        """The music has played to ``position``. True once, when the track counts as played."""
        step = position - self.position
        if 0 < step <= now - self._at + 1:
            self.heard += step
        self.move(position, now)
        if self.counted or self.length <= SHORTEST_SEC or self.heard < min(self.length / 2, SCROBBLE_SEC):
            return False
        self.counted = True
        return True


class FilePlayer:
    def __init__(self, engine) -> None:
        self._eng = engine
        self._lock = threading.RLock()  # Every call from the page comes in a thread of its own.
        self._opened = 0  # Counts the albums, so that each has an id of its own.
        self.album: Album | None = None
        self.index = -1
        self.playing = False
        self._play: PlayCounter | None = None
        self._scrobbled: set[int] = set()
        self._discord_cover = ""
        self._activity: dict | None = None  # What Discord should show now, and since when we know.
        self._activity_at = 0.0
        self._discord_done: threading.Event | None = None
        self._tempo_done: threading.Event | None = None

    # ---- the album ------------------------------------------------------------------------------
    def open(self, paths) -> dict:
        """Open these files and folders, and tell the page to play them. Slow for a big folder."""
        try:
            album = open_music(paths)
        except NothingToPlay as e:
            return {"ok": False, "error": str(e)}
        except OSError as e:
            return {"ok": False, "error": f"Could not open that: {e}"}
        if vg.MEDIA_FORMAT != "files":
            self._eng.set_medium("files")  # Dropped on the window while a record was playing.
        with self._lock:
            self._silence()
            self._opened += 1
            self.album, self.index, self._play, self._scrobbled = album, -1, None, set()
        self._discord_cover = self._cover_on_discogs(album)
        what = f"'{album.artist} - {album.title}'" if album.artist else f"'{album.title}'"
        count = len(album.tracks)
        self._eng.log(f"[Files] Opened {what} ({count} track{'' if count == 1 else 's'}).")
        for kind, number in album.skipped.items():
            self._eng.log(f"[!] Skipped {number} {kind} file{'' if number == 1 else 's'}, which VinylSpin cannot play.")
        if album.unreadable:
            self._eng.log(f"[!] Skipped {album.unreadable} damaged file{'' if album.unreadable == 1 else 's'}.")
        if album.more:
            self._eng.log(f"[!] That was a lot of music. Only the first {count} files are listed.")
        nameless = sum(not t.artist for t in album.tracks)
        if nameless:
            self._eng.log(f"[!] {nameless} of these files do not say who the artist is. They play, but cannot be scrobbled.")
        self.show(play=True)
        return {"ok": True}

    def _cover_on_discogs(self, album: Album) -> str:
        """Discord needs a picture from the internet, so it only gets one for an album in the collection."""
        first = album.tracks[0]
        match = vg.match_collection(album.artist, first.album, "", self._eng.collection) if album.artist else None
        same = match is not None and vg.normalize(match.get("title", "")) == vg.normalize(first.album)
        return match.get("cover_image") or "" if same else ""

    def state(self) -> dict | None:
        """For the page: where the files are, and what they are."""
        album = self.album
        if album is None:
            return None
        return {
            "id": self._id(),
            "covers": list(dict.fromkeys(t.cover for t in album.tracks)),
            "tracks": [
                {"url": t.path.as_uri(), "title": t.title, "artist": t.artist, "album": t.album, "length": t.length}
                for t in album.tracks
            ],
        }

    def _id(self) -> str:
        return f"files:{self._opened}"

    def tracklist(self) -> dict | None:
        album = self.album
        if album is None:
            return None
        rows = []
        for i, t in enumerate(album.tracks):
            row = {"i": i, "side": t.side, "pos": str(t.number), "title": t.title}
            if t.artist and t.artist != t.album_artist:
                row["artist"] = t.artist
            rows.append(row)
        return {
            "release_id": self._id(), "artist": album.artist, "title": album.title, "year": album.year or None,
            "sides": album.sides(), "tracks": rows,
        }

    def show(self, play: bool = False) -> None:
        """Put the open album on screen, if there is one."""
        self._eng.emit("files", {"album": self.state(), "play": play})
        self._eng.emit("cleared", {})
        self._eng.emit("tracklist", {"tracklist": self.tracklist(), "looking": False})
        for i in self._scrobbled:
            self._eng.emit("scrobbled", {"release_id": self._id(), "track_index": i})
        if self.album is not None and self.index >= 0:
            self._emit_now(self.album.tracks[self.index])

    def on_discord(self) -> bool:
        return self._discord_done is not None

    def leave(self) -> None:
        """The user listens to a record again. The album stays open for later."""
        with self._lock:
            self._silence()
            self._play = None
            done, self._discord_done = self._discord_done, None
        if done is not None:
            done.set()

    # ---- what the page reports --------------------------------------------------------------------
    def report(self, kind: str, index: int, position: float, length: float) -> dict:
        """``kind``: started, tick, moved, paused, resumed, or failed. The answer has the tempo for the page."""
        now = time.time()
        with self._lock:
            if vg.MEDIA_FORMAT != "files" or self.album is None or not 0 <= index < len(self.album.tracks):
                return {"ok": False}
            track = self.album.tracks[index]
            if kind == "failed":
                self._eng.log(f"[!] Could not play '{track.path.name}'. Was it moved, or is it damaged?")
                self._silence()
            elif kind == "started":
                self._start(track, index, length, now)
            elif index == self.index and self._play is not None:
                self._go_on(kind, track, position, now)
        return {"ok": True, **self._eng.tempo_state()}

    def _start(self, track: Track, index: int, length: float, now: float) -> None:
        self.index = index
        self._play = PlayCounter(track.length or length, now)
        self._eng.log(f"[Files] Playing '{self._line(track)}'.")
        self._eng.tempo.forget()
        self._sound_on(track, 0.0, now)
        self._emit_now(track)

    def _go_on(self, kind: str, track: Track, position: float, now: float) -> None:
        play = self._play
        if kind == "tick":
            if play.tick(position, now) and track.artist:
                threading.Thread(target=self._scrobble, args=(track, self.index, play.started_at), daemon=True).start()
            return
        play.move(position, now)
        if kind == "paused":
            self._silence()
        elif kind == "resumed" or self.playing:
            self._sound_on(track, position, now)

    def _sound_on(self, track: Track, position: float, now: float) -> None:
        self.playing = True
        self._set_activity(vg.build_discord_activity(
            self._line(track), " \u2022 ".join(filter(None, (track.kind, track.quality))), track.album or track.title,
            int(now - position), self._discord_cover,
        ))
        if self._discord_done is None:
            self._discord_done = threading.Event()
            threading.Thread(target=lambda done: asyncio.run(self._discord(done)), args=(self._discord_done,), daemon=True).start()
        if self._tempo_done is None:
            self._tempo_done = threading.Event()
            threading.Thread(target=self._eng.watch_tempo, args=(self._tempo_done,), daemon=True).start()

    def _silence(self) -> None:
        self.playing = False
        self._set_activity(None)
        done, self._tempo_done = self._tempo_done, None
        if done is not None:
            done.set()

    def sound(self, data: str, rate: float) -> None:
        """A piece of what is playing, as 16-bit mono samples in Base64, for the tempo."""
        if not self.playing:
            return
        try:
            samples = np.frombuffer(base64.b64decode(data), dtype="<i2")
        except (binascii.Error, ValueError):
            return
        if samples.size and 8000 <= rate <= 400000:
            self._eng.tempo.add(samples.astype(np.float32) / 32768, float(rate))

    # ---- telling the others -------------------------------------------------------------------------
    @staticmethod
    def _line(track: Track) -> str:
        return " - ".join(filter(None, (track.artist, track.title, track.kind)))

    def _emit_now(self, track: Track) -> None:
        self._eng.emit("now", {
            "artist": track.artist, "track": track.title, "album": track.album, "year": track.year or None,
            "format": " \u2022 ".join(filter(None, (track.kind, track.quality))), "release_id": None, "discogs_url": None,
            "art_url": track.cover, "source": "files", "track_index": self.index, "side": track.side,
        })

    def _scrobble(self, track: Track, index: int, started_at: float) -> None:
        album_id = self._id()
        done = self._eng.scrobble_file(track, started_at)
        if done and album_id == self._id():
            self._scrobbled.add(index)
            self._eng.emit("scrobbled", {"release_id": album_id, "track_index": index})

    def _set_activity(self, activity: dict | None) -> None:
        self._activity, self._activity_at = activity, time.monotonic()

    async def _discord(self, done: threading.Event) -> None:
        """Runs in a thread of its own from the first track until the user listens to a record again."""
        link = DiscordLink(
            lambda: vg.connect_discord_rpc(vg.DISCORD_APP_ID, log_fn=self._eng.log), self._eng.log, self._eng.set_discord
        )
        shown = None
        await link.start()
        try:
            while not done.is_set():
                wanted = self._activity
                if wanted != shown and (wanted is None or time.monotonic() - self._activity_at >= CALM_SEC):
                    shown = wanted
                    await (link.clear() if wanted is None else link.update(**wanted))
                await asyncio.sleep(0.25)
        finally:
            if shown is not None:
                await link.clear()
            await link.close()
            if not self._eng.is_listening():
                self._eng.set_discord("idle")
