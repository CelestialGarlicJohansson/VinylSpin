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
   Click "Settings" in the top bar to enter:
   - Discogs Username & Personal Access Token (for pressing details & collection matching)
   - ListenBrainz User Token (for automatic play logging)
   - Optional - Last.fm API Key, API Secret, & Session Key: If you already hold
     your own Last.fm developer credentials, enter all three fields to scrobble
     directly to Last.fm alongside ListenBrainz. Otherwise, leave them blank.

4. DISCORD RICH PRESENCE
   Keep Discord open on the same Windows user account (not running as Administrator)
   so VinylSpin can connect to Discord RPC automatically.

5. AUDIO INPUT
   Select your microphone or turntable line-in under "Audio Input", then click
   "Start Listening".

   Next to it, choose what you are playing: Vinyl, CD, or Cassette. This sets the
   label shown on Discord and picks the right copy if you own an album in more than
   one format. VinylSpin remembers your choice.

   If you play something that is not in your Discogs collection, VinylSpin adds it to
   "Missing from Collection" and asks before scrobbling it. Click "Scrobble this album"
   once and the whole album is scrobbled, including the tracks you already heard.

5a. LOCK TO A RECORD (OPTIONAL)
   If VinylSpin keeps guessing the wrong track, click "Pick from Collection", choose
   the release you are playing, and click "Lock to this release". While locked, other
   releases are ignored. Discord stays connected while locked. Click "Unlock" in the
   top bar to return to automatic detection.

5b. SESSION LOG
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
