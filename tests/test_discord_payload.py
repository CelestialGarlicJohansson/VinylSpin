import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ["APPDATA"] = tempfile.mkdtemp(prefix="vinylspin_test_")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import offline  # noqa: E402,F401 - before vinyl_gui
import vinyl_gui as vg
from pypresence import ActivityType, StatusDisplayType


class DiscogsReleaseUrlTests(unittest.TestCase):
    def test_numeric_and_string_ids_build_release_page(self):
        self.assertEqual(vg.discogs_release_url(22896725), "https://www.discogs.com/release/22896725")
        self.assertEqual(vg.discogs_release_url("22896725"), "https://www.discogs.com/release/22896725")

    def test_unusable_ids_return_none(self):
        for bad in (None, "", "abc", 0, -5, True, False):
            with self.subTest(bad=bad):
                self.assertIsNone(vg.discogs_release_url(bad))


class DiscordPayloadTests(unittest.TestCase):
    def _build(self, release_url):
        return vg.build_discord_activity(
            "Artist - Track - Vinyl",
            "Vinyl \u2022 LP \u2022 Side A",
            "Album Title",
            1700000000,
            "https://img.example/cover.jpg",
            release_url,
        )

    @unittest.skipUnless("buttons" in vg._RPC_UPDATE_PARAMS, "installed pypresence has no buttons support")
    def test_includes_view_on_discogs_button_when_release_url_exists(self):
        payload = self._build("https://www.discogs.com/release/22896725")
        self.assertEqual(
            payload["buttons"],
            [{"label": "View on Discogs", "url": "https://www.discogs.com/release/22896725"}],
        )

    def test_omits_buttons_and_details_url_without_release_url(self):
        payload = self._build(None)
        self.assertNotIn("buttons", payload)
        self.assertNotIn("details_url", payload)

    def test_base_fields_are_always_present(self):
        payload = self._build(None)
        self.assertEqual(payload["activity_type"], ActivityType.LISTENING)
        self.assertEqual(payload["status_display_type"], StatusDisplayType.DETAILS)
        self.assertEqual(payload["details"], "Artist - Track - Vinyl")
        self.assertEqual(payload["state"], "Vinyl \u2022 LP \u2022 Side A")
        self.assertEqual(payload["large_text"], "Album Title")
        self.assertEqual(payload["start"], 1700000000)
        self.assertEqual(payload["large_image"], "https://img.example/cover.jpg")

    def test_details_url_only_when_installed_pypresence_supports_it(self):
        payload = self._build("https://www.discogs.com/release/1")
        self.assertEqual("details_url" in payload, "details_url" in vg._RPC_UPDATE_PARAMS)
        if "details_url" in payload:
            self.assertEqual(payload["details_url"], "https://www.discogs.com/release/1")

    def test_long_text_is_truncated_to_discord_limit(self):
        payload = vg.build_discord_activity("x" * 300, "y" * 300, "z" * 300, 1, "")
        self.assertEqual(len(payload["details"]), 128)
        self.assertEqual(len(payload["state"]), 128)
        self.assertEqual(len(payload["large_text"]), 128)
        self.assertNotIn("large_image", payload)


if __name__ == "__main__":
    unittest.main()
