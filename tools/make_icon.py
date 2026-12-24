"""Draw ui/icon.ico from ui/icon.svg (48 px and up) and ui/icon-small.svg (up to 40 px).

Only needed after a change to the drawings. Needs Google Chrome, and: pip install playwright pillow
Usage: python tools/make_icon.py
"""
import io
from pathlib import Path

from PIL import Image
from playwright.sync_api import sync_playwright

UI = Path(__file__).resolve().parent.parent / "ui"
SMALL, LARGE = (16, 20, 24, 32, 40), (48, 64, 128, 256)


def main() -> None:
    images = []
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome")
        page = browser.new_page()
        for name, sizes in (("icon-small.svg", SMALL), ("icon.svg", LARGE)):
            svg = (UI / name).read_text("utf-8")
            for size in sizes:
                page.set_viewport_size({"width": size, "height": size})
                page.set_content(f"<style>body {{ margin: 0 }} svg {{ display: block; width: {size}px; height: {size}px }}</style>{svg}")
                images.append(Image.open(io.BytesIO(page.screenshot(omit_background=True))).convert("RGBA"))
        browser.close()
    # Pillow takes each size from the picture that has it, so nothing is scaled.
    images[-1].save(UI / "icon.ico", sizes=[i.size for i in images], append_images=images[:-1])
    print("ui/icon.ico:", ", ".join(str(i.width) for i in images), "px")


if __name__ == "__main__":
    main()
