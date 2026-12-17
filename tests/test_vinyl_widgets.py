import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import vinyl_widgets as vw


class ColourMathTests(unittest.TestCase):
    def test_hex_to_rgb(self):
        self.assertEqual(vw.hex_to_rgb("#1DB954"), (29, 185, 84))
        self.assertEqual(vw.hex_to_rgb("000000"), (0, 0, 0))

    def test_mix_colors_endpoints_and_midpoint(self):
        self.assertEqual(vw.mix_colors("#000000", "#FFFFFF", 0), "#000000")
        self.assertEqual(vw.mix_colors("#000000", "#FFFFFF", 1), "#FFFFFF")
        self.assertEqual(vw.mix_colors("#000000", "#FFFFFF", 0.5), "#808080")

    def test_mix_colors_clamps_out_of_range_t(self):
        self.assertEqual(vw.mix_colors("#000000", "#FFFFFF", -3), "#000000")
        self.assertEqual(vw.mix_colors("#000000", "#FFFFFF", 3), "#FFFFFF")


class SkinTests(unittest.TestCase):
    def test_every_skin_defines_all_colours_as_hex(self):
        fields = (
            "bg", "surface", "surface_hi", "border", "text", "muted",
            "accent", "accent_2", "success", "warning", "danger", "log_bg", "log_fg",
        )
        for name, skin in vw.SKINS.items():
            self.assertEqual(skin.name, name)
            for field in fields:
                value = getattr(skin, field)
                self.assertTrue(value.startswith("#") and len(value) == 7, f"{name}.{field}={value}")

    def test_default_skin_exists(self):
        self.assertIn(vw.DEFAULT_SKIN, vw.SKINS)


@unittest.skipUnless(vw.PIL_AVAILABLE, "Pillow not installed")
class RenderVinylImageTests(unittest.TestCase):
    """Regression: the renderer uses ImageFilter; a missing import crashed the app at startup."""

    def test_renders_square_rgba_record(self):
        img = vw.render_vinyl_image(64, vw.SKINS[vw.DEFAULT_SKIN])
        self.assertIsNotNone(img)
        self.assertEqual(img.size, (64, 64))
        self.assertEqual(img.mode, "RGBA")

    def test_centre_label_uses_accent_colour(self):
        skin = vw.SKINS[vw.DEFAULT_SKIN]
        img = vw.render_vinyl_image(96, skin)
        expected = vw.hex_to_rgb(skin.accent)
        sample = img.getpixel((48, 36))[:3]  # inside the label, above the spindle hole
        for got, want in zip(sample, expected):
            self.assertLess(abs(got - want), 4)

    def test_returns_none_without_pillow(self):
        original = vw.PIL_AVAILABLE
        vw.PIL_AVAILABLE = False
        try:
            self.assertIsNone(vw.render_vinyl_image(64, vw.SKINS[vw.DEFAULT_SKIN]))
        finally:
            vw.PIL_AVAILABLE = original


class RoundedRectTests(unittest.TestCase):
    def test_point_count_and_radius_clamped_to_box(self):
        pts = vw.rounded_rect_points(0, 0, 10, 10, 99)
        self.assertEqual(len(pts), 24)
        self.assertTrue(all(0 <= v <= 10 for v in pts))


if __name__ == "__main__":
    unittest.main()
