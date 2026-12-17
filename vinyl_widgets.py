"""Visual building blocks for VinylSpin's v2 skin (Tkinter canvas only; no recognition logic lives here).

Pillow is optional: when it is installed, album art is loaded and rounded; otherwise a flat placeholder is used.
"""

from __future__ import annotations

import math
import tkinter as tk
from dataclasses import dataclass
from io import BytesIO

try:
    from PIL import Image, ImageDraw, ImageFilter, ImageTk

    PIL_AVAILABLE = True
except Exception:  # Pillow missing or broken: every Pillow feature degrades to a canvas fallback.
    PIL_AVAILABLE = False


@dataclass(frozen=True)
class Skin:
    name: str
    bg: str
    surface: str
    surface_hi: str
    border: str
    text: str
    muted: str
    accent: str
    accent_2: str
    success: str
    warning: str
    danger: str
    log_bg: str
    log_fg: str


SKINS: dict[str, Skin] = {
    "Midnight Cobalt": Skin(
        name="Midnight Cobalt",
        bg="#0B1220",
        surface="#131C2E",
        surface_hi="#1C2940",
        border="#25344F",
        text="#E7EEF9",
        muted="#8A9BB8",
        accent="#F2B45A",
        accent_2="#4FA8FF",
        success="#3DDC84",
        warning="#F2B45A",
        danger="#FF5C6C",
        log_bg="#070B14",
        log_fg="#9FB3D1",
    ),
    "Spotify Green": Skin(
        name="Spotify Green",
        bg="#121212",
        surface="#181818",
        surface_hi="#242424",
        border="#2A2A2A",
        text="#FFFFFF",
        muted="#B3B3B3",
        accent="#1DB954",
        accent_2="#1ED760",
        success="#1DB954",
        warning="#FFB020",
        danger="#E22134",
        log_bg="#0E0E0E",
        log_fg="#B3B3B3",
    ),
}
DEFAULT_SKIN = "Midnight Cobalt"


def hex_to_rgb(color: str) -> tuple[int, int, int]:
    c = color.lstrip("#")
    return int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)


def mix_colors(a: str, b: str, t: float) -> str:
    """Linear blend of two hex colours; t=0 gives a, t=1 gives b."""
    t = max(0.0, min(1.0, t))
    ar, ag, ab = hex_to_rgb(a)
    br, bg, bb = hex_to_rgb(b)
    return "#{:02X}{:02X}{:02X}".format(
        round(ar + (br - ar) * t),
        round(ag + (bg - ag) * t),
        round(ab + (bb - ab) * t),
    )


def rounded_rect_points(x1: float, y1: float, x2: float, y2: float, r: float) -> list[float]:
    """Point list for a rounded rectangle; draw with a canvas polygon and smooth=True."""
    r = max(0.0, min(r, (x2 - x1) / 2, (y2 - y1) / 2))
    return [
        x1 + r, y1,
        x2 - r, y1,
        x2, y1,
        x2, y1 + r,
        x2, y2 - r,
        x2, y2,
        x2 - r, y2,
        x1 + r, y2,
        x1, y2,
        x1, y2 - r,
        x1, y1 + r,
        x1, y1,
    ]


def load_art_photo(data: bytes | None, size: int, fallback_color: str, radius: int = 14):
    """Tk image of rounded album art. Returns None when Pillow is not installed (caller shows a placeholder)."""
    if not PIL_AVAILABLE:
        return None
    img = None
    if data:
        try:
            img = Image.open(BytesIO(data)).convert("RGB")
        except Exception:
            img = None
    if img is None:
        img = Image.new("RGB", (size, size), hex_to_rgb(fallback_color))
    img = img.resize((size, size), Image.LANCZOS)
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, size - 1, size - 1), radius=radius, fill=255)
    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    out.paste(img, (0, 0), mask)
    return ImageTk.PhotoImage(out)


def render_vinyl_image(size: int, skin: Skin):
    """Shaded PIL image of a record: radial sheen, groove rings, and an accent label. None without Pillow."""
    if not PIL_AVAILABLE:
        return None
    ss = 3  # supersample, then shrink for smooth edges
    n = size * ss
    cx = cy = n / 2
    r = n * 0.48
    img = Image.new("RGBA", (n, n), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill="#0B0B0D")

    # Groove rings, alternating two near-black tones.
    steps = int((0.98 - 0.36) / 0.0095)
    for i in range(steps + 1):
        rr = r * (0.98 - i * 0.0095)
        shade = 30 if i % 2 else 22
        draw.ellipse((cx - rr, cy - rr, cx + rr, cy + rr), outline=(shade, shade, shade + 5, 255), width=1)

    # Two soft opposing sheen wedges tinted by the skin, blurred and clipped to the disc.
    sheen = Image.new("RGBA", (n, n), (0, 0, 0, 0))
    sdraw = ImageDraw.Draw(sheen)
    sheen_color = hex_to_rgb(skin.accent_2) + (70,)
    box = (cx - r, cy - r, cx + r, cy + r)
    sdraw.pieslice(box, start=-65, end=-30, fill=sheen_color)
    sdraw.pieslice(box, start=115, end=150, fill=sheen_color)
    sheen = sheen.filter(ImageFilter.GaussianBlur(radius=n * 0.02))
    img = Image.alpha_composite(img, sheen)
    mask = Image.new("L", (n, n), 0)
    ImageDraw.Draw(mask).ellipse((cx - r, cy - r, cx + r, cy + r), fill=255)
    img.putalpha(mask)

    # Accent label and spindle hole, drawn last so the label is the pure accent colour.
    draw = ImageDraw.Draw(img)
    lr = r * 0.4
    draw.ellipse((cx - lr, cy - lr, cx + lr, cy + lr), fill=hex_to_rgb(skin.accent) + (255,))
    inner = lr * 0.86
    draw.ellipse(
        (cx - inner, cy - inner, cx + inner, cy + inner),
        outline=hex_to_rgb(mix_colors(skin.accent, "#000000", 0.25)) + (255,),
        width=max(1, int(n * 0.004)),
    )
    hole = r * 0.05
    draw.ellipse((cx - hole, cy - hole, cx + hole, cy + hole), fill=(40, 40, 46, 255))
    return img.resize((size, size), Image.LANCZOS)


class SpinningVinyl(tk.Canvas):
    """A vinyl record that turns while `set_spinning(True)`, with a tonearm that swings onto the record.

    With Pillow the record is a shaded image rotated each frame; without it, a simple canvas drawing is used.
    """

    FRAME_MS = 40

    def __init__(self, master, size: int, skin: Skin) -> None:
        super().__init__(master, width=size, height=size, highlightthickness=0, bd=0, bg=skin.surface)
        self.size = size
        self.skin = skin
        self.spinning = False
        self._angle = 0.0
        self._arm = 0.0
        self._after_id = None
        self._base_img = None
        self._photo = None
        self._needs_draw = True
        self._rebuild_base()
        self._tick()

    def _rebuild_base(self) -> None:
        self._base_img = render_vinyl_image(self.size, self.skin)

    def set_skin(self, skin: Skin) -> None:
        self.skin = skin
        self.configure(bg=skin.surface)
        self._rebuild_base()
        self._needs_draw = True

    def set_spinning(self, on: bool) -> None:
        self.spinning = on

    def _draw_tonearm(self, cx: float, cy: float, r: float) -> None:
        s = self.size
        px, py = s * 0.9, s * 0.1  # pivot
        tgt_x, tgt_y = cx + r * 0.5, cy - r * 0.32  # needle point on the record
        length = math.hypot(tgt_x - px, tgt_y - py)
        a_tgt = math.atan2(tgt_y - py, tgt_x - px)
        a_rest = a_tgt - math.radians(45)  # swung out past the record edge
        a = a_rest + (a_tgt - a_rest) * self._arm
        ax, ay = px + length * math.cos(a), py + length * math.sin(a)
        self.create_line(px, py, ax, ay, fill=self.skin.muted, width=max(2, int(s * 0.03)), capstyle="round")
        pr = s * 0.045
        self.create_oval(px - pr, py - pr, px + pr, py + pr, fill=self.skin.muted, outline="")
        hr = s * 0.02
        self.create_oval(ax - hr, ay - hr, ax + hr, ay + hr, fill=self.skin.text, outline="")

    def _draw(self) -> None:
        self.delete("all")
        s = self.size
        cx = cy = s / 2
        r = s * 0.46
        if self._base_img is not None:
            rotated = self._base_img.rotate(self._angle, resample=Image.BICUBIC)
            self._photo = ImageTk.PhotoImage(rotated)
            self.create_image(cx, cy, image=self._photo)
        else:
            self.create_oval(cx - r, cy - r, cx + r, cy + r, fill="#0A0A0A", outline=self.skin.border, width=2)
            for i in range(1, 7):
                rr = r * (0.94 - i * 0.12)
                self.create_oval(
                    cx - rr, cy - rr, cx + rr, cy + rr, outline="#1C1C1C" if i % 2 else "#141414", width=1
                )
            for k in range(2):  # rotating glint so motion is visible without Pillow
                a = math.radians(self._angle + k * 180)
                self.create_line(
                    cx + r * 0.25 * math.cos(a),
                    cy + r * 0.25 * math.sin(a),
                    cx + r * 0.9 * math.cos(a),
                    cy + r * 0.9 * math.sin(a),
                    fill=mix_colors(self.skin.surface, self.skin.accent_2, 0.35),
                    width=2,
                    capstyle="round",
                )
            lr = r * 0.4
            self.create_oval(cx - lr, cy - lr, cx + lr, cy + lr, fill=self.skin.accent, outline="")
            hr = max(2, int(r * 0.05))
            self.create_oval(cx - hr, cy - hr, cx + hr, cy + hr, fill=self.skin.surface, outline="")
        self._draw_tonearm(cx, cy, r)

    def _tick(self) -> None:
        target = 1.0 if self.spinning else 0.0
        moved = abs(target - self._arm) > 0.005
        if moved:
            self._arm += (target - self._arm) * 0.25
        else:
            self._arm = target
        if self.spinning:
            self._angle = (self._angle + 6.0) % 360
        if self.spinning or moved or self._needs_draw:
            self._needs_draw = False
            self._draw()
        self._after_id = self.after(self.FRAME_MS, self._tick)

    def destroy(self) -> None:
        if self._after_id is not None:
            self.after_cancel(self._after_id)
            self._after_id = None
        super().destroy()


class WaveformMeter(tk.Canvas):
    """Scrolling bar meter fed by the audio RMS level in dB (call push_level_db from the UI thread)."""

    BARS = 64
    FRAME_MS = 50

    def __init__(self, master, skin: Skin, height: int = 64) -> None:
        super().__init__(master, height=height, highlightthickness=0, bd=0, bg=skin.surface)
        self.skin = skin
        self._levels = [0.0] * self.BARS
        self._active = False
        self._after_id = None
        self._tick()

    def set_skin(self, skin: Skin) -> None:
        self.skin = skin
        self.configure(bg=skin.surface)

    def push_level_db(self, rms_db: float) -> None:
        norm = max(0.0, min(1.0, (rms_db + 60.0) / 60.0))
        self._levels = self._levels[1:] + [norm]

    def set_active(self, on: bool) -> None:
        self._active = on

    def _tick(self) -> None:
        self.delete("all")
        w = max(1.0, self.winfo_width())
        h = max(1.0, self.winfo_height())
        slot = w / self.BARS
        mid = h / 2
        if not self._active:  # decay to a flat idle line when not listening
            self._levels = [lv * 0.85 for lv in self._levels]
        for i, level in enumerate(self._levels):
            amp = max(1.0, level * h * 0.46)
            x = i * slot
            if self._active:
                color = mix_colors(self.skin.accent_2, self.skin.accent, i / self.BARS)
                color = mix_colors(self.skin.surface, color, 0.2 + 0.8 * min(1.0, level * 2.0))
            else:
                color = mix_colors(self.skin.surface, self.skin.border, 0.6)
            self.create_rectangle(x + slot * 0.2, mid - amp, x + slot * 0.8, mid + amp, fill=color, outline="")
        self._after_id = self.after(self.FRAME_MS, self._tick)

    def destroy(self) -> None:
        if self._after_id is not None:
            self.after_cancel(self._after_id)
            self._after_id = None
        super().destroy()


class PillBadge(tk.Canvas):
    """Rounded status pill, e.g. 'Last.fm: Scrobbling'. tone: success | warning | danger | accent | muted."""

    def __init__(self, master, text: str, skin: Skin, tone: str = "muted") -> None:
        super().__init__(master, height=26, highlightthickness=0, bd=0, bg=skin.surface)
        self.skin = skin
        self.text = text
        self.tone = tone
        self._redraw()

    def set_skin(self, skin: Skin) -> None:
        self.skin = skin
        self._redraw()

    def set_state(self, text: str, tone: str) -> None:
        self.text = text
        self.tone = tone
        self._redraw()

    def _redraw(self) -> None:
        s = self.skin
        color = {"success": s.success, "warning": s.warning, "danger": s.danger, "accent": s.accent}.get(
            self.tone, s.muted
        )
        width = max(64, len(self.text) * 7 + 24)
        self.configure(width=width, bg=s.surface)
        self.delete("all")
        self.create_polygon(
            rounded_rect_points(1, 1, width - 1, 25, 12),
            smooth=True,
            fill=mix_colors(s.surface, color, 0.16),
            outline=mix_colors(s.surface, color, 0.55),
        )
        self.create_text(width / 2, 13, text=self.text, fill=color, font=("Segoe UI", 9, "bold"))


class GlowButton(tk.Canvas):
    """Rounded button that behaves like ttk.Button: `command` runs on click; set_state(False) disables it."""

    def __init__(
        self, master, text: str, command, skin: Skin, *, tone: str = "surface", width: int = 120, height: int = 34
    ) -> None:
        super().__init__(master, width=width, height=height, highlightthickness=0, bd=0, bg=skin.surface)
        self.text = text
        self.command = command
        self.skin = skin
        self.tone = tone
        self.enabled = True
        self._hover = False
        self.bind("<Enter>", lambda _e: self._set_hover(True))
        self.bind("<Leave>", lambda _e: self._set_hover(False))
        self.bind("<ButtonRelease-1>", lambda _e: self._click())
        self._redraw()

    def _set_hover(self, on: bool) -> None:
        self._hover = on
        self._redraw()

    def _click(self) -> None:
        if self.enabled and self.command:
            self.command()

    def set_state(self, enabled: bool) -> None:
        self.enabled = enabled
        self._redraw()

    def set_text(self, text: str) -> None:
        self.text = text
        self._redraw()

    def set_skin(self, skin: Skin) -> None:
        self.skin = skin
        self._redraw()

    def _redraw(self) -> None:
        s = self.skin
        self.delete("all")
        w = int(self.cget("width"))
        h = int(self.cget("height"))
        if not self.enabled:
            fill, fg, edge = s.surface_hi, s.muted, s.border
        elif self.tone == "primary":
            fill = s.accent_2 if self._hover else s.accent
            fg, edge = "#0A0A0A", fill
        elif self.tone == "danger":
            fill = mix_colors(s.danger, "#FFFFFF", 0.15) if self._hover else s.danger
            fg, edge = "#FFFFFF", fill
        else:
            fill = s.surface_hi if self._hover else s.surface
            fg, edge = s.text, s.border
        self.configure(bg=s.surface, cursor="hand2" if self.enabled else "arrow")
        self.create_polygon(rounded_rect_points(1, 1, w - 1, h - 1, 10), smooth=True, fill=fill, outline=edge)
        self.create_text(w / 2, h / 2, text=self.text, fill=fg, font=("Segoe UI", 9, "bold"))
