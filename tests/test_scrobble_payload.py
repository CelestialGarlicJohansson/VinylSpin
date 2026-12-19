import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ["APPDATA"] = tempfile.mkdtemp(prefix="vinylspin_test_")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import vinyl_gui as vg  # noqa: E402


class _Resp:
    def __init__(self, status_code=200, text="{}"):
        self.status_code = status_code
        self.text = text


class LastfmPayloadTests(unittest.TestCase):
    def _post(self, **kwargs):
        with mock.patch.object(vg, "LASTFM_API_KEY", "k"), mock.patch.object(
            vg, "LASTFM_API_SECRET", "s"
        ), mock.patch.object(vg, "LASTFM_SESSION_KEY", "sk"), mock.patch.object(
            vg, "lastfm_post", return_value=None
        ) as post:
            vg.scrobble_lastfm("Shazam Artist", "Track", "Album Title", 1700000000, **kwargs)
        return post.call_args.args[1]

    def test_album_artist_is_sent_when_given(self):
        payload = self._post(album_artist="Discogs Artist")
        self.assertEqual(payload["albumArtist"], "Discogs Artist")
        self.assertEqual(payload["artist"], "Shazam Artist")  # Track artist is still Shazam's.

    def test_album_artist_omitted_when_blank(self):
        self.assertNotIn("albumArtist", self._post())


class ListenBrainzPayloadTests(unittest.TestCase):
    def _submit(self, **kwargs):
        with mock.patch.object(vg, "LISTENBRAINZ_TOKEN", "tok"), mock.patch.object(
            vg.requests, "post", return_value=_Resp(200)
        ) as post:
            vg.submit_listenbrainz("Shazam Artist", "Track", "Album Title", **kwargs)
        return post.call_args.kwargs["json"]["payload"][0]["track_metadata"]

    def test_release_context_is_sent_in_additional_info(self):
        meta = self._submit(album_artist="Discogs Artist", release_id=12345)
        info = meta["additional_info"]
        self.assertEqual(info["release_artist_name"], "Discogs Artist")
        self.assertEqual(info["discogs_release_id"], "12345")
        self.assertEqual(info["origin_url"], "https://www.discogs.com/release/12345")
        self.assertEqual(meta["release_name"], "Album Title")

    def test_no_release_context_still_sends_base_fields(self):
        meta = self._submit()
        self.assertNotIn("discogs_release_id", meta["additional_info"])
        self.assertNotIn("release_artist_name", meta["additional_info"])
        self.assertEqual(meta["artist_name"], "Shazam Artist")


if __name__ == "__main__":
    unittest.main()
