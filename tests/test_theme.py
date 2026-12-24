"""The five looks: palettes, stylesheet and the timeline taking a theme's colours."""

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from editroom import theme
from editroom import timeline


class PaletteTests(unittest.TestCase):
    def test_five_themes_with_labels(self):
        self.assertEqual([value for value, _ in theme.THEMES], ["auto", "dark", "grey", "amber", "light"])
        self.assertEqual([label for _, label in theme.THEMES][1:], ["深色", "灰色", "琥珀", "浅色"])

    def test_every_palette_has_every_key(self):
        keys = set(theme.DARK)
        for name, colours in theme.PALETTES.items():
            self.assertEqual(set(colours), keys, name)
            for key, value in colours.items():
                if key.endswith("_alpha"):
                    self.assertTrue(0.0 < value < 1.0, f"{name}.{key}")
                else:
                    self.assertRegex(value, r"^#[0-9A-F]{6}$", f"{name}.{key}")

    def test_palettes_are_distinct(self):
        backgrounds = {theme.PALETTES[name]["bg"] for name in ("dark", "grey", "amber", "light")}
        self.assertEqual(len(backgrounds), 4)

    def test_auto_resolves_to_a_real_theme(self):
        self.assertIn(theme.resolved("auto"), ("dark", "light"))
        self.assertEqual(theme.resolved("grey"), "grey")
        self.assertEqual(theme.resolved("nonsense"), theme.DEFAULT)
        self.assertEqual(theme.resolved(""), theme.DEFAULT)

    def test_derived_tints(self):
        colours = theme.palette("dark")
        self.assertTrue(colours["stroke"].startswith("rgba(255, 255, 255,"))
        self.assertEqual(colours["alert"], "#FF4A1C")
        self.assertEqual(colours["clip_ink"], "#F2F2F0")
        light = theme.palette("light")
        self.assertTrue(light["stroke"].startswith("rgba(0, 0, 0,"))
        self.assertEqual(theme.is_light("light"), True)
        self.assertEqual(theme.is_light("dark"), False)

    def test_stylesheet_carries_the_theme_colours(self):
        for name in ("dark", "grey", "amber", "light"):
            colours = theme.PALETTES[name]
            sheet = theme.stylesheet(name)
            self.assertIn(colours["bg"], sheet, name)
            self.assertIn(colours["text"], sheet, name)
            self.assertIn(colours["accent"], sheet, name)
        self.assertNotEqual(theme.stylesheet("dark"), theme.stylesheet("light"))


class TimelinePaletteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.before = (
            timeline.BG.name(),
            timeline.TEXT.name(),
            timeline.ACCENT.name(),
            timeline.CLIP.name(),
            timeline.SELECTION.name(),
        )
        self.addCleanup(timeline.apply_palette, theme.palette("dark"))

    def test_timeline_takes_the_palette(self):
        amber = theme.palette("amber")
        timeline.apply_palette(amber)
        self.assertEqual(timeline.BG.name(), amber["bg"].lower())
        self.assertEqual(timeline.TEXT.name(), amber["text"].lower())
        self.assertEqual(timeline.ACCENT.name(), amber["accent"].lower())
        self.assertEqual(timeline.STROKE.name(), amber["clip_stroke"].lower())
        self.assertEqual(timeline.SNAP.name(), "#f2c14e")

    def test_clip_type_colours(self):
        light = theme.palette("light")
        timeline.apply_palette(light)
        self.assertEqual(timeline.CLIP_AUDIO.name(), light["audio"].lower())
        self.assertEqual(timeline.CLIP_TEXT.name(), light["text_clip"].lower())
        # Light chrome wants a dark selection edge; clips keep light names.
        self.assertEqual(timeline.SELECTION.name(), "#000000")
        self.assertEqual(timeline.CLIP_INK.name(), "#f2f2f0")

    def test_switching_back(self):
        timeline.apply_palette(theme.palette("amber"))
        timeline.apply_palette(theme.palette("dark"))
        self.assertEqual(timeline.BG.name(), self.before[0])
        self.assertEqual(timeline.TEXT.name(), self.before[1])


if __name__ == "__main__":
    unittest.main()
