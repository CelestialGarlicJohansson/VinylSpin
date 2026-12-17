# VinylSpin UI Design Spec — "Midnight Cobalt"

Beveled, late-90s / early-2000s Winamp-inspired desktop utility. Chunky 1–2px bevels, inset LCD readouts, tight spacing, near-square corners. **Not** flat, rounded, shadow-blurred web UI.

> Assumption: derived from the skin name and brief. Re-check hex values and proportions against the mockup and adjust tokens in `ui/styles.css` only (never hard-code colors in components).

## 1. Layout Proportions

Window is a fixed-chrome stack; only the playlist/library region flexes.

| Region | Size | Notes |
|---|---|---|
| Title bar | 20px fixed | Gradient bar, app name left, min/max/close right |
| Player deck (top) | ~120px fixed | Album art 96x96 left, LCD display center, transport right |
| Seek / volume strip | 24px fixed | Sunken groove tracks, raised thumbs |
| Main body | flex 1 | Split: 30% sidebar / 70% track list |
| Status bar | 20px fixed | Sunken, tabular readouts |

- Outer padding: 4px. Gap between panels: 4px. Inside panels: 8px.
- Album art: square, 2px sunken frame.
- Minimum window: 640x420.

## 2. Beveled Border Hierarchy

Light source is top-left. Highlight on top/left edges, shadow on bottom/right.

1. **Window frame** — outer 2px raised (`bevel-light` / `bevel-dark`) + 1px `bevel-outline` hairline.
2. **Panel** (deck, sidebar, list container) — 1px raised.
3. **Inset well** (LCD, track list, inputs, status bar) — 2px sunken (reverse of raised).
4. **Groove** (separators, seek/volume tracks) — 1px dark + 1px light, side by side.
5. **Button** — 2px raised at rest; reverses to sunken when pressed, with content shifted 1px down/right.

Never use blurred drop shadows. The only glow allowed is the LCD/accent text glow.

## 3. Typography

- **UI:** `Tahoma, Verdana, "Segoe UI", sans-serif`, 11px, 1.2 line-height. Pixel-crisp, no letter-spacing tricks.
- **LCD / readouts:** `"Lucida Console", Consolas, monospace`, 12px (title line 14px), accent color with soft text-shadow glow.
- **Headings / panel labels:** 10px uppercase, bold, 0.5px tracking.
- **Durations & timestamps:** always `font-variant-numeric: tabular-nums` (`.tnum`, `.duration`, `.timestamp`, `<time>`), right-aligned in lists so digits don't jitter while playing.
- Text truncates with ellipsis. Long LCD titles may marquee.

## 4. States

| State | Treatment |
|---|---|
| **Rest** | Raised bevel, `surface` fill, `text` color |
| **Hover** | Fill lightens to `surface-hover`; text brightens; bevel unchanged |
| **Active / pressed** | Bevel inverted (sunken), `surface-active` fill, content offset 1px |
| **Selected row** | `selection-bg` fill with `selection-text`; no bevel |
| **Now-playing row** | Accent text color, bold, small play glyph in the leading column |
| **Focus (keyboard)** | 1px dotted `focus-ring` inset 2px (classic Windows focus rect) |
| **Disabled** | `text-disabled` with a 1px light "etched" text shadow; no hover response |
| **Empty** | Sunken well stays visible; centered `text-dim` message (e.g. "No records loaded"); LCD shows dashes `--:--` and `00:00`; art slot shows a dim vinyl placeholder |

Row stripes: alternate `row-a` / `row-b`, 18px row height.

## 5. Skin Tokens

Skins swap via `data-skin` on `<html>` or the root element. Missing attribute means Midnight Cobalt.

| Token group | Tokens |
|---|---|
| Background | `--bg-0` (window), `--bg-1` (panel), `--bg-2` (well), `--bg-3` (lcd) |
| Surface | `--surface`, `--surface-hover`, `--surface-active` |
| Bevel | `--bevel-light`, `--bevel-mid`, `--bevel-dark`, `--bevel-outline` |
| Text | `--text`, `--text-dim`, `--text-disabled`, `--text-on-accent` |
| Accent | `--accent`, `--accent-strong`, `--accent-glow` |
| LCD | `--lcd-bg`, `--lcd-fg`, `--lcd-fg-dim` |
| Selection | `--selection-bg`, `--selection-text`, `--focus-ring` |
| Rows | `--row-a`, `--row-b` |
| Status | `--ok`, `--warn`, `--danger` |

Non-color tokens (shared by all skins): 4px spacing scale `--space-1..8` (4, 8, 12, 16, 20, 24, 28, 32), border widths `--bw-hair/-1/-2`, radii `--radius-0/-1/-2` (0, 2px, 3px), font stacks and sizes, and layout sizes.

| Skin | `data-skin` | Character |
|---|---|---|
| Midnight Cobalt (default) | *(none)* / `midnight-cobalt` | Deep navy, electric cobalt accent, cyan LCD |
| Classic Slate | `classic-slate` | Cool gray-blue, Winamp 2 default feel, green LCD |
| Dark Olive | `dark-olive` | Olive/khaki, amber LCD |
