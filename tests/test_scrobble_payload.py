import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ["APPDATA"] = tempfile.mkdtemp(prefix="vinylspin_test_")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import offline  # noqa: E402,F401 - before vinyl_gui
import vinyl_gui as vg  # noqa: E402


class _Resp:
    def __init__(self, status_code=200, text="{}"):
        self.status_code = status_code
        self.text = text


class _JsonResp(_Resp):
    def __init__(self, status_code, body):
        super().__init__(status_code, "")
        self._body = body

    def json(self):
        return self._body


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
        self.assertNotIn("release_mbid", meta["additional_info"])
        self.assertEqual(meta["artist_name"], "Shazam Artist")

    def test_musicbrainz_release_mbid_is_sent_when_linked(self):
        with mock.patch.object(vg, "_MB_RELEASE_CACHE", {}), mock.patch.object(
            vg, "lookup_musicbrainz_release_mbid", return_value="mb-release-uuid"
        ):
            meta = self._submit(album_artist="Discogs Artist", release_id=12345)
        self.assertEqual(meta["additional_info"]["release_mbid"], "mb-release-uuid")

    def test_a_music_file_says_what_played_it(self):
        info = self._submit(album_artist="A", file_info={"duration_ms": 248000, "tracknumber": "3"})["additional_info"]
        self.assertEqual(info, {
            "media_player": "VinylSpin", "submission_client": "VinylSpin", "duration_ms": 248000, "tracknumber": "3",
            "release_artist_name": "A",
        })


class ListenBrainzRetryTests(unittest.TestCase):
    def _run(self, side_effect):
        logs = []
        with mock.patch.object(vg, "LISTENBRAINZ_TOKEN", "tok"), mock.patch.object(
            vg, "lookup_musicbrainz_release_mbid", return_value=None
        ), mock.patch.object(vg, "LISTENBRAINZ_RETRY_BACKOFF_SEC", 0), mock.patch.object(
            vg.requests, "post", side_effect=side_effect
        ) as post, mock.patch.object(vg.time, "sleep") as sleep:
            ok = vg.submit_listenbrainz("Tool", "Schism Intro", "Album", log_fn=logs.append, release_id=1)
        return ok, post, sleep, logs

    def test_timeout_then_success_retries_once_with_same_listened_at(self):
        import requests as rq

        ok, post, sleep, logs = self._run([rq.Timeout("slow"), _Resp(200)])
        self.assertTrue(ok)
        self.assertEqual(post.call_count, 2)
        first = post.call_args_list[0].kwargs["json"]["payload"][0]["listened_at"]
        second = post.call_args_list[1].kwargs["json"]["payload"][0]["listened_at"]
        self.assertEqual(first, second)
        self.assertEqual(post.call_args_list[0].kwargs["timeout"], vg.LISTENBRAINZ_TIMEOUT_SEC)
        sleep.assert_called_once()

    def test_client_error_is_not_retried(self):
        ok, post, _sleep, _logs = self._run([_Resp(401, "bad token")])
        self.assertFalse(ok)
        self.assertEqual(post.call_count, 1)

    def test_server_error_is_retried_then_logs_lost_spin(self):
        ok, post, _sleep, logs = self._run([_Resp(503, "down"), _Resp(503, "down")])
        self.assertFalse(ok)
        self.assertEqual(post.call_count, 2)
        lost = [m for m in logs if m.startswith("[ListenBrainz] Lost spin: Tool - Schism Intro")]
        self.assertEqual(len(lost), 1)
        self.assertIn("release Discogs id 1", lost[0])

    def test_two_timeouts_log_lost_spin_and_return_false(self):
        import requests as rq

        ok, post, _sleep, logs = self._run([rq.Timeout("slow"), rq.Timeout("slow")])
        self.assertFalse(ok)
        self.assertEqual(post.call_count, 2)
        self.assertTrue(any("Lost spin: Tool - Schism Intro" in m for m in logs))


class MusicBrainzLookupTests(unittest.TestCase):
    def _lookup(self, response, release_id=12345):
        with mock.patch.object(vg, "_MB_RELEASE_CACHE", {}), mock.patch.object(
            vg.requests, "get", return_value=response
        ) as get:
            result = vg.lookup_musicbrainz_release_mbid(release_id, log_fn=lambda _m: None)
        return result, get

    def test_returns_release_mbid_from_url_relations(self):
        body = {"relations": [{"target-type": "release", "release": {"id": "abc-123", "title": "X"}}]}
        result, get = self._lookup(_JsonResp(200, body))
        self.assertEqual(result, "abc-123")
        self.assertEqual(get.call_args.kwargs["params"]["resource"], "https://www.discogs.com/release/12345")

    def test_no_linked_release_returns_none_and_caches(self):
        result, _ = self._lookup(_JsonResp(200, {"relations": []}))
        self.assertIsNone(result)

    def test_http_failure_returns_none_and_is_not_cached(self):
        cache = {}
        with mock.patch.object(vg, "_MB_RELEASE_CACHE", cache), mock.patch.object(
            vg.requests, "get", return_value=_JsonResp(503, {})
        ):
            self.assertIsNone(vg.lookup_musicbrainz_release_mbid(12345, log_fn=lambda _m: None))
        self.assertEqual(cache, {})

    def test_invalid_release_id_skips_network(self):
        with mock.patch.object(vg.requests, "get") as get:
            self.assertIsNone(vg.lookup_musicbrainz_release_mbid(None, log_fn=lambda _m: None))
        get.assert_not_called()


_OVERRIDE_MBID = "11111111-2222-3333-4444-555555555555"
_URL_MBID = "22222222-3333-4444-5555-666666666666"


class _OverrideFileMixin:
    def setUp(self):
        self._tmp = Path(tempfile.mkdtemp(prefix="vinylspin_mb_test_"))
        self.override_file = self._tmp / "mbid_overrides.json"
        self._patches = [
            mock.patch.object(vg, "MB_OVERRIDES_FILE", self.override_file),
            mock.patch.object(vg, "_MB_RELEASE_CACHE", {}),
            mock.patch.object(vg, "_MB_NOT_FOUND_UNTIL", {}),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self):
        for p in self._patches:
            p.stop()

    def write_overrides(self, data):
        self.override_file.write_text(json.dumps(data), encoding="utf-8")


class ParseMusicBrainzMbidTests(unittest.TestCase):
    def test_raw_uuid_is_accepted_and_lowercased(self):
        self.assertEqual(vg.parse_musicbrainz_release_mbid(_OVERRIDE_MBID.upper()), _OVERRIDE_MBID)

    def test_release_url_is_parsed_to_uuid(self):
        url = f"https://musicbrainz.org/release/{_OVERRIDE_MBID}/"
        self.assertEqual(vg.parse_musicbrainz_release_mbid(url), _OVERRIDE_MBID)

    def test_invalid_values_return_none(self):
        for bad in ["", "not-a-uuid", "https://musicbrainz.org/artist/" + _OVERRIDE_MBID, None, 12345]:
            with self.subTest(value=bad):
                self.assertIsNone(vg.parse_musicbrainz_release_mbid(bad))


class MusicBrainzOverrideTests(_OverrideFileMixin, unittest.TestCase):
    def test_override_wins_over_url_lookup(self):
        self.write_overrides({"12345": f"https://musicbrainz.org/release/{_OVERRIDE_MBID}"})
        with mock.patch.object(vg.requests, "get") as get:
            result = vg.lookup_musicbrainz_release_mbid(12345, log_fn=lambda _m: None)
        self.assertEqual(result, _OVERRIDE_MBID)
        get.assert_not_called()

    def test_invalid_override_is_ignored_and_url_lookup_runs(self):
        self.write_overrides({"12345": "garbage"})
        logs = []
        body = {"relations": [{"target-type": "release", "release": {"id": _URL_MBID}}]}
        with mock.patch.object(vg.requests, "get", return_value=_JsonResp(200, body)) as get:
            result = vg.lookup_musicbrainz_release_mbid(12345, log_fn=logs.append)
        self.assertEqual(result, _URL_MBID)
        get.assert_called_once()
        self.assertTrue(any("Ignoring invalid override" in m for m in logs))

    def test_override_for_other_release_does_not_apply(self):
        self.write_overrides({"99999": _OVERRIDE_MBID})
        with mock.patch.object(vg.requests, "get", return_value=_JsonResp(200, {"relations": []})) as get:
            self.assertIsNone(vg.lookup_musicbrainz_release_mbid(12345, log_fn=lambda _m: None))
        get.assert_called_once()

    def test_corrupt_override_file_is_ignored(self):
        self.override_file.write_text("{not json", encoding="utf-8")
        with mock.patch.object(vg.requests, "get", return_value=_JsonResp(200, {"relations": []})):
            self.assertIsNone(vg.lookup_musicbrainz_release_mbid(12345, log_fn=lambda _m: None))

    def test_user_agent_contains_contact_url(self):
        self.assertIn("https://github.com/CelestialGarlicJohansson/VinylSpin", vg.USER_AGENT)
        with mock.patch.object(vg.requests, "get", return_value=_JsonResp(200, {"relations": []})) as get:
            vg.lookup_musicbrainz_release_mbid(12345, log_fn=lambda _m: None)
        self.assertEqual(get.call_args.kwargs["headers"]["User-Agent"], vg.USER_AGENT)


class MusicBrainz404TtlTests(_OverrideFileMixin, unittest.TestCase):
    def test_404_is_cached_and_not_requeried_within_ttl(self):
        with mock.patch.object(vg.requests, "get", return_value=_JsonResp(404, {})) as get:
            first = vg.lookup_musicbrainz_release_mbid(12345, log_fn=lambda _m: None)
            second = vg.lookup_musicbrainz_release_mbid(12345, log_fn=lambda _m: None)
        self.assertIsNone(first)
        self.assertIsNone(second)
        self.assertEqual(get.call_count, 1)

    def test_404_is_requeried_after_ttl_expires(self):
        with mock.patch.object(vg, "MB_NOT_FOUND_TTL_SEC", 0), mock.patch.object(
            vg.requests, "get", return_value=_JsonResp(404, {})
        ) as get:
            vg.lookup_musicbrainz_release_mbid(12345, log_fn=lambda _m: None)
            vg.lookup_musicbrainz_release_mbid(12345, log_fn=lambda _m: None)
        self.assertEqual(get.call_count, 2)

    def test_404_does_not_block_a_later_override(self):
        with mock.patch.object(vg.requests, "get", return_value=_JsonResp(404, {})):
            vg.lookup_musicbrainz_release_mbid(12345, log_fn=lambda _m: None)
        self.write_overrides({"12345": _OVERRIDE_MBID})
        self.assertEqual(vg.lookup_musicbrainz_release_mbid(12345, log_fn=lambda _m: None), _OVERRIDE_MBID)

    def test_server_error_is_not_cached_as_404(self):
        with mock.patch.object(vg.requests, "get", return_value=_JsonResp(503, {})) as get:
            vg.lookup_musicbrainz_release_mbid(12345, log_fn=lambda _m: None)
            vg.lookup_musicbrainz_release_mbid(12345, log_fn=lambda _m: None)
        self.assertEqual(get.call_count, 2)


class ListenBrainzOverridePayloadTests(_OverrideFileMixin, unittest.TestCase):
    def test_override_release_mbid_lands_in_listenbrainz_payload(self):
        self.write_overrides({"12345": f"https://musicbrainz.org/release/{_OVERRIDE_MBID}"})
        with mock.patch.object(vg, "LISTENBRAINZ_TOKEN", "tok"), mock.patch.object(
            vg.requests, "post", return_value=_Resp(200)
        ) as post, mock.patch.object(vg.requests, "get") as get:
            vg.submit_listenbrainz("Tool", "Schism Intro", "Undertow", album_artist="Tool", release_id=12345)
        meta = post.call_args.kwargs["json"]["payload"][0]["track_metadata"]
        self.assertEqual(meta["additional_info"]["release_mbid"], _OVERRIDE_MBID)
        self.assertEqual(meta["additional_info"]["discogs_release_id"], "12345")
        get.assert_not_called()


if __name__ == "__main__":
    unittest.main()
