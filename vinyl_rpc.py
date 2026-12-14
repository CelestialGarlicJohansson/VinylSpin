import asyncio
import json
import os
import re
import tempfile
import threading
import time
import tkinter as tk
from datetime import datetime, timezone
from pathlib import Path
from tkinter import messagebox, scrolledtext, ttk

import requests
import sounddevice as sd
from dotenv import load_dotenv, set_key
from pypresence import ActivityType, AioPresence
from scipy.io.wavfile import write as write_wav
from shazamio import Shazam

ENV_PATH = Path(".env")
load_dotenv(ENV_PATH)

DISCOGS_USERNAME = os.getenv("DISCOGS_USERNAME", "GarlicJohansson")
DISCOGS_TOKEN = os.getenv("DISCOGS_TOKEN", "")
DISCORD_APP_ID = os.getenv("DISCORD_APP_ID", "1581780939598602252")
LISTENBRAINZ_TOKEN = os.getenv("LISTENBRAINZ_TOKEN", "").strip()

LISTEN_INTERVAL_SEC = int(os.getenv("LISTEN_INTERVAL_SEC", "45"))
RECORD_SECONDS = int(os.getenv("RECORD_SECONDS", "6"))
INACTIVITY_TIMEOUT_SEC = int(os.getenv("INACTIVITY_TIMEOUT_SEC", "1500"))

CACHE_FILE = Path("collection_cache.json")
MISSING_FILE = Path("missing_from_discogs.json")
USER_AGENT = f"VinylDiscordRPC/1.0 +{DISCOGS_USERNAME}"


def normalize(text: str) -> str:
    text = text.lower().strip()
    text = re.sub(r"\(.*?\)|\[.*?\]", "", text)
    text = re.sub(r"[^a-z0-9\s]", "", text)
    return re.sub(r"\s+", " ", text).strip()


def format_pressing_display(raw_format: str) -> str:
    """Strip generic Discogs descriptors so pressing details fit cleanly on Discord."""
    skip_tags = {"Album", "Reissue", "Repress", "Stereo", "Single Sided"}
    clean_parts = [
        p.strip()
        for p in re.split(r"[,•]", raw_format)
        if p.strip() and p.strip() not in skip_tags
    ]
    return " • ".join(clean_parts) or "Vinyl"


def get_input_devices() -> list[tuple[int, str]]:
    devices = sd.query_devices()
    hostapis = sd.query_hostapis()
    result = []
    for idx, dev in enumerate(devices):
        if dev.get("max_input_channels", 0) > 0:
            api_name = hostapis[dev["hostapi"]]["name"]
            label = f"[{idx}] {dev['name']} ({api_name}, {dev['max_input_channels']}ch)"
            result.append((idx, label))
    return result


def sync_discogs_collection(force: bool = False, log_fn=print) -> list[dict]:
    if CACHE_FILE.exists() and not force:
        age_hours = (time.time() - CACHE_FILE.stat().st_mtime) / 3600
        if age_hours < 24:
            with CACHE_FILE.open("r", encoding="utf-8") as f:
                data = json.load(f)
                log_fn(f"[Discogs] Loaded {len(data)} cached releases.")
                return data

    if not DISCOGS_TOKEN:
        log_fn("[Discogs] WARNING: No DISCOGS_TOKEN set in .env.")
        return []

    log_fn(f"[Discogs] Syncing collection for {DISCOGS_USERNAME}...")
    headers = {
        "Authorization": f"Discogs token={DISCOGS_TOKEN}",
        "User-Agent": USER_AGENT,
    }
    url = f"https://api.discogs.com/users/{DISCOGS_USERNAME}/collection/folders/0/releases"
    params = {"page": 1, "per_page": 100}
    releases = []

    while True:
        resp = requests.get(url, headers=headers, params=params, timeout=15)
        resp.raise_for_status()
        payload = resp.json()

        for item in payload.get("releases", []):
            info = item.get("basic_information", {})
            artists = ", ".join(
                re.sub(r"\s*\(\d+\)$", "", a.get("name", ""))
                for a in info.get("artists", [])
            )
            formats_list = []
            for fmt in info.get("formats", []):
                qty = fmt.get("qty", "1")
                name = fmt.get("name", "")
                descs = fmt.get("descriptions", [])
                prefix = f"{qty}×" if str(qty) != "1" else ""
                parts = [f"{prefix}{name}"] + descs
                formats_list.append(", ".join(p for p in parts if p))

            releases.append(
                {
                    "id": info.get("id"),
                    "title": info.get("title", ""),
                    "artist": artists,
                    "norm_title": normalize(info.get("title", "")),
                    "norm_artist": normalize(artists),
                    "year": info.get("year"),
                    "format_str": " • ".join(formats_list) or "Vinyl",
                    "cover_image": info.get("cover_image", ""),
                }
            )

        pagination = payload.get("pagination", {})
        if params["page"] >= pagination.get("pages", 1):
            break
        params["page"] += 1
        time.sleep(1.1)

    with CACHE_FILE.open("w", encoding="utf-8") as f:
        json.dump(releases, f, indent=2, ensure_ascii=False)

    log_fn(f"[Discogs] Cached {len(releases)} releases to {CACHE_FILE}.")
    return releases


def match_collection(artist: str, album: str, collection: list[dict]) -> dict | None:
    if not collection or not album:
        return None

    n_artist = normalize(artist)
    n_album = normalize(album)

    matches = [
        r
        for r in collection
        if (n_artist in r["norm_artist"] or r["norm_artist"] in n_artist)
        and (n_album == r["norm_title"] or n_album in r["norm_title"] or r["norm_title"] in n_album)
    ]

    if matches:
        match = matches[0].copy()
        match["clean_format_str"] = format_pressing_display(match["format_str"])
        if len(matches) > 1:
            match["clean_format_str"] += f" ({len(matches)} copies owned)"
        return match
    return None


def log_missing_record(artist: str, album: str, track: str, log_fn=print) -> None:
    existing = []
    if MISSING_FILE.exists():
        with MISSING_FILE.open("r", encoding="utf-8") as f:
            existing = json.load(f)

    key = f"{normalize(artist)}::{normalize(album or track)}"
    if any(item.get("key") == key for item in existing):
        return

    existing.append(
        {
            "key": key,
            "artist": artist,
            "album": album or "(Unknown Album)",
            "detected_track": track,
            "first_spun": datetime.now(timezone.utc).isoformat(),
        }
    )
    with MISSING_FILE.open("w", encoding="utf-8") as f:
        json.dump(existing, f, indent=2, ensure_ascii=False)

    log_fn(f"[!] NOT IN DISCOGS: '{artist} - {album or track}' logged to {MISSING_FILE}")


def submit_listenbrainz(artist: str, track: str, album: str, log_fn=print) -> None:
    if not LISTENBRAINZ_TOKEN:
        return
    try:
        requests.post(
            "https://api.listenbrainz.org/1/submit-listens",
            headers={"Authorization": f"Token {LISTENBRAINZ_TOKEN}"},
            json={
                "listen_type": "single",
                "payload": [
                    {
                        "listened_at": int(time.time()),
                        "track_metadata": {
                            "artist_name": artist,
                            "track_name": track,
                            "release_name": album,
                        },
                    }
                ],
            },
            timeout=10,
        )
    except Exception as e:
        log_fn(f"[ListenBrainz] Failed: {e}")


def record_audio_snippet(device_index: int | None, seconds: int = 6, sample_rate: int = 44100) -> str:
    recording = sd.rec(
        int(seconds * sample_rate),
        samplerate=sample_rate,
        channels=1,
        dtype="int16",
        device=device_index,
    )
    sd.wait()
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".wav")
    write_wav(tmp.name, sample_rate, recording)
    tmp.close()
    return tmp.name


async def identify_track(shazam: Shazam, wav_path: str) -> dict | None:
    try:
        out = await shazam.recognize(wav_path)
        track = out.get("track")
        if not track:
            return None

        title = track.get("title", "")
        artist = track.get("subtitle", "")
        album = ""
        for section in track.get("sections", []):
            for meta in section.get("metadata", []):
                if meta.get("title", "").lower() == "album":
                    album = meta.get("text", "")
                    break

        cover = track.get("images", {}).get("coverarthq") or track.get("images", {}).get("coverart", "")
        return {"title": title, "artist": artist, "album": album, "cover": cover}
    finally:
        if os.path.exists(wav_path):
            os.remove(wav_path)


async def connect_discord_rpc(app_id: str, log_fn=print) -> AioPresence:
    for pipe_idx in range(10):
        candidate = AioPresence(app_id, pipe=pipe_idx)
        try:
            await candidate.connect()
            log_fn(f"[Discord] Connected to RPC on pipe {pipe_idx} (App ID: {app_id})")
            return candidate
        except PermissionError:
            try:
                if getattr(candidate, "sock_writer", None) is not None:
                    await candidate.close()
            except Exception:
                pass
            continue
        except Exception as e:
            try:
                if getattr(candidate, "sock_writer", None) is not None:
                    await candidate.close()
            except Exception:
                pass
            log_fn(f"[Discord] Pipe {pipe_idx} unavailable ({e})")
            break

    raise RuntimeError(
        "Could not connect to Discord RPC (Access is denied). "
        "Ensure Discord and VS Code/PowerShell run at the same privilege level."
    )


class VinylScrobblerGUI:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("VinylScrobbler — Discogs & Discord RPC")
        self.root.geometry("680x500")
        self.root.minsize(600, 440)

        self.stop_event = threading.Event()
        self.worker_thread: threading.Thread | None = None
        self.collection: list[dict] = []
        self.device_map: dict[str, int] = {}

        self._build_ui()
        self._refresh_devices()
        self._initial_sync()

    def _build_ui(self) -> None:
        pad = {"padx": 12, "pady": 6}

        # Top controls
        top_frame = ttk.Frame(self.root)
        top_frame.pack(fill="x", **pad)

        self.start_btn = ttk.Button(top_frame, text="Start Listening", command=self.start_listening)
        self.start_btn.pack(side="left", padx=(0, 6))

        self.stop_btn = ttk.Button(top_frame, text="Stop", command=self.stop_listening, state="disabled")
        self.stop_btn.pack(side="left", padx=(0, 12))

        self.sync_btn = ttk.Button(top_frame, text="Sync Discogs", command=self.force_sync_discogs)
        self.sync_btn.pack(side="left", padx=(0, 6))

        self.missing_btn = ttk.Button(top_frame, text="Missing Records", command=self.show_missing_records)
        self.missing_btn.pack(side="left")

        self.status_badge = ttk.Label(top_frame, text="Idle", font=("Segoe UI", 10, "bold"))
        self.status_badge.pack(side="right")

        # Audio input selector
        audio_frame = ttk.LabelFrame(self.root, text="Audio Input (Mic / Line-In)")
        audio_frame.pack(fill="x", **pad)

        self.device_combo = ttk.Combobox(audio_frame, state="readonly")
        self.device_combo.pack(side="left", fill="x", expand=True, padx=(8, 6), pady=8)
        self.device_combo.bind("<<ComboboxSelected>>", self._on_device_selected)

        refresh_btn = ttk.Button(audio_frame, text="Refresh", command=self._refresh_devices)
        refresh_btn.pack(side="right", padx=(0, 8), pady=8)

        # Now spinning card
        now_frame = ttk.LabelFrame(self.root, text="Now Spinning")
        now_frame.pack(fill="x", **pad)

        self.track_var = tk.StringVar(value="Nothing detected yet")
        self.pressing_var = tk.StringVar(value="Waiting for audio input...")
        self.discogs_var = tk.StringVar(value=f"Collection: {DISCOGS_USERNAME}")

        ttk.Label(now_frame, textvariable=self.track_var, font=("Segoe UI", 11, "bold")).pack(
            anchor="w", padx=10, pady=(6, 2)
        )
        ttk.Label(now_frame, textvariable=self.pressing_var).pack(anchor="w", padx=10, pady=1)
        ttk.Label(now_frame, textvariable=self.discogs_var).pack(anchor="w", padx=10, pady=(1, 8))

        # Log output
        log_frame = ttk.LabelFrame(self.root, text="Activity Log")
        log_frame.pack(fill="both", expand=True, **pad)

        self.log_box = scrolledtext.ScrolledText(log_frame, height=12, state="disabled", font=("Consolas", 9))
        self.log_box.pack(fill="both", expand=True, padx=8, pady=8)

        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

    def log(self, message: str) -> None:
        def _append():
            ts = datetime.now().strftime("%H:%M:%S")
            self.log_box.configure(state="normal")
            self.log_box.insert("end", f"[{ts}] {message}\n")
            self.log_box.see("end")
            self.log_box.configure(state="disabled")

        self.root.after(0, _append)

    def _refresh_devices(self) -> None:
        self.device_map.clear()
        items = get_input_devices()
        labels = ["Default Input (System)"]
        for idx, label in items:
            self.device_map[label] = idx
            labels.append(label)

        self.device_combo["values"] = labels
        saved_idx = os.getenv("AUDIO_DEVICE_INDEX", "").strip()
        selected = "Default Input (System)"
        if saved_idx.isdigit():
            target = int(saved_idx)
            for label, idx in self.device_map.items():
                if idx == target:
                    selected = label
                    break
        self.device_combo.set(selected)

    def _on_device_selected(self, _event=None) -> None:
        choice = self.device_combo.get()
        idx_str = str(self.device_map[choice]) if choice in self.device_map else ""
        os.environ["AUDIO_DEVICE_INDEX"] = idx_str
        if ENV_PATH.exists():
            set_key(str(ENV_PATH), "AUDIO_DEVICE_INDEX", idx_str)
        self.log(f"[Audio] Selected input: {choice}")

    def _initial_sync(self) -> None:
        def _run():
            try:
                self.collection = sync_discogs_collection(force=False, log_fn=self.log)
                self.root.after(
                    0, lambda: self.discogs_var.set(f"Discogs ({DISCOGS_USERNAME}): {len(self.collection)} releases")
                )
            except Exception as e:
                self.log(f"[Discogs] Sync error: {e}")

        threading.Thread(target=_run, daemon=True).start()

    def force_sync_discogs(self) -> None:
        self.sync_btn.configure(state="disabled")

        def _run():
            try:
                self.collection = sync_discogs_collection(force=True, log_fn=self.log)
                self.root.after(
                    0, lambda: self.discogs_var.set(f"Discogs ({DISCOGS_USERNAME}): {len(self.collection)} releases")
                )
            except Exception as e:
                self.log(f"[Discogs] Force sync failed: {e}")
            finally:
                self.root.after(0, lambda: self.sync_btn.configure(state="normal"))

        threading.Thread(target=_run, daemon=True).start()

    def show_missing_records(self) -> None:
        if not MISSING_FILE.exists():
            messagebox.showinfo("Missing Records", "No uncataloged records logged yet.")
            return
        with MISSING_FILE.open("r", encoding="utf-8") as f:
            data = json.load(f)
        if not data:
            messagebox.showinfo("Missing Records", "No uncataloged records logged yet.")
            return
        lines = [f"• {item.get('artist')} — {item.get('album')} (track: {item.get('detected_track')})" for item in data]
        messagebox.showinfo("Not in Discogs Collection", "\n".join(lines))

    def start_listening(self) -> None:
        if self.worker_thread and self.worker_thread.is_alive():
            return
        self.stop_event.clear()
        self.start_btn.configure(state="disabled")
        self.stop_btn.configure(state="normal")
        self.status_badge.configure(text="Listening")

        choice = self.device_combo.get()
        dev_idx = self.device_map.get(choice)

        self.worker_thread = threading.Thread(
            target=self._run_async_worker,
            args=(dev_idx,),
            daemon=True,
        )
        self.worker_thread.start()

    def stop_listening(self) -> None:
        self.stop_event.set()
        self.stop_btn.configure(state="disabled")
        self.status_badge.configure(text="Stopping...")

    async def _listen_loop(self, dev_idx: int | None) -> None:
        shazam = Shazam()
        rpc = None
        last_track_key = ""
        last_detected_ts = 0.0
        presence_active = False

        try:
            rpc = await connect_discord_rpc(DISCORD_APP_ID, log_fn=self.log)

            while not self.stop_event.is_set():
                self.log("[Audio] Sampling snippet...")
                wav_path = await asyncio.to_thread(
                    record_audio_snippet, dev_idx, RECORD_SECONDS, 44100
                )
                if self.stop_event.is_set():
                    if os.path.exists(wav_path):
                        os.remove(wav_path)
                    break

                detected = await identify_track(shazam, wav_path)
                now = time.time()

                if detected and detected["title"]:
                    track_key = f"{detected['artist']}::{detected['title']}"
                    last_detected_ts = now

                    if track_key != last_track_key:
                        last_track_key = track_key
                        match = match_collection(detected["artist"], detected["album"], self.collection)

                        if match:
                            pressing_info = match["clean_format_str"]
                            art_url = match["cover_image"] or detected["cover"]
                            album_display = match["title"]
                            discogs_status = "In Discogs Collection"
                        else:
                            pressing_info = "Uncataloged Vinyl"
                            art_url = detected["cover"]
                            album_display = detected["album"] or detected["title"]
                            discogs_status = "Not in Discogs (Logged)"
                            log_missing_record(
                                detected["artist"], detected["album"], detected["title"], log_fn=self.log
                            )

                        self.log(f"{detected['artist']} - {detected['title']} | {pressing_info} | {discogs_status}")
                        self.root.after(
                            0,
                            lambda t=f"{detected['title']} — {detected['artist']}",
                            p=pressing_info,
                            d=f"{album_display} • {discogs_status}": (
                                self.track_var.set(t),
                                self.pressing_var.set(p),
                                self.discogs_var.set(d),
                            ),
                        )

                        rpc_kwargs = {
                            "activity_type": ActivityType.LISTENING,
                            "details": f"{detected['title']} — {detected['artist']}"[:128],
                            "state": pressing_info[:128],
                            "large_text": album_display[:128],
                            "start": int(now),
                        }
                        if art_url:
                            rpc_kwargs["large_image"] = art_url

                        await rpc.update(**rpc_kwargs)
                        presence_active = True
                        await asyncio.to_thread(
                            submit_listenbrainz, detected["artist"], detected["title"], album_display, self.log
                        )
                else:
                    if presence_active and (now - last_detected_ts) > INACTIVITY_TIMEOUT_SEC:
                        await rpc.clear()
                        presence_active = False
                        last_track_key = ""
                        self.log("[Discord] Cleared presence due to inactivity.")

                for _ in range(LISTEN_INTERVAL_SEC):
                    if self.stop_event.is_set():
                        break
                    await asyncio.sleep(1)

        except Exception as e:
            self.log(f"[Error] {e}")
        finally:
            if rpc is not None:
                try:
                    if presence_active:
                        await rpc.clear()
                    await rpc.close()
                except Exception:
                    pass
            self.root.after(
                0,
                lambda: (
                    self.start_btn.configure(state="normal"),
                    self.stop_btn.configure(state="disabled"),
                    self.status_badge.configure(text="Idle"),
                ),
            )

    def _run_async_worker(self, dev_idx: int | None) -> None:
        asyncio.run(self._listen_loop(dev_idx))

    def _on_close(self) -> None:
        self.stop_event.set()
        self.root.destroy()


if __name__ == "__main__":
    root = tk.Tk()
    app = VinylScrobblerGUI(root)
    root.mainloop()