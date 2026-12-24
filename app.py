"""VinylSpin desktop app: the ``ui/`` pywebview front end on top of the headless engine."""
from __future__ import annotations

import ctypes
import sys
from pathlib import Path

import webview

from vinyl_api import VinylApi


def ui_dir() -> Path:
    """``ui/`` next to this file, or inside the PyInstaller bundle when frozen."""
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    return base / "ui"


def _dark_titlebar(window) -> None:
    """Switch the native Windows title bar to dark mode (no-op on non-Windows)."""
    if sys.platform != "win32":
        return
    try:
        hwnd = window.native.Handle.ToInt32()
        dark = ctypes.c_int(1)  # DWMWA_USE_IMMERSIVE_DARK_MODE (Windows 10 2004+)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(dark), ctypes.sizeof(dark))
    except Exception:
        pass  # Never let a title bar tweak crash the app


def _own_taskbar_icon() -> None:
    """Run from source, Windows shows Python's logo in the taskbar unless the program has its own ID."""
    if sys.platform != "win32" or getattr(sys, "frozen", False):
        return
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("CelestialGarlicJohansson.VinylSpin")
    except Exception:
        pass  # Only cosmetic


def main() -> None:
    _own_taskbar_icon()
    api = VinylApi()
    window = webview.create_window(
        title="VinylSpin",
        url=(ui_dir() / "index.html").as_uri(),
        js_api=api,
        width=1280,
        height=820,
        min_size=(960, 600),
    )
    api._attach(window)
    window.events.shown += lambda: _dark_titlebar(window)
    webview.start(icon=str(ui_dir() / "icon.ico"))


if __name__ == "__main__":
    main()
