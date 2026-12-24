# VinylSpin

![VinylSpin Screenshot](VinylSpinScreenshot.png)

**Built so you never miss a scrobble when spinning records at home.**

VinylSpin listens to your turntable in real time, cross-references your personal Discogs library, flags any record you play that is missing from your collection, updates your Discord Rich Presence (`Artist - Track - Vinyl`), and automatically scrobbles every track to Last.fm and ListenBrainz. Playing a CD or a cassette instead? Pick the format and it works the same way.

---

## Features

### Core Experience
- **Automatic Hands-Free Scrobbling (Last.fm & ListenBrainz):** Listens to your turntable via line-in or microphone, identifies tracks via Shazam (`shazamio`), and submits single scrobbles to Last.fm (`track.scrobble`) and ListenBrainz (`listen_type: single`) without duplicate active rows—backed by a persistent cooldown guard (`SCROBBLE_COOLDOWN_SEC`, default `240s`). Each scrobble also carries the Discogs release context: Last.fm receives the Discogs album artist, and ListenBrainz receives the Discogs release ID, release artist, and release link.
- **Collection Picker & Manual Lock:** Pick any release from your Discogs collection and lock VinylSpin to it. While locked, other releases are refused, so a studio album that shares a track title won't take over. Discord Rich Presence stays up while locked, and Unlock returns to automatic detection.
- **Vinyl, CD, or Cassette:** Tell VinylSpin what you are playing with the format buttons next to Audio Input. The choice sets the Discord label and picks the right copy when you own an album in more than one format. If you only own it in another format, it still scrobbles, without that copy's release ID. CDs are grouped by disc instead of by side. DJ mixes and compilations in your collection are matched by each track's own artist. Last.fm and ListenBrainz have no format label, so scrobbles themselves look the same.
- **Session Log:** Every run writes a text log to `%APPDATA%\VinylSpin\logs`, so you can review a session without copying text from the window.
- **Discogs Collection Sync & Pressing Details:** Connects to your Discogs account and caches your library and tracklists locally (`collection_cache.json`), displaying exact pressing formats (e.g., `2×Vinyl • LP • 45 RPM • Limited Edition`), multi-copy ownership counts, and release cover art.
- **Missing from Collection:** When an album you play isn't in your Discogs collection, VinylSpin adds it to the Missing from Collection list (`missing_from_discogs.json`) and asks before scrobbling it. **Scrobble this album** sends the tracks heard so far at the times you played them, and the rest of the album follows without asking again. A DJ mix or compilation is recognized once two or more of its tracks have been heard, and then counts as one album. The tracklist shown is the closest match VinylSpin finds on Discogs, so no pressing details are attached to the scrobbles. **Ignore** drops it and stops asking about that artist until you close the app.
- **Follow a Locked Album:** For DJ mixes and bootlegs that Shazam does not know: use **Pick from Collection** to lock to the album, then double-click a track as it starts. VinylSpin follows the rest by the track lengths on Discogs and scrobbles each track. Pausing the disc pauses the clock, and double-clicking another track corrects it. Following stops at the end of each side or disc. If Discogs has no lengths for the album, double-click each track as it starts.
- **Discord Rich Presence:** Broadcasts `Listening to <Artist - Track - Vinyl>` (or `CD` / `Cassette`) to your Discord profile complete with pressing details, album hover text, and cover artwork.

### Recognition Safeguards & Under-the-Hood Tuning
- **Record Tracklist by Side (A–D+):** When a record matches your Discogs library, the tracklist is grouped into **Side A / Side B / Side C / Side D** tabs (more for multi-LP sets). The tab follows the side that is spinning, and clicking any track gives a 1-click manual scrobble and Discord RPC update for experimental, bootleg, or instrumental tracks.
- **Local Acoustic Fingerprint Learning:** Extracts a 24-band log-frequency signature (`local_fingerprints.json`) and saves it only from a confirmed detection. If online lookup misses, a mean-centered cosine similarity match is used (threshold `0.80`, with a margin of `0.05` over the second-best track). A learned match still needs two consecutive hits before it confirms.
- **Quiet-Passage Line-In Sensitivity:** Captures configurable audio snippets (`RECORD_SECONDS`) via `sounddevice` with peak normalization and a tuned silence threshold (`SILENCE_RMS_THRESHOLD = 0.0025`, ~`-52.0 dBFS`) that preserves quiet intros, bridges, and dynamic vinyl passages while skipping dead air between sides.
- **Confirmation Rules:** A track that matches your Discogs collection confirms on the first sample. Other candidates need consecutive matching samples (two, or three to leave a locked release), which filters out noisy transitions, surface pops, and sample-heavy interludes. A track that is not in your collection is never scrobbled without your OK, and VinylSpin only asks after consecutive matching samples. A sample with no match is not treated as evidence against a pending candidate while a release is locked, since Shazam often misses bootlegs.

### Feedback & Support
- Have questions, bug reports, or feature ideas? Feel free to DM **`garlicjohansson`** on Discord or open an issue on GitHub.
