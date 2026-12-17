"""VinylSpin desktop app: the ``ui/`` pywebview front end on top of the headless engine."""
from __future__ import annotations

import sys
from pathlib import Path

import webview

from vinyl_api import VinylApi


def ui_dir() -> Path:
    """``ui/`` next to this file, or inside the PyInstaller bundle when frozen."""
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    return base / "ui"


def main() -> None:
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
    webview.start()


if __name__ == "__main__":
    main()
