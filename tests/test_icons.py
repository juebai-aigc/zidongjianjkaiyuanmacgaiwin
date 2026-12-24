"""The app's own line icons, and the palette the app hands to native menus."""

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication

from editroom import icons, theme
from editroom.app import MainWindow


class LineIconTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_every_icon_draws_something(self):
        for name in icons.NAMES:
            image = icons.pixmap(name, "#FFFFFF", 14, 2)
            self.assertFalse(image.isNull(), name)
            drawn = image.toImage()
            lit = sum(
                1
                for x in range(drawn.width())
                for y in range(drawn.height())
                if drawn.pixelColor(x, y).alpha() > 20
            )
            self.assertGreater(lit, 8, name)

    def test_icons_are_transparent_where_nothing_is_drawn(self):
        drawn = icons.pixmap("scissors", "#FFFFFF", 14, 2).toImage()
        self.assertEqual(drawn.pixelColor(0, 0).alpha(), 0)

    def test_unknown_name_draws_nothing(self):
        blank = icons.pixmap("not-an-icon", "#FFFFFF", 14, 2).toImage()
        centre = blank.pixelColor(blank.width() // 2, blank.height() // 2)
        self.assertEqual(centre.alpha(), 0)

    def test_icon_is_not_null(self):
        icon = icons.line_icon("cursorarrow", "#9A9A96", 14)
        self.assertFalse(icon.isNull())
        self.assertFalse(icon.pixmap(14, 14).isNull())


class NativePaletteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_native_menus_take_the_theme(self):
        for name in ("dark", "light"):
            colours = theme.palette(name)
            native = MainWindow._application_palette(colours)
            self.assertEqual(
                native.color(QPalette.ColorRole.Window).name(), colours["panel"].lower()
            )
            self.assertEqual(
                native.color(QPalette.ColorRole.WindowText).name(), colours["text"].lower()
            )
            self.assertEqual(
                native.color(QPalette.ColorRole.Highlight).name(), colours["accent"].lower()
            )


if __name__ == "__main__":
    unittest.main()
