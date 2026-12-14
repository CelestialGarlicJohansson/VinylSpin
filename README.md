# VinylSpin

**Automated vinyl spin recognition, Discogs collection matcher, Last.fm & ListenBrainz scrobbler, and Discord Rich Presence desktop app for Windows.**

VinylSpin listens to your turntable's audio via line-in or microphone, identifies the track playing, cross-references your personal Discogs collection (with pressing details and cover art), updates your Discord status (`Artist - Track - Vinyl`), and scrobbles cleanly to Last.fm and ListenBrainz.

---

## Features

- **Line-In & Microphone Audio Recognition:** Captures configurable audio snippets (`RECORD_SECONDS`) via `sounddevice`, peak-normalizes the signal, and identifies tracks through Shazam (`shazamio`).
- **Quiet-Passage Line-In Sensitivity:** Tuned silence threshold (`SILENCE_RMS_THRESHOLD = 0.0025`, ~`-52.0 dBFS`) preserves quiet intros, bridges, and dynamic vinyl passages while skipping dead air between sides.
- **2-Hit Artist-Change Guard:** Prevents false artist jumps on noisy transitions by requiring a second confirmation sample when an uncataloged artist shift occurs.
- **Discogs Collection Sync & Pressing Details:** Caches your Discogs collection and tracklists locally (`collection_cache.json`), displaying exact pressing formats (e.g., `2×Vinyl • LP • 45 RPM • Limited Edition`), multi-copy ownership counts, and release cover art.
- **Collapsible LP Tracklist Rescue (Side A–D+):** When a record matches your Discogs library, a compact **Show LP Tracklist** toggle reveals buttons grouped by **Side A / Side B / Side C / Side D** (and beyond for multi-LP sets) for 1-click manual scrobbling and Discord RPC updates on experimental or instrumental tracks.
- **Local Acoustic Fingerprint Learning:** Automatically extracts a 24-band log-frequency signature (`local_fingerprints.json`) on confirmed spins and falls back to cosine similarity matching (`>= 0.92`) if online lookup misses.
- **Clean Single-Scrobble Delivery & Cooldown Guard:** Submits single scrobbles to Last.fm (`track.scrobble`) and ListenBrainz (`listen_type: single`) without duplicate active rows, backed by a persistent cooldown timer (`SCROBBLE_COOLDOWN_SEC`, default `240s`).
- **Missing Records Tracker:** Automatically logs recognized records that aren't in your Discogs collection (`missing_from_discogs.json`) so you can spot gaps in your catalog.
- **Discord Rich Presence:** Displays `Listening to <Artist - Track - Vinyl>` with pressing details, album hover text, and cover artwork.

---

## Installation & Running from Source

### Prerequisites
- Windows 10 / 11
- Python 3.11+
- A line-in USB audio interface (e.g., Behringer UCA202 connected to your amplifier's `REC OUT` / `LINE OUT`) or microphone input

### Setup
1. Clone the repository and enter the project folder:
   ```powershell
   git clone [https://github.com/CelestialGarlicJohansson/VinylSpin.git](https://github.com/CelestialGarlicJohansson/VinylSpin.git)
   cd VinylSpin