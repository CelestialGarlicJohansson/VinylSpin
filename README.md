# VinylSpin

**Spin your records, log plays automatically, and catch LPs missing from Discogs.**

* If you have a big vinyl collection, you do not want to check Discogs every time you drop the needle just to see if a pressing is cataloged or manually log every track you play.
* **VinylSpin** listens to your turntable in the background, identifies what is spinning, checks your Discogs collection, logs your plays, and updates your Discord status automatically.

## What It Does

* **Catches Missing Discogs Records:** Cross-references every recognized spin against your Discogs collection and release tracklists, saving uncataloged records to a **Missing Records** list so you can add them later without breaking your listening flow.
* **Works With Any Setup (Mic or Line-In):** Captures audio from a USB/desktop microphone (such as a RODE NT-USB) or direct line-in from a preamp, receiver, or headphone amp.
* **ListenBrainz & Direct Last.fm Logging:** Sends play logs with timestamps to **ListenBrainz**, **Last.fm** (with one-click session key setup in Settings), or both, with a duplicate-play cooldown guard.
* **Discogs Pressing Info & Track Snapping:** Shows your pressing format (such as `LP • Limited Edition` or `2×LP`) and snaps recognized tracks to your Discogs release tracklist.
* **Live Discord Rich Presence:** Displays the artist, track, and pressing you are spinning on your Discord profile (`Listening to Artist - Track - Vinyl`).

---

## Quick Start (Windows)

1. **Download & Extract the Full Folder**
   * Download **`VinylSpin-Windows.zip`** from the [Releases](../../releases/latest) page and extract all files into a folder (for example, `Desktop\VinylSpin`).
   * Keep `VinylSpin.exe` in the same folder alongside `_internal`.
2. **First-Launch Windows SmartScreen Prompt**
   * Because this is an independently published, unsigned Windows build, Windows Defender SmartScreen may warn you on first launch; click **More info -> Run anyway** to open `VinylSpin` (or run `vinyl_gui.py` directly from Python).
3. **Pick Your Audio Input**
   * Choose your **Line-In** or **Microphone** from the input dropdown at the top of the window.
4. **Connect Your Accounts (`Settings`)**
   * **Discogs Username & Personal Access Token:** Syncs your collection and tracklists to identify owned pressings and flag missing records.
   * **ListenBrainz User Token:** Enables automatic ListenBrainz play logging.
   * **Last.fm API Key, Secret & Session Key (Optional):** Enables direct Last.fm scrobbling alongside ListenBrainz using the built-in **Get Last.FM Session Key** button.
5. **Discord Rich Presence**
   * Keep Discord open on the same Windows user account (not run as Administrator) so `VinylSpin` connects automatically.

---

## Running From Source (Python)

pip install requests sounddevice python-dotenv pypresence scipy shazamio
python vinyl_gui.py

---

## Support the Project

* If **VinylSpin** saves you time tracking and cataloging your collection, you can support future updates here: **[Buy Me a Coffee](https://buymeacoffee.com/CelestialGarlic)**
