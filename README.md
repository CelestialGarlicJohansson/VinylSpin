# VinylSpin

![VinylSpin Screenshot](VinylSpinScreenshot.png)

**Built so you never miss a scrobble when spinning records at home.**

VinylSpin listens to your turntable in real time, cross-references your personal Discogs library, flags any record you play that is missing from your collection, updates your Discord Rich Presence (`Artist - Track - Vinyl`), and automatically scrobbles every track to Last.fm and ListenBrainz.

---

## Features

### Core Experience
- **Automatic Hands-Free Scrobbling (Last.fm & ListenBrainz):** Listens to your turntable via line-in or microphone, identifies tracks via Shazam (`shazamio`), and submits clean single scrobbles to Last.fm (`track.scrobble`) and ListenBrainz (`listen_type: single`) without duplicate active rows—backed by a persistent cooldown guard (`SCROBBLE_COOLDOWN_SEC`, default `240s`).
- **Discogs Collection Sync & Pressing Details:** Connects to your Discogs account and caches your library and tracklists locally (`collection_cache.json`), displaying exact pressing formats (e.g., `2×Vinyl • LP • 45 RPM • Limited Edition`), multi-copy ownership counts, and release cover art.
- **Missing Records Tracker:** Automatically detects when a record you spin isn't in your Discogs collection and logs it to `missing_from_discogs.json` so you can spot gaps in your catalog.
- **Discord Rich Presence:** Broadcasts `Listening to <Artist - Track - Vinyl>` to your Discord profile complete with pressing details, album hover text, and cover artwork.

### Recognition Safeguards & Under-the-Hood Tuning
- **Record Tracklist by Side (A–D+):** When a record matches your Discogs library, the tracklist is grouped into **Side A / Side B / Side C / Side D** tabs (more for multi-LP sets). The tab follows the side that is spinning, and clicking any track gives a 1-click manual scrobble and Discord RPC update for experimental, bootleg, or instrumental tracks.
- **Local Acoustic Fingerprint Learning:** Automatically extracts a 24-band log-frequency signature (`local_fingerprints.json`) on confirmed spins and falls back to a mean-centered cosine similarity match (threshold `0.80`, with a margin over the second-best track) if online lookup misses.
- **Quiet-Passage Line-In Sensitivity:** Captures configurable audio snippets (`RECORD_SECONDS`) via `sounddevice` with peak normalization and a tuned silence threshold (`SILENCE_RMS_THRESHOLD = 0.0025`, ~`-52.0 dBFS`) that preserves quiet intros, bridges, and dynamic vinyl passages while skipping dead air between sides.
- **2-Hit Artist-Change Guard:** Prevents false artist jumps on noisy transitions or surface pops by requiring a second confirmation sample whenever an uncataloged artist shift occurs.

### Feedback & Support
- Have questions, bug reports, or feature ideas? Feel free to DM **`garlicjohansson`** on Discord or open an issue on GitHub.
