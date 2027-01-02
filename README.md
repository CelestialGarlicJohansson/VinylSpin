# VinylSpin

![VinylSpin Screenshot](VinylSpinScreenshot.png)

**Built so you never miss a scrobble when spinning records at home.**

VinylSpin listens to your turntable in real time, cross-references your personal Discogs library, flags any record you play that is missing from your collection, updates your Discord Rich Presence (`Artist - Track - Vinyl`), and automatically scrobbles every track to Last.fm and ListenBrainz. Playing a CD or a cassette instead? Pick the format and it works the same way. It also plays and scrobbles the music files on your PC.

**Just press Start.** Put on a record, CD, or tape, choose the format, and press **Start**. VinylSpin finds the album and scrobbles every track by itself. For the occasional bootleg, live recording, or DJ mix it does not know, see [How Learned Albums Work](#how-learned-albums-work).

---

## Get Started

VinylSpin is free and runs on Windows 10 and 11.

1. **Download** the zip from the [latest release](https://github.com/CelestialGarlicJohansson/VinylSpin/releases/latest), extract it and run `VinylSpin.exe`. If Windows shows a warning, click **More info**, then **Run anyway**. It appears because the app isn't code-signed.
2. **Connect your turntable** to the PC, through line-in or USB. A microphone works too.
3. **Open Settings and add ListenBrainz, Last.fm or both.** [ListenBrainz](https://listenbrainz.org/) is free and only needs a token. Last.fm needs your own API key (see [Using Last.fm](#using-lastfm)).
4. **Add your Discogs account** if you keep your collection there. Without it, VinylSpin shows no tracklist and asks before it scrobbles a new artist.
5. **Press Start** and play a record.

### Using Last.fm

You need your own Last.fm API key. If you already have one, it still works without Pro. A new one takes [Last.fm Pro](https://www.last.fm/pro) for one month ($4.99). You can cancel Pro once you have the key: Last.fm says it [keeps working for scrobbling](https://support.last.fm/t/api-update-pro-will-not-be-required-to-use-scrobbling-methods/121188).

1. [Create an API key](https://www.last.fm/api/account/create) and copy the secret right away. Last.fm shows it only once.
2. In VinylSpin's Settings, enter your Last.fm username, API key and API secret.
3. Click **Get Last.FM Session Key** and approve access in your browser. Back in VinylSpin, click **I've approved it — fetch key**.
4. Click **Save Settings**.

---

## Features

### Core Experience
- **Automatic Hands-Free Scrobbling (Last.fm & ListenBrainz):** Listens to your turntable via line-in or microphone, identifies tracks via Shazam (`shazamio`), and submits single scrobbles to Last.fm (`track.scrobble`) and ListenBrainz (`listen_type: single`) without duplicate active rows—backed by a persistent cooldown guard (`SCROBBLE_COOLDOWN_SEC`, default `240s`). Each scrobble also carries the Discogs release context: Last.fm receives the Discogs album artist, and ListenBrainz receives the Discogs release ID, release artist, and release link.
- **Collection Picker & Manual Lock:** Pick any release from your Discogs collection and lock VinylSpin to it. While locked, other releases are refused, so a studio album that shares a track title won't take over. Discord Rich Presence stays up while locked, and Unlock returns to automatic detection.
- **Vinyl, CD, or Cassette:** Tell VinylSpin what you are playing with the format buttons under the album art. The choice sets the Discord label and picks the right copy when you own an album in more than one format. If you only own it in another format, it still scrobbles, without that copy's release ID. CDs are grouped by disc instead of by side. DJ mixes and compilations in your collection are matched by each track's own artist. Last.fm and ListenBrainz have no format label, so scrobbles themselves look the same.
- **Play Music Files:** Choose **Files** under the album art, then open an album folder, such as a Bandcamp download, or drop it on the window. VinylSpin plays it and reads artist, album, track numbers, and cover from the files, so nothing has to be recognized. A track is scrobbled once you have heard half of it or 4 minutes, whichever comes first. Skipping ahead does not count as listening, and tracks of 30 seconds or less are not scrobbled. It plays FLAC, MP3, AAC (`.m4a`), OGG, Opus, and WAV, but not AIFF, Apple Lossless, or WMA. Extract zip files first.
- **Live BPM:** The speed of the music is shown above the sound wave, about 10 to 15 seconds after a steady beat begins. It is the speed as it plays, so it follows the pitch fader. The same beat can often be counted as 87 or 174 BPM: click the number to switch, and VinylSpin remembers your choice. Music without a steady beat shows no number.
- **Set List:** Click **Set List** above the tracklist for a text file of everything you played in this session, with the time and BPM of each track. It is made for a night of DJing, and easy to send or post. A new list begins when you open VinylSpin, or after four hours without a track. Records that are not in your Discogs collection are added once you click **Scrobble this album**. For earlier sessions, open **Settings**, click **Open Data Folder**, and look in `setlists`.
- **Mini Player:** Make the window low, and VinylSpin shows only what is spinning and what comes next. Make it taller, and the tracklist is back.
- **Session Log:** Every run writes a text log to `%APPDATA%\VinylSpin\logs`, so you can review a session without copying text from the window.
- **Discogs Collection Sync & Pressing Details:** Connects to your Discogs account and caches your library and tracklists locally (`collection_cache.json`), displaying exact pressing formats (e.g., `2×Vinyl • LP • 45 RPM • Limited Edition`), multi-copy ownership counts, and release cover art.
- **Missing from Collection:** When an album you play isn't in your Discogs collection, VinylSpin adds it to the Missing from Collection list (`missing_from_discogs.json`) and asks before scrobbling it. **Scrobble this album** sends the tracks heard so far at the times you played them, and the rest of the album follows without asking again. A DJ mix or compilation is recognized once two or more of its tracks have been heard, and then counts as one album. The tracklist shown is the closest match VinylSpin finds on Discogs, so no pressing details are attached to the scrobbles. **Ignore** drops it and stops asking about that artist until you close the app.
- **Follow a Locked Album:** For DJ mixes and bootlegs that Shazam does not know: use **Pick from Collection** to lock to the album, then double-click a track as it starts. VinylSpin follows the rest by the track lengths on Discogs and scrobbles each track. Pausing the disc pauses the clock, and double-clicking another track corrects it. On a mix, the previous track can play on under the next one; that does not move the clock. Following stops at the end of each side or disc. When the album has played to its end, the lock ends too, so a CD changer can go straight on to the next disc. If Discogs has no lengths for the album, double-click each track as it starts; you only need to do that the first time (see [How Learned Albums Work](#how-learned-albums-work)).
- **Discord Rich Presence:** Broadcasts `Listening to <Artist - Track - Vinyl>` (or `CD` / `Cassette`) to your Discord profile complete with pressing details, album hover text, and cover artwork. Music files show their type, such as `FLAC`, and have a cover on Discord only if the album is in your Discogs collection. Discord is optional: VinylSpin works the same without it, and connects by itself when Discord starts.

### Recognition Safeguards & Under-the-Hood Tuning
- **Record Tracklist by Side (A–D+):** When a record matches your Discogs library, the tracklist is grouped into **Side A / Side B / Side C / Side D** tabs (more for multi-LP sets). The tab follows the side that is spinning, and clicking any track gives a 1-click manual scrobble and Discord RPC update for experimental, bootleg, or instrumental tracks.
- **Learned Albums:** Play an album that Shazam does not know once, and VinylSpin recognizes it by itself from then on. See [How Learned Albums Work](#how-learned-albums-work).
- **Quiet-Passage Line-In Sensitivity:** Captures configurable audio snippets (`RECORD_SECONDS`) via `sounddevice` with peak normalization and a tuned silence threshold (`SILENCE_RMS_THRESHOLD = 0.0025`, ~`-52.0 dBFS`) that preserves quiet intros, bridges, and dynamic vinyl passages while skipping dead air between sides.
- **Confirmation Rules:** A track that matches your Discogs collection confirms on the first sample. Other candidates need consecutive matching samples (two, or three to leave a locked release), which filters out noisy transitions, surface pops, and sample-heavy interludes. A track that is not in your collection is never scrobbled without your OK, and VinylSpin only asks after consecutive matching samples. A sample with no match is not treated as evidence against a pending candidate while a release is locked, since Shazam often misses bootlegs.

### How Learned Albums Work

Most music does not need this: press **Start**, and VinylSpin does the rest. This is for bootlegs, live recordings, DJ mixes, and rare CDs that Shazam does not know. VinylSpin can learn those from your own disc while it plays.

![Learning an album: lock it, double-click track 1, let it play, and next time just press Start](docs/learning.gif)

1. **Lock the album.** Click **Pick from Collection** (**Pick Album** in a small window), choose the album, then click **Lock to this release**. The album must be in your Discogs collection. To scrobble an exact release, such as a single, this step is all you need.
2. **Double-click track 1 as it starts.** Press **Start** and play the album. The double-click tells VinylSpin exactly where the album is; without it, a first play may not be learned.
3. **Let it play.** Each track heard from start to finish is learned, and the counter under the album art goes up (`Learned 5 of 16`). A paused or skipped track is not learned.
4. **Next time, just press Start.** VinylSpin recognizes the album from any learned track, without Shazam, a lock, or a click. When a different album starts, it needs two matching samples in a row to be sure.

The same steps are in the app: click **Tutorial** at the top, then **Deep Cuts**. The start screen shows them too, until something is playing; **Hide** turns that off.

**If something goes wrong**
- **Some tracks are missing:** Lock the album and play those tracks again. Double-click the first one as it starts.
- **15 seconds of silence or more:** Double-click the next track as it starts, and learning goes on from there.
- **Discogs has no track lengths:** Double-click every track as it starts. This is needed only the first time.
- **It learned the wrong thing:** Lock the album and click **Forget** under the album art, then play it again.

**Good to know**
- Vinyl and cassette work too, as long as the speed is within about 1.2% of the first time. Noise and volume matter little, because VinylSpin compares pairs of peaks in the spectrum.
- Only fingerprints are saved, never audio. They take about 3 MB per hour of music.
- Fingerprints are kept in `%APPDATA%\VinylSpin\album_prints`. To keep them somewhere else, open **Settings** and choose a folder under **Album Learning**. Albums you have already learned move along.

### Feedback & Support
- Have questions, bug reports, or feature ideas? Feel free to DM **`garlicjohansson`** on Discord or open an issue on GitHub.
- VinylSpin is free. If you enjoy it, you can [buy me a coffee](https://buymeacoffee.com/CelestialGarlic).

### About
I build VinylSpin with help from various AI tools and test it on my own turntable. The app itself doesn't use AI.

This application uses Discogs' API but is not affiliated with, sponsored or endorsed by Discogs. 'Discogs' is a trademark of Zink Media, LLC.
