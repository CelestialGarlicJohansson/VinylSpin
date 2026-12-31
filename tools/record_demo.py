"""Record docs/learning.gif: how VinylSpin learns an album, in four steps.

Opens the real ui/index.html in headless Chrome with a made-up backend and a made-up album, so nothing from
anyone's accounts is shown and nothing goes online. The page runs on a clock that this script moves, so the film
is smooth on a slow computer too. The mouse pointer and the captions are drawn on the finished pictures.

Needs Google Chrome and two packages that the app itself does not use:
    pip install playwright pillow
    python tools/record_demo.py
"""
import argparse
import io
import json
import re
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
WIDTH, HEIGHT = 1120, 800  # The app window, in page pixels.
OUT_WIDTH = 960
SCALE = OUT_WIDTH / WIDTH
STRIP = 62  # Caption strip below the window, in GIF pixels.
FRAME_MS = 80
MAX_MB = 3

TRACKS = [
    ("Intro: Can Opener", "DJ Meowgaphone", "1:42"),
    ("3 AM Zoomies", "Midnight Tabby", "4:48"),
    ("Knock It Off the Table", "Gravity Paws", "5:12"),
    ("Red Dot", "Laser Chaser", "4:31"),
    ("If I Fits", "Cardboard Box", "3:58"),
    ("Purrs Per Minute", "The Bassline Kittens", "5:20"),
    ("Hairball (Remix)", "Tuxedo Unit", "4:44"),
    ("Asleep on the Keyboard", "Loaf Mode", "6:03"),
    ("Empty Bowl (It's Half Full Dub)", "DJ Meowgaphone", "5:15"),
]


def seconds(length: str) -> int:
    minutes, sec = length.split(":")
    return int(minutes) * 60 + int(sec)


ALBUM = {
    "release_id": 9,
    "artist": "DJ Meowgaphone",
    "title": "Nine Lives: A Drum & Purr DJ Mix",
    "year": 2009,
    "sides": ["CD"],
    "tracks": [
        {"i": i, "side": "CD", "pos": str(i + 1), "title": title, "artist": artist, "sec": seconds(length)}
        for i, (title, artist, length) in enumerate(TRACKS)
    ],
}

# Stands in for VinylApi (vinyl_api.py) and sends the same events as the engine.
BACKEND = """
(() => {
  const album = __ALBUM__;
  let status = 'idle', learned = 0, playing = false;
  const emit = (event, data) => window.VinylBridge.onEvent({ event, data });
  const log = (message, level) => {
    const d = new Date();
    const time = [d.getHours(), d.getMinutes(), d.getSeconds()].map(n => String(n).padStart(2, '0')).join(':');
    emit('log', { time, message, level: level || 'info' });
  };
  const services = () => {
    const on = status === 'listening';
    return { lastfm: { on: true, text: 'Last.fm: Scrobbling' }, listenbrainz: { on: true, text: 'ListenBrainz: Scrobbling' },
      discord: { on, text: on ? 'Discord RPC: Active' : 'Discord RPC: Idle' } };
  };
  const lock = () => ({ release_id: 9, artist: album.artist, title: album.title, art_url: 'demo-cover.svg', waiting: true,
    learned, total: album.tracks.length, available: true });
  const line = i => `'${album.tracks[i].artist} - ${album.tracks[i].title} - CD' from '${album.title}' \\u2022 CD.`;
  const demo = window.demo = {
    log,
    play(i, source, played) {
      const t = album.tracks[i];
      playing = true;
      emit('now', { artist: t.artist, track: t.title, album: album.title, year: album.year, format: 'CD \\u2022 Mixed', release_id: 9,
        discogs_url: 'https://www.discogs.com/release/9', art_url: 'demo-cover.svg', source, track_index: i, side: 'CD' });
      log(({ manual: '[Manual] Selected ', learned: '[Learned] Recognized ' }[source] || '[Follow] Now playing ') + line(i));
      emit('follow', { state: 'following', remaining: t.sec - (played || 0), last: i === album.tracks.length - 1 });
    },
    finish(i) {
      const last = i === album.tracks.length - 1;
      emit('scrobbled', { release_id: 9, track_index: i });
      if (last) {
        emit('unlocked', {});
        emit('follow', { state: 'ended', side: 'CD', last: true });
      }
      learned = i + 1;
      emit('learned', { release_id: 9, learned, total: album.tracks.length, available: true });
      log(`[Learned] '${album.tracks[i].title}' (${learned} of ${album.tracks.length} tracks of this album).`);
    },
    tracklist() { emit('tracklist', { tracklist: album }); }
  };
  const ok = () => ({ ok: true });
  const setStatus = s => { status = s; emit('status', { state: s }); emit('services', services()); return ok(); };
  window.pywebview = { api: {
    ready: () => ({ inputs: { items: [{ id: '2', label: 'Line In (USB Audio)', group: 'Line-In' }], selected: '2' },
      status, media: [{ key: 'vinyl', label: 'Vinyl' }, { key: 'cd', label: 'CD' }, { key: 'cassette', label: 'Cassette' },
        { key: 'files', label: 'Files' }],
      medium: localStorage.getItem('demo.medium') || 'vinyl', off_collection: null, services: services(), tracklist: null, now: null, sync: { running: false },
      missing_count: 0, skin: '', show_guide: false, log: [] }),
    get_level: () => {
      const t = Date.now() / 1000, on = status === 'listening';
      return { db: on ? -21 + 5 * Math.sin(t * 9) + 4 * Math.sin(t * 23.7) + 3 * Math.sin(t * 51.3) : -120, signal: on ? 'active' : 'idle',
        bpm: on && playing ? 174 : null, bpm_flip: true };
    },
    search_collection: q => q ? [{ id: 9, artist: album.artist, title: album.title, year: album.year, format: 'CD, Mixed' }] : [],
    preview_release: () => album,
    lock_release: () => {
      demo.tracklist();
      localStorage.setItem('demo.medium', 'cd');  // The app remembers the format, also after a restart.
      emit('medium', { medium: 'cd' });
      log(`[Lock] Locked to '${album.artist} - ${album.title}'. Other releases are ignored.`);
      emit('locked', lock());
      return ok();
    },
    start_listening: () => setStatus('listening'),
    manual_match: i => { demo.play(i, 'manual'); return ok(); }
  } };

  // Animations follow the script's clock too.
  const seen = new WeakSet();
  window.stepAnimations = ms => document.getAnimations().forEach(a => {
    if (!seen.has(a)) { seen.add(a); a.pause(); a.currentTime = 0; }
    const at = a.currentTime + ms;
    if (at >= a.effect.getComputedTiming().endTime) { a.finish(); } else { a.currentTime = at; }
  });
})();
"""


def font(name: str, size: int) -> ImageFont.FreeTypeFont:
    try:
        return ImageFont.truetype(name, size)
    except OSError:
        return ImageFont.load_default(size)


class Recorder:
    def __init__(self, page):
        self.page = page
        self.frames: list[Image.Image] = []
        self.pointer = (WIDTH * 0.62, HEIGHT * 0.62)
        self.pulse = 0  # Frames left of the ring around a click.
        self.step, self.text, self.note = 1, "", ""
        self.bold, self.plain, self.small = font("seguisb.ttf", 23), font("seguisb.ttf", 21), font("segoeui.ttf", 16)

    # ---- pictures ---------------------------------------------------------------------------------
    def shoot(self, count: int = 1, skip_sec: float = 0) -> None:
        """Take ``count`` pictures. ``skip_sec`` of music pass before each one (time-lapse)."""
        for _ in range(count):
            if skip_sec:
                self.page.clock.fast_forward(int(skip_sec * 1000))
            self.page.clock.run_for(FRAME_MS)
            self.page.evaluate("ms => stepAnimations(ms)", FRAME_MS)
            shot = Image.open(io.BytesIO(self.page.screenshot())).convert("RGB")
            frame = Image.new("RGB", (OUT_WIDTH, round(HEIGHT * SCALE) + STRIP), "#0b0f18")
            frame.paste(shot.resize((OUT_WIDTH, round(HEIGHT * SCALE))) if shot.width != OUT_WIDTH else shot, (0, 0))
            self._draw_caption(frame)
            self._draw_pointer(frame)
            self.frames.append(frame)

    def hold(self, sec: float) -> None:
        self.shoot(round(sec * 1000 / FRAME_MS))

    def _draw_caption(self, frame: Image.Image) -> None:
        draw = ImageDraw.Draw(frame)
        top = frame.height - STRIP
        middle = top + STRIP / 2
        draw.line([(0, top), (frame.width, top)], fill="#33415e")
        disc = Image.new("RGBA", (136, 136), (0, 0, 0, 0))
        ImageDraw.Draw(disc).ellipse((0, 0, 135, 135), fill="#f0a830")
        disc = disc.resize((34, 34), Image.Resampling.LANCZOS)
        frame.paste(disc, (20, round(middle - 17)), disc)
        draw.text((37, middle), str(self.step), font=self.bold, fill="#0b0f18", anchor="mm")
        draw.text((70, middle), self.text, font=self.plain, fill="#ffffff", anchor="lm")
        if self.note:
            draw.text((frame.width - 22, middle), self.note, font=self.small, fill="#9fb0cf", anchor="rm")

    def _draw_pointer(self, frame: Image.Image) -> None:
        """An arrow, drawn four times as large and shrunk for smooth edges."""
        x, y = self.pointer[0] * SCALE, self.pointer[1] * SCALE
        big = Image.new("RGBA", (320, 320), (0, 0, 0, 0))
        draw = ImageDraw.Draw(big)
        if self.pulse:
            radius = 110 - 20 * (self.pulse % 4)
            draw.ellipse((160 - radius, 160 - radius, 160 + radius, 160 + radius), outline="#f0a830", width=14)
            self.pulse -= 1
        arrow = [(0, 0), (0, 68), (16, 53), (27, 78), (38, 73), (27, 49), (49, 49)]
        draw.polygon([(160 + px * 1.15, 160 + py * 1.15) for px, py in arrow], fill="white", outline="black", width=5)
        small = big.resize((80, 80), Image.Resampling.LANCZOS)
        frame.paste(small, (round(x) - 40, round(y) - 40), small)

    # ---- actions ----------------------------------------------------------------------------------
    def caption(self, step: int, text: str, note: str = "") -> None:
        self.step, self.text, self.note = step, text, note

    def move(self, selector: str, sec: float = 0.6, at: tuple[float, float] = (0.5, 0.5)) -> None:
        box = self.page.locator(selector).first.bounding_box()
        target = (box["x"] + box["width"] * at[0], box["y"] + box["height"] * at[1])
        start, count = self.pointer, max(1, round(sec * 1000 / FRAME_MS))
        for k in range(1, count + 1):
            t = k / count
            t = t * t * (3 - 2 * t)
            self.pointer = tuple(a + (b - a) * t for a, b in zip(start, target))
            self.page.mouse.move(*self.pointer)
            self.shoot()

    def click(self, double: bool = False) -> None:
        (self.page.mouse.dblclick if double else self.page.mouse.click)(*self.pointer)
        self.pulse = 8 if double else 4

    def run(self, script: str) -> None:
        self.page.evaluate(script)


def open_app(page) -> None:
    page.goto((ROOT / "ui" / "index.html").as_uri())
    page.wait_for_function("document.querySelectorAll('#medium button').length === 4")


def record(page) -> list[Image.Image]:
    rec = Recorder(page)
    open_app(page)

    rec.caption(1, "Pick the album from your collection and lock it")
    rec.hold(0.8)
    rec.move("#pickBtn", 0.8)
    rec.click()
    rec.hold(0.5)
    for letter in "nine lives":
        page.keyboard.type(letter)
        rec.shoot()
    rec.hold(0.4)
    rec.move("#pickResults .mrow", 0.5, (0.2, 0.5))
    rec.click()
    rec.hold(0.5)
    rec.move("#pickLock", 0.6)
    rec.click()
    rec.hold(1.0)

    rec.caption(2, "Press Start, then double-click track 1 as it starts")
    rec.hold(0.5)
    rec.move("#btnStart", 0.8)
    rec.click()
    rec.hold(0.7)
    rec.move("#tracks .trow", 0.8, (0.14, 0.5))
    rec.hold(0.2)
    rec.click(double=True)
    rec.hold(1.8)

    rec.caption(3, "Let it play. Every track it hears in full is learned", "time-lapse")
    rec.move("#learnCount", 0.7, (0.75, 1.5))
    last = len(TRACKS) - 1
    for i, (_, _, length) in enumerate(TRACKS):
        # The first tracks take longer, so the counter can be read. Then it speeds up.
        count = 12 if i == 0 else 9 if i < 3 else 7
        rec.shoot(count, skip_sec=(seconds(length) - 4) / count)
        rec.run(f"demo.finish({i})")
        if i < last:
            rec.run(f"demo.play({i + 1}, 'follow')")
    rec.caption(3, "Let it play. Every track it hears in full is learned")
    rec.hold(2.0)

    page.clock.fast_forward("26:00:00")
    open_app(page)
    rec.caption(4, "Next time, just press Start")
    rec.hold(0.7)
    rec.move("#btnStart", 0.8)
    rec.click()
    rec.hold(0.8)
    rec.run("demo.log(\"[Learned] Sounds like 'If I Fits' from 'Nine Lives: A Drum & Purr DJ Mix'. Checking once more.\")")
    rec.hold(0.8)
    rec.run("demo.tracklist(); demo.play(4, 'learned', 47)")
    rec.caption(4, "Recognized from any track, without a lock or a click")
    rec.hold(3.2)
    return rec.frames


def save(frames: list[Image.Image], out: Path) -> None:
    """One palette for the whole film, so still parts stay the same. ``optimize`` then leaves them out."""
    picks = frames[:: max(1, len(frames) // 12)][:12]
    sheet = Image.new("RGB", (picks[0].width, picks[0].height * len(picks)))
    for k, pick in enumerate(picks):
        sheet.paste(pick, (0, k * pick.height))
    palette = sheet.quantize(255, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE)
    flat = [f.quantize(palette=palette, dither=Image.Dither.NONE) for f in frames]
    out.parent.mkdir(parents=True, exist_ok=True)
    flat[0].save(out, save_all=True, append_images=flat[1:], duration=FRAME_MS, loop=0, optimize=True, disposal=1)


def main() -> None:
    args = argparse.ArgumentParser(description="Record the learning demo for the README.")
    args.add_argument("--out", type=Path, default=ROOT / "docs" / "learning.gif")
    args.add_argument("--frames", type=Path, help="also save every tenth picture in this folder, to look through")
    opts = args.parse_args()

    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome")
        context = browser.new_context(viewport={"width": WIDTH, "height": HEIGHT}, device_scale_factor=SCALE)
        context.route(re.compile(r"^(?!file:|data:)"), lambda route: route.abort())  # Nothing goes online.
        context.add_init_script(BACKEND.replace("__ALBUM__", json.dumps(ALBUM)))
        page = context.new_page()
        problems: list[str] = []
        page.on("pageerror", lambda e: problems.append(str(e)))
        page.clock.install(time="2026-01-09T20:09:00")
        page.clock.pause_at("2026-01-09T20:09:09")
        frames = record(page)
        browser.close()
    if problems:
        raise SystemExit("The page reported errors:\n" + "\n".join(problems))

    save(frames, opts.out)
    if opts.frames:
        opts.frames.mkdir(parents=True, exist_ok=True)
        for k in range(0, len(frames), 10):
            frames[k].save(opts.frames / f"{k:03}.png")
    size = opts.out.stat().st_size / 1e6
    print(f"{opts.out}: {len(frames)} pictures, {len(frames) * FRAME_MS / 1000:.1f} s, {size:.2f} MB")
    if size > MAX_MB:
        raise SystemExit(f"Larger than {MAX_MB} MB: too slow to load in a README.")


if __name__ == "__main__":
    main()
