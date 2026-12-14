# VinylScrobbler

**Spin your records, scrobble automatically, and find out which LPs you forgot to add to Discogs.**

If you have a large vinyl collection, you don't want to pull up Discogs every time you drop the needle just to check whether a pressing is already cataloged—or manually log every track you play. **VinylScrobbler** listens to your turntable in the background, identifies what's spinning, cross-references your Discogs collection, logs your plays, and updates your Discord status automatically.

## What It Does
- **Catches Uncataloged Records Automatically:** Cross-references every recognized spin against your Discogs collection and tracklists. If you play a record that isn't in your collection yet, it flags it and saves it to a **Missing Records** list so you can catalog it later without interrupting your listening session.
- **Scrobbles Anywhere You Spin:** Works with any **USB/desktop microphone** or **direct line-in** from your preamp/receiver—whether you're listening in your living room, at your desk, or through a headphone amp.
- **ListenBrainz & Direct Last.fm Support:** Logs your vinyl plays with timestamps to **ListenBrainz**, **Last.fm** (via built-in one-click session key setup), or both at the same time, complete with a duplicate-scrobble cooldown guard.
- **Discogs Pressing Details & Track Snapping:** Displays your exact pressing format (e.g., `LP • Limited Edition`, `2×LP`) and snaps recognized songs to your Discogs release's track titles.
- **Live Discord Rich Presence:** Shows what record and pressing you're currently spinning right on your Discord profile (`Listening to Artist - Track - Vinyl`).

---

## Quick Start (Windows)

1. **Download & Extract the Entire Folder**
   - Grab **`VinylScrobbler-Windows.zip`** from the [Releases](../../releases/latest) page and extract all files into a folder (for example, `Desktop\VinylScrobbler`).
   - Keep `VinylScrobbler.exe` inside the same folder alongside the `_internal` folder.
2. **First-Launch Windows SmartScreen Prompt**
   - Because this app is independently published without a commercial code-signing certificate, Windows Defender SmartScreen may show a warning on first launch. Click **"More info" → "Run anyway"** to start `VinylScrobbler` (or run `vinyl_gui.py` directly from Python).
3. **Select Your Audio Input**
   - Pick your **Line-In** or **Microphone** from the dropdown at the top of the app.
4. **Connect Your Accounts (`Settings`)**
   - **Discogs Username & Personal Access Token:** Syncs your collection and tracklists so the app knows what you own and flags what's missing.
   - **ListenBrainz User Token:** Enables automatic ListenBrainz scrobbling.
   - **Last.fm API Key, Secret & Session Key (Optional):** Enables direct Last.fm scrobbling alongside ListenBrainz. Use the built-in **"Get Last.FM Session Key"** button in Settings to authorize in one click.
5. **Discord Rich Presence**
   - Keep Discord open on the same Windows user account (not running as Administrator) so `VinylScrobbler` connects automatically.

---

## Support the Project
If `VinylScrobbler` saves you time cataloging and scrobbling your collection, you can support future updates here:  
**[Buy Me a Coffee](https://buymeacoffee.com/CelestialGarlic)**
