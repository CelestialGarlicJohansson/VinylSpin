VinylSpin - Quick Start Guide
=============================

1. EXTRACT THE ENTIRE FOLDER
   Extract the zip into a folder (for example, Desktop\VinylSpin). VinylSpin.exe is
   a single self-contained file, so you can run it from that folder or move it anywhere.

2. FIRST-LAUNCH WINDOWS SMARTSCREEN PROMPT
   Because this app is independently published without a commercial code-signing
   certificate, Windows Defender SmartScreen may show a warning on first launch.
   Click "More info" -> "Run anyway" to start VinylSpin.

3. CONNECT YOUR ACCOUNTS
   Click "Settings" in the top bar (only the gear in a small window) to enter:
   - Discogs Username & Personal Access Token (for pressing details & collection matching)
   - ListenBrainz User Token (for automatic play logging)
   - Optional - Last.fm API Key, API Secret, & Session Key: If you already hold
     your own Last.fm developer credentials, enter all three fields to scrobble
     directly to Last.fm alongside ListenBrainz. Otherwise, leave them blank.

4. DISCORD RICH PRESENCE (OPTIONAL)
   VinylSpin works without Discord. If Discord is open on the same Windows user account
   (not running as Administrator), VinylSpin connects to it automatically and shows what
   you are playing. You can open or close Discord at any time.

5. AUDIO INPUT
   Select your microphone or turntable line-in under "Audio Input", then click
   "Start Listening". That is all most music needs: VinylSpin finds the album and
   scrobbles every track by itself. Sections 5a and 5b are for when it needs a hand.

   If your input is not in the list, connect it and click "Refresh". If it still does not
   appear, it may be turned off in Windows. In Windows 11, open Settings > System > Sound >
   All sound devices, click the input, and choose "Allow". In another USB port, Windows may
   list it under another name.

   You can change the input while listening. "Signal" above the level meter shows what
   arrives:
   - Active: VinylSpin hears sound.
   - Silent: the input works, but nothing is playing or the wrong input is selected.
   - No input: it is unplugged, used by another program, or blocked by Windows. The
     status log at the bottom says more.

   Under the album art, choose what you are playing: Vinyl, CD, or Cassette. This sets
   the label shown on Discord and picks the right copy if you own an album in more than
   one format. VinylSpin remembers your choice.

   If you play something that is not in your Discogs collection, VinylSpin adds it to
   "Missing from Collection" and asks before scrobbling it. Click "Scrobble this album"
   once and the whole album is scrobbled, including the tracks you already heard.

5a. LOCK TO A RECORD (OPTIONAL)
   If VinylSpin keeps guessing the wrong track, or you want an exact release scrobbled,
   such as a single, click "Pick from Collection", choose the release you are playing,
   and click "Lock to this release". While locked, other releases are ignored. Discord stays connected while locked. Click "Unlock" next
   to "Now Spinning" to return to automatic detection.

   When the album has played to its end, the lock ends by itself, so a CD changer can go
   straight on to the next disc. If you change to another disc in the middle of an album,
   click "Unlock" or pick the new album.

5b. TEACH VINYLSPIN AN ALBUM (OPTIONAL)
   Most music does not need this. It is for bootlegs, live recordings, DJ mixes, and
   rare CDs that Shazam does not know:
   1. Lock to the album (see 5a). It must be in your Discogs collection.
   2. Click "Start Listening" and double-click track 1 as it starts.
   3. Let it play. Each track heard from start to finish is learned. The counter under
      the album art shows how many.
   4. Next time, just click "Start Listening". VinylSpin recognizes the album by itself.

   If it learned an album wrong, lock to it and click "Forget" under the album art. For
   more help, click "Tutorial" at the top, then "Deep Cuts".

   Only fingerprints are saved, never audio. To choose where they are kept, open
   "Settings" and look for "Album Learning".

5c. SESSION LOG
   Each run writes a text log to %APPDATA%\VinylSpin\logs. Open that folder to review
   a session. Each file name includes the time the run started.

6. WEBVIEW2 RUNTIME (IF THE WINDOW DOES NOT OPEN)
   VinylSpin shows its interface with the Microsoft Edge WebView2 runtime. Windows 10
   and 11 normally include it. If the window fails to open, install the "Evergreen
   Bootstrapper" from https://developer.microsoft.com/microsoft-edge/webview2/ and
   start VinylSpin again.

Support & Updates:
https://buymeacoffee.com/CelestialGarlic

Feedback & Support
Questions, bug reports, or feature ideas? DM garlicjohansson on Discord or open an issue on GitHub.
