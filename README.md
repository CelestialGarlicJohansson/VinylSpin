# VinylSpin

**Drop the needle, log your plays automatically, and catch the LPs you forgot to add to Discogs.**

If you have a large record collection, you don't want to pull up Discogs every time you spin an album just to check whether a pressing is already cataloged—or manually log every track you listen to. **VinylSpin** listens to your turntable in the background, identifies what's playing, cross-references your Discogs collection, logs your plays, and updates your Discord status automatically.

## Features
- **Automatic Discogs Collection & Gap Checking:** Cross-references every recognized spin against your Discogs collection and release tracklists. If you play a record that isn't in your collection yet, VinylSpin flags it and saves it to a **Missing Records** list so you can catalog it later without interrupting your listening session.
- **Works With Any Setup (Mic or Line-In):** Captures audio from any **USB/desktop microphone** or **direct line-in** from your preamp/receiver—whether you're listening in your living room, at your desk, or through a headphone amp.
- **ListenBrainz & Direct Last.fm Logging:** Automatically logs your plays with timestamps to **ListenBrainz**, **Last.fm** (with a built-in one-click session key setup), or both at once, complete with a duplicate-play cooldown guard.
- **Pressing Details & Track Snapping:** Displays your exact pressing format (e.g., `LP • Limited Edition`, `2×LP`) and snaps recognized songs to your Discogs release's track titles.
- **Live Discord Rich Presence:** Shows the artist, track, and pressing you're spinning right on your Discord profile (`Listening to Artist - Track - Vinyl`).

---

## Quick Start (Windows)

1. **Download & Extract the Entire Folder**
   - Download **`VinylSpin-Windows.zip`** from the [Releases](../../releases/latest) page and extract all files into a folder (for example, `Desktop\VinylSpin`).
   - Keep `VinylSpin.exe` inside the same folder alongside the `_internal` folder.
2. **First-Launch Windows SmartScreen Prompt**
   - Because this app is independently published without a commercial code-signing certificate, Windows Defender SmartScreen may show a warning on first launch. Click **"More info" → "Run anyway"** to launch `VinylSpin` (or run `vinyl_gui.py` directly from Python).
3. **Choose Your Audio Input**
   - Select your **Line-In** or **Microphone** from the dropdown at the top of the window.
4. **Connect Your Accounts (`Settings`)**
   - **Discogs Username & Personal Access Token:** Syncs your collection and tracklists so VinylSpin knows what you own and flags what's missing.
   - **ListenBrainz User Token:** Enables automatic ListenBrainz play logging.
   - **Last.fm API Key, Secret & Session Key (Optional):** Enables direct Last.fm logging alongside ListenBrainz. Click **"Get Last.FM Session Key"** in Settings to authorize in one click.
5. **Discord Rich Presence**
   - Keep Discord open on the same Windows user account (not running as Administrator) so `VinylSpin` connects automatically.

---

Running From Source (Python)
pip install requests sounddevice python-dotenv pypresence scipy shazamio
python vinyl_gui.py

Support the Project
If VinylSpin saves you time tracking and cataloging your record collection, you can support future updates here:

Buy Me a Coffee

Put three backticks on the line right above pip install and three backticks on the line right below python vinyl_gui.py in your GitHub README.md editor, leaving a blank line before ## Support the Project.
