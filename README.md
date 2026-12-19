# VinylSpin

![VinylSpin Screenshot](VinylSpinScreenshot.png)

**Built so you never miss a scrobble when spinning records at home.**

VinylSpin listens to your turntable in real time, cross-references your personal Discogs library, flags any record you play that is missing from your collection, updates your Discord Rich Presence (`Artist - Track - Vinyl`), and automatically scrobbles every track to Last.fm and ListenBrainz.

---

## Features

### Core Experience
- **Automatic Hands-Free Scrobbling (Last.fm & ListenBrainz):** Listens to your turntable via line-in or microphone, identifies tracks via Shazam (`shazamio`), and submits single scrobbles to Last.fm (`track.scrobble`) and ListenBrainz (`listen_type: single`) without duplicate active rows—backed by a persistent cooldown guard (`SCROBBLE_COOLDOWN_SEC`, default `240s`). Each scrobble also carries the Discogs release context: Last.fm receives the Discogs album artist, and ListenBrainz receives the Discogs release ID, release artist, and release link.
- **Collection Picker & Manual Lock:** Pick any release from your Discogs collection and lock VinylSpin to it. While locked, other releases are refused, so a studio album that shares a track title won't take over. Discord Rich Presence stays up while locked, and Unlock returns to automatic detection.
- **Session Log:** Every run writes a text log to `%APPDATA%\VinylSpin\logs`, so you can review a session without copying text from the window.
- **Discogs Collection Sync & Pressing Details:** Connects to your Discogs account and caches your library and tracklists locally (`collection_cache.json`), displaying exact pressing formats (e.g., `2×Vinyl • LP • 45 RPM • Limited Edition`), multi-copy ownership counts, and release cover art.
- **Missing Records Tracker:** Automatically detects when a record you spin isn't in your Discogs collection and logs it to `missing_from_discogs.json` so you can spot gaps in your catalog.
- **Discord Rich Presence:** Broadcasts `Listening to <Artist - Track - Vinyl>` to your Discord profile complete with pressing details, album hover text, and cover artwork.

### Recognition Safeguards & Under-the-Hood Tuning
- **Record Tracklist by Side (A–D+):** When a record matches your Discogs library, the tracklist is grouped into **Side A / Side B / Side C / Side D** tabs (more for multi-LP sets). The tab follows the side that is spinning, and clicking any track gives a 1-click manual scrobble and Discord RPC update for experimental, bootleg, or instrumental tracks.
- **Local Acoustic Fingerprint Learning:** Extracts a 24-band log-frequency signature (`local_fingerprints.json`) and saves it only from a confirmed detection. If online lookup misses, a mean-centered cosine similarity match is used (threshold `0.80`, with a margin of `0.05` over the second-best track). A learned match still needs two consecutive hits before it confirms.
- **Quiet-Passage Line-In Sensitivity:** Captures configurable audio snippets (`RECORD_SECONDS`) via `sounddevice` with peak normalization and a tuned silence threshold (`SILENCE_RMS_THRESHOLD = 0.0025`, ~`-52.0 dBFS`) that preserves quiet intros, bridges, and dynamic vinyl passages while skipping dead air between sides.
- **Confirmation Rules:** A track that matches your Discogs collection confirms on the first sample. Other candidates need consecutive matching samples (two, or three to leave a locked release), which filters out noisy transitions, surface pops, and sample-heavy interludes. A sample with no match is not treated as evidence against a pending candidate while a release is locked, since Shazam often misses bootlegs.

### Feedback & Support
- Have questions, bug reports, or feature ideas? Feel free to DM **`garlicjohansson`** on Discord or open an issue on GitHub.
