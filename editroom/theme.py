"""The app's looks: palettes and the stylesheet built from them.

A port of `Editroom/UI/Theme.swift`. Five choices in the menu (auto, dark, grey, amber, light);
Auto follows whether Windows is in its dark appearance. Every colour the chrome uses comes from
one palette, so switching themes is one stylesheet swap plus a repaint of the timeline.
"""

from __future__ import annotations

import string

from PySide6.QtCore import QSettings

# (id, label) in the order the menu lists them.
THEMES: tuple[tuple[str, str], ...] = (
    ("auto", "自动（跟随系统）"),
    ("dark", "深色"),
    ("grey", "灰色"),
    ("amber", "琥珀"),
    ("light", "浅色"),
)
DEFAULT = "dark"
LIGHT = "light"

Key = "appearance"


def _h(hex_value: int) -> str:
    return f"#{hex_value:06X}"


# Exactly the colours Editroom has always had (Theme.swift's Palette).
DARK = {
    "bg": _h(0x0A0A0A), "panel": _h(0x111111), "lane": _h(0x0D0D0D), "lane_alt": _h(0x0A0A0A),
    "raised": _h(0x1A1A1A), "field": _h(0x181818), "ink": _h(0xFFFFFF),
    "stroke_alpha": 0.085, "hover_alpha": 0.07,
    "text": _h(0xF2F2F0), "text_dim": _h(0x9A9A96), "text_faint": _h(0x5C5C59),
    "on_text": _h(0x0A0A0A), "accent": _h(0xFF4A1C),
    "video": _h(0x1E1E1E), "audio": _h(0x151515), "text_clip": _h(0x1B1B1B),
    "clip_stroke": _h(0x2C2C2C), "offline": _h(0x5A1F1F), "hint": _h(0x3E3E3C),
    "well": _h(0x262626), "control": _h(0x3A3A3A), "button": _h(0x242424),
    "button_hover": _h(0x2E2E2E), "transport": _h(0x161616), "outline": _h(0x2C2C2C),
    "meter_low": _h(0xD9D9D6), "chip": _h(0xC9C9C5),
    "sheet": _h(0x141414), "sheet_field": _h(0x1E1E1E), "sheet_field_hover": _h(0x262626),
    "sheet_field_stroke": _h(0x2E2E2E), "sheet_label": _h(0xA8A8A4),
}

# A step lighter than Dark: charcoal rather than black.
GREY = {
    "bg": _h(0x1C1C1C), "panel": _h(0x232323), "lane": _h(0x1F1F1F), "lane_alt": _h(0x1C1C1C),
    "raised": _h(0x2D2D2D), "field": _h(0x2A2A2A), "ink": _h(0xFFFFFF),
    "stroke_alpha": 0.09, "hover_alpha": 0.07,
    "text": _h(0xF2F2F0), "text_dim": _h(0xA6A6A2), "text_faint": _h(0x6F6F6C),
    "on_text": _h(0x1C1C1C), "accent": _h(0xFF4A1C),
    "video": _h(0x333333), "audio": _h(0x2A2A2A), "text_clip": _h(0x303030),
    "clip_stroke": _h(0x444444), "offline": _h(0x6A2A2A), "hint": _h(0x585856),
    "well": _h(0x383838), "control": _h(0x4C4C4C), "button": _h(0x363636),
    "button_hover": _h(0x404040), "transport": _h(0x2A2A2A), "outline": _h(0x444444),
    "meter_low": _h(0xD9D9D6), "chip": _h(0xCFCFCB),
    "sheet": _h(0x262626), "sheet_field": _h(0x303030), "sheet_field_hover": _h(0x383838),
    "sheet_field_stroke": _h(0x424242), "sheet_label": _h(0xAEAEAA),
}

# Warm near-black, cream type and an amber accent, like an old amber screen.
AMBER = {
    "bg": _h(0x100B06), "panel": _h(0x18120A), "lane": _h(0x130E08), "lane_alt": _h(0x100B06),
    "raised": _h(0x261C10), "field": _h(0x22190E), "ink": _h(0xFFE8CC),
    "stroke_alpha": 0.09, "hover_alpha": 0.075,
    "text": _h(0xF7E7CF), "text_dim": _h(0xB39B7C), "text_faint": _h(0x76634C),
    "on_text": _h(0x140E07), "accent": _h(0xFFA43A),
    "video": _h(0x2E2316), "audio": _h(0x21180D), "text_clip": _h(0x2A1F13),
    "clip_stroke": _h(0x45341F), "offline": _h(0x5E2414), "hint": _h(0x5A4830),
    "well": _h(0x352816), "control": _h(0x523F27), "button": _h(0x33261A),
    "button_hover": _h(0x403021), "transport": _h(0x21190F), "outline": _h(0x3E3022),
    "meter_low": _h(0xE6D6BD), "chip": _h(0xD8C6AA),
    "sheet": _h(0x1A140C), "sheet_field": _h(0x261D13), "sheet_field_hover": _h(0x30251A),
    "sheet_field_stroke": _h(0x3A2D1F), "sheet_label": _h(0xB8A182),
}

# Light chrome with dark clips (media reads best on dark), and the viewer stays black.
LIGHT_PALETTE = {
    "bg": _h(0xE3E3E0), "panel": _h(0xF4F4F2), "lane": _h(0xEAEAE7), "lane_alt": _h(0xE3E3E0),
    "raised": _h(0xFFFFFF), "field": _h(0xFFFFFF), "ink": _h(0x000000),
    "stroke_alpha": 0.11, "hover_alpha": 0.055,
    "text": _h(0x1C1C1B), "text_dim": _h(0x5F5F5B), "text_faint": _h(0x98988F),
    "on_text": _h(0xFFFFFF), "accent": _h(0xF0451A),
    "video": _h(0x6A6A67), "audio": _h(0x73736F), "text_clip": _h(0x6A6A67),
    "clip_stroke": _h(0x5A5A57), "offline": _h(0x9A3A30), "hint": _h(0x9E9E99),
    "well": _h(0xD5D5D1), "control": _h(0xC6C6C1), "button": _h(0xE4E4E1),
    "button_hover": _h(0xDADAD6), "transport": _h(0xE6E6E3), "outline": _h(0xC4C4BF),
    "meter_low": _h(0x8C8C87), "chip": _h(0x3A3A38),
    "sheet": _h(0xF4F4F2), "sheet_field": _h(0xFFFFFF), "sheet_field_hover": _h(0xF8F8F6),
    "sheet_field_stroke": _h(0xD3D3CE), "sheet_label": _h(0x5F5F5B),
}

PALETTES = {"dark": DARK, "grey": GREY, "amber": AMBER, "light": LIGHT_PALETTE}

# The same red-orange in every theme, and the snap guide's yellow.
ALERT = _h(0xFF4A1C)
SNAP = _h(0xF2C14E)
# Clip names and waveforms, which stay light because clips stay dark in every theme.
CLIP_INK = _h(0xF2F2F0)
CLIP_INK_DIM = _h(0xC9C9C5)


def _rgb(hex_value: str) -> tuple[int, int, int]:
    value = hex_value.lstrip("#")
    return int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16)


def mix(first: str, second: str, amount: float) -> str:
    """`first` moved `amount` of the way towards `second`."""
    a, b = _rgb(first), _rgb(second)
    return "#" + "".join(
        f"{int(round(a[i] + (b[i] - a[i]) * amount)):02X}" for i in range(3)
    )


def _rgba(hex_value: str, alpha: float) -> str:
    red, green, blue = _rgb(hex_value)
    return f"rgba({red}, {green}, {blue}, {int(round(max(0.0, min(1.0, alpha)) * 255))})"


def system_is_dark() -> bool:
    """Whether Windows is in its dark app appearance; dark when that can't be read."""
    try:
        from winreg import HKEY_CURRENT_USER, OpenKey, QueryValueEx
    except ImportError:  # not Windows
        return True
    try:
        with OpenKey(
            HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
        ) as key:
            value, _ = QueryValueEx(key, "AppsUseLightTheme")
            return int(value) == 0
    except OSError:
        return True


def resolved(name: str | None) -> str:
    """The theme actually drawn: Auto becomes Light or Dark."""
    value = (name or DEFAULT).strip().lower()
    if value not in PALETTES:
        return DEFAULT
    if value == "auto":
        return "light" if not system_is_dark() else "dark"
    return value


def is_light(name: str | None) -> bool:
    return resolved(name) == LIGHT


def palette(name: str | None = None) -> dict:
    """The colours of a theme, plus the tints derived from them."""
    colours = dict(PALETTES[resolved(name)])
    ink = colours["ink"]
    colours["stroke"] = _rgba(ink, colours["stroke_alpha"])
    colours["hover"] = _rgba(ink, colours["hover_alpha"])
    colours["selected"] = mix(colours["lane"], ink, 0.12)
    colours["raised2"] = mix(colours["panel"], ink, 0.06)
    colours["accent_hover"] = mix(colours["accent"], ink, 0.12)
    colours["alert"] = ALERT
    colours["snap"] = SNAP
    colours["clip_ink"] = CLIP_INK
    colours["clip_ink_dim"] = CLIP_INK_DIM
    return colours


def saved() -> str:
    """What the user picked last time (maybe Auto)."""
    value = QSettings("Editroom", "Editroom").value(Key, DEFAULT)
    text = str(value or DEFAULT).strip().lower()
    return text if text in PALETTES else DEFAULT


_STYLE = string.Template("""
QMainWindow, QWidget { background: $bg; color: $text; }
QFrame#header, QFrame#panel, QFrame#controls, QFrame#bin { background: $panel; }
QFrame#header { border-bottom: 1px solid $stroke; }
QFrame#panel { border-top: 1px solid $stroke; }
QFrame#controls { border-top: 1px solid $stroke; background: $lane; }
QFrame#bin { border-right: 1px solid $stroke; }
QLabel#title { font-size: 17px; font-weight: 600; }
QLabel#eyebrow { color: $text_dim; font-size: 10px; font-weight: 600; letter-spacing: 1px; }
QLabel#dim { color: $text_dim; }
QLabel#faint { color: $text_faint; }
QLabel#value { color: $text; font-family: Consolas; font-size: 11px; }
QLabel#time { color: $chip; font-family: Consolas; font-size: 12px; }
QPushButton {
    background: $button; border: 1px solid $stroke; border-radius: 6px;
    padding: 6px 12px; color: $meter_low; min-height: 18px;
}
QPushButton:hover { background: $button_hover; border-color: $control; }
QPushButton:pressed { background: $raised; }
QPushButton:disabled { color: $text_faint; background: $field; border-color: $stroke; }
QPushButton#primary { background: $text; color: $bg; border-color: $text; font-weight: 600; }
QPushButton#primary:hover { background: $raised; }
QPushButton#accent { background: $accent; color: white; border-color: $accent; font-weight: 600; }
QPushButton#accent:hover { background: $accent_hover; }
QPushButton#transport { min-width: 30px; padding: 6px 9px; font-size: 13px; }
QPushButton#play {
    border-radius: 18px; background: $text; color: $bg;
    border: none; padding: 0; font-size: 14px;
}
QPushButton#play:hover { background: $raised; }
QPushButton#play:pressed { background: $button_hover; }
QPushButton#ghost { background: transparent; border: 1px solid $stroke; }
QPushButton#toolkey {
    min-width: 28px; padding: 3px 7px; font-size: 12px;
    background: transparent; border: 1px solid transparent; border-radius: 6px; color: $text_dim;
}
QPushButton#toolkey:hover { background: $raised; color: $text; }
QPushButton#toolkey:checked { background: $raised; border-color: $stroke; color: $text; }
QPushButton#textaction {
    padding: 4px 9px; font-size: 12px;
    background: transparent; border: 1px solid transparent; border-radius: 6px; color: $meter_low;
}
QPushButton#textaction:hover { background: $raised; border-color: $stroke; }
QPushButton#chip {
    padding: 4px 11px; font-size: 11px; border-radius: 11px;
    background: $field; border: 1px solid $stroke; color: $text_dim;
}
QPushButton#chip:hover { background: $raised; border-color: $control; color: $meter_low; }
QPushButton#chip:checked { background: $well; border-color: $control; color: $text; }
QPushButton#binicon {
    min-width: 24px; max-width: 24px; min-height: 22px; max-height: 22px;
    padding: 0; font-size: 12px; background: transparent; border: 1px solid transparent; color: $text_dim;
}
QPushButton#binicon:hover { background: $raised; color: $text; }
QLabel#caps { color: $text_dim; font-size: 10px; font-weight: 600; letter-spacing: 2px; }
QPushButton#section {
    background: transparent; border: none; padding: 3px 0 2px 0;
    color: $text_dim; font-size: 10px; font-weight: 600; letter-spacing: 1px;
    text-align: left; min-height: 12px;
}
QPushButton#section:hover { color: $text; }
QLabel#timecode { color: $text; font-family: Consolas; font-size: 16px; font-weight: 600; }
QLineEdit#timecodefield {
    background: transparent; border: 1px solid transparent; border-radius: 5px;
    color: $text; font-family: Consolas; font-size: 16px; font-weight: 600;
    padding: 2px 4px; min-height: 20px;
}
QLineEdit#timecodefield:hover { border-color: $stroke; }
QLineEdit#timecodefield:focus { border-color: $control; background: $raised; }
QLabel#duration { color: $text_faint; font-family: Consolas; font-size: 12px; }
QListWidget { background: $lane; border: none; outline: none; }
QListWidget::item { padding: 6px 8px; border-bottom: 1px solid $stroke; }
QListWidget::item:selected { background: $selected; color: $ink; }
QSlider::groove:horizontal { height: 2px; background: $stroke; border-radius: 1px; }
QSlider::sub-page:horizontal { background: $accent; border-radius: 1px; }
QSlider::handle:horizontal { width: 10px; margin: -4px 0; border-radius: 5px; background: $text; }
QSlider::handle:horizontal:hover { background: $accent; }
QStatusBar { background: $panel; color: $text_faint; border-top: 1px solid $stroke; }
QStatusBar::item { border: none; }
QProgressDialog, QDialog { background: $sheet; }
QMessageBox QLabel { color: $text; }
QToolTip { background: $well; color: $text; border: 1px solid $control; padding: 5px; }
QSplitter::handle { background: $panel; }
QScrollBar:vertical, QScrollBar:horizontal { background: $lane; width: 10px; height: 10px; }
QScrollBar::handle { background: $button_hover; border-radius: 5px; min-height: 24px; }
QScrollBar::add-line, QScrollBar::sub-line { height: 0; width: 0; }
QLineEdit {
    background: $raised; border: 1px solid $stroke; border-radius: 5px;
    padding: 4px 6px; color: $text; min-height: 18px;
}
QSpinBox, QDoubleSpinBox {
    background: transparent; border: 1px solid transparent; border-radius: 4px;
    padding: 2px 2px; color: $text; min-height: 16px;
    font-family: Consolas; font-size: 11px;
}
QSpinBox:hover, QDoubleSpinBox:hover { border-color: $stroke; background: $raised; }
QSpinBox:focus, QDoubleSpinBox:focus { border-color: $control; background: $raised; }
QComboBox {
    background: transparent; border: 1px solid $stroke; border-radius: 4px;
    padding: 3px 6px; color: $text; min-height: 16px; font-size: 11px;
}
QComboBox:hover { background: $raised; }
QComboBox QAbstractItemView { background: $raised; selection-background-color: $button_hover; }
QCheckBox { spacing: 6px; color: $chip; }
QMenuBar { background: $panel; border-bottom: 1px solid $stroke; }
QMenuBar::item:selected { background: $button; }
QMenu { background: $transport; border: 1px solid $stroke; }
QMenu::item:selected { background: $button_hover; }
QScrollArea { border: none; }
QTabBar { background: $panel; }
QTabBar::tab {
    background: $lane; color: $text_dim; padding: 6px 12px;
    border-right: 1px solid $stroke; max-width: 210px;
}
QTabBar::tab:selected { background: $raised2; color: $text; }
QTabBar::tab:hover { background: $raised; }
QTabBar::tab:selected:hover { background: $raised2; }
QTabBar::close-button { background: transparent; }
QPushButton#tabclose {
    background: transparent; border: none; padding: 0;
    min-width: 16px; max-width: 16px; min-height: 16px; max-height: 16px;
    color: $text_faint; font-size: 12px;
}
QPushButton#tabclose:hover { color: $text; background: transparent; }
QTreeWidget { background: $lane; border: 1px solid $stroke; }
QTreeWidget::item { padding: 3px 4px; }
QTreeWidget::item:selected { background: $selected; color: $ink; }
""")


def stylesheet(name: str | None = None) -> str:
    """The app-wide QSS for a theme (Auto resolved)."""
    return _STYLE.substitute(palette(name))
