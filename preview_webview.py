from pathlib import Path
import webview

html_path = Path(__file__).resolve().parent / "ui" / "index.html"

window = webview.create_window(
    title="VinylSpin",
    url=html_path.as_uri(),
    width=1280,
    height=820,
    min_size=(960, 600),
)

webview.start()