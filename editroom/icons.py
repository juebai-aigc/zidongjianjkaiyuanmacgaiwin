"""The app's own line icons, drawn on a 16-point grid.

A port of `Theme.swift`'s `LineIcon`, `TextFrameIcon` and `SolidIcon`: one 1.3-point stroke so the
set reads as one family, rather than the platform's symbols.
"""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap

from .model import fade_curve

GRID = 16.0
STROKE = 1.3

NAMES = (
    "cursorarrow",
    "scissors",
    "textformat",
    "textframe",
    "solid",
    "square.and.arrow.down",
    "eye",
    "eye.slash",
    "lock",
    "repeat",
    "arrow.left.and.right",
    "arrow.up.left.and.arrow.down.right",
    "arrow.down.right.and.arrow.up.left",
    "trash",
    "folder",
    "chevron.left",
    "magnifier",
)


def _line(path: QPainterPath, points: list[tuple[float, float]]) -> None:
    path.moveTo(QPointF(*points[0]))
    for point in points[1:]:
        path.lineTo(QPointF(*point))


def _path(name: str) -> tuple[QPainterPath, QPainterPath | None]:
    """The stroked path, and a filled one for the icons that have a solid centre."""
    path = QPainterPath()
    filled: QPainterPath | None = None
    if name == "cursorarrow":
        _line(path, [(3, 2), (13, 8.2), (8.6, 9.1), (11.1, 13.5), (9.5, 14.4), (7, 10), (3.6, 12)])
        path.closeSubpath()
    elif name == "scissors":
        path.addEllipse(QRectF(1.7, 9.7, 4.6, 4.6))
        path.addEllipse(QRectF(9.7, 9.7, 4.6, 4.6))
        _line(path, [(5.6, 10.4), (13, 2)])
        _line(path, [(10.4, 10.4), (3, 2)])
    elif name == "textformat":
        _line(path, [(3, 13.5), (7, 2.5), (9, 2.5), (13, 13.5)])
        _line(path, [(4.6, 9.5), (11.4, 9.5)])
    elif name == "textframe":
        path.addRoundedRect(QRectF(0.65, 2.6, 14.7, 10.8), 2.2, 2.2)
        _line(path, [(5.2, 5.8), (10.8, 5.8)])
        _line(path, [(8, 5.8), (8, 10.6)])
    elif name == "solid":
        path.addRoundedRect(QRectF(0.65, 2.6, 14.7, 10.8), 2.2, 2.2)
        filled = QPainterPath()
        filled.addRoundedRect(QRectF(2.6, 4.55, 10.8, 6.9), 1.0, 1.0)
    elif name == "square.and.arrow.down":
        _line(path, [(8, 1.5), (8, 10)])
        _line(path, [(5, 7), (8, 10), (11, 7)])
        path.moveTo(QPointF(3, 9.5))
        path.lineTo(QPointF(3, 12.5))
        path.quadTo(QPointF(3, 14), QPointF(4.5, 14))
        path.lineTo(QPointF(11.5, 14))
        path.quadTo(QPointF(13, 14), QPointF(13, 12.5))
        path.lineTo(QPointF(13, 9.5))
    elif name in ("eye", "eye.slash"):
        path.moveTo(QPointF(1.5, 8))
        path.quadTo(QPointF(8, 1), QPointF(14.5, 8))
        path.quadTo(QPointF(8, 15), QPointF(1.5, 8))
        path.addEllipse(QRectF(6, 6, 4, 4))
        if name == "eye.slash":
            _line(path, [(2.5, 13.5), (13.5, 2.5)])
    elif name == "lock":
        path.addRoundedRect(QRectF(3, 7, 10, 7.5), 1.5, 1.5)
        path.moveTo(QPointF(5.2, 7))
        path.lineTo(QPointF(5.2, 5))
        path.arcTo(QRectF(5.2, 2.2, 5.6, 5.6), 180, -180)
    elif name == "repeat":
        path.moveTo(QPointF(2, 7))
        path.lineTo(QPointF(2, 6))
        path.quadTo(QPointF(2, 3.5), QPointF(4.5, 3.5))
        path.lineTo(QPointF(13, 3.5))
        _line(path, [(11, 1.5), (13, 3.5), (11, 5.5)])
        path.moveTo(QPointF(14, 9))
        path.lineTo(QPointF(14, 10))
        path.quadTo(QPointF(14, 12.5), QPointF(11.5, 12.5))
        path.lineTo(QPointF(3, 12.5))
        _line(path, [(5, 14.5), (3, 12.5), (5, 10.5)])
    elif name == "arrow.left.and.right":
        _line(path, [(1.5, 8), (14.5, 8)])
        _line(path, [(4.5, 5), (1.5, 8), (4.5, 11)])
        _line(path, [(11.5, 5), (14.5, 8), (11.5, 11)])
    elif name == "arrow.up.left.and.arrow.down.right":
        _line(path, [(2, 6), (2, 2), (6, 2)])
        _line(path, [(2, 2), (6.5, 6.5)])
        _line(path, [(14, 10), (14, 14), (10, 14)])
        _line(path, [(14, 14), (9.5, 9.5)])
    elif name == "arrow.down.right.and.arrow.up.left":
        _line(path, [(6.5, 2.5), (6.5, 6.5), (2.5, 6.5)])
        _line(path, [(2, 2), (6.5, 6.5)])
        _line(path, [(9.5, 13.5), (9.5, 9.5), (13.5, 9.5)])
        _line(path, [(14, 14), (9.5, 9.5)])
    elif name == "trash":
        _line(path, [(2.5, 4.5), (13.5, 4.5)])
        _line(path, [(6, 4.5), (6, 3), (10, 3), (10, 4.5)])
        _line(path, [(4, 4.5), (4.7, 13.5), (11.3, 13.5), (12, 4.5)])
    elif name == "folder":
        path.addRoundedRect(QRectF(1.5, 4.6, 13, 8.6), 1.6, 1.6)
        path.moveTo(QPointF(1.5, 5.2))
        path.lineTo(QPointF(1.5, 4.0))
        path.quadTo(QPointF(1.5, 3.0), QPointF(2.5, 3.0))
        path.lineTo(QPointF(5.6, 3.0))
        path.lineTo(QPointF(7.2, 4.6))
        path.lineTo(QPointF(13.5, 4.6))
    elif name == "chevron.left":
        _line(path, [(10, 2.5), (4.5, 8), (10, 13.5)])
    elif name == "magnifier":
        path.addEllipse(QRectF(2.2, 2.2, 8.6, 8.6))
        _line(path, [(9.6, 9.6), (14, 14)])
    return path, filled


def pixmap(name: str, colour: str, size: int = 14, ratio: int = 2) -> QPixmap:
    """One icon drawn at `size` points, at `ratio` pixels per point."""
    canvas = QPixmap(size * ratio, size * ratio)
    canvas.setDevicePixelRatio(ratio)
    canvas.fill(Qt.GlobalColor.transparent)
    if name not in NAMES:
        return canvas
    painter = QPainter(canvas)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.scale(size * ratio / GRID, size * ratio / GRID)
    stroke = QPen(QColor(colour), STROKE)
    stroke.setCapStyle(Qt.PenCapStyle.RoundCap)
    stroke.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    path, filled = _path(name)
    painter.setPen(stroke)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawPath(path)
    if filled is not None:
        painter.fillPath(filled, QColor(colour))
    painter.end()
    return canvas


def line_icon(name: str, colour: str, size: int = 14) -> QIcon:
    """A QIcon from the app's own set."""
    icon = QIcon()
    icon.addPixmap(pixmap(name, colour, size, 2))
    icon.addPixmap(pixmap(name, colour, size, 3))
    return icon


def curve_pixmap(
    curve: str, rising: bool, colour: str, width: int = 22, height: int = 13, ratio: int = 2
) -> QPixmap:
    """A fade's shape drawn small: a rising curve for a fade in, falling for a fade out."""
    canvas = QPixmap(width * ratio, height * ratio)
    canvas.setDevicePixelRatio(ratio)
    canvas.fill(Qt.GlobalColor.transparent)
    painter = QPainter(canvas)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.scale(ratio, ratio)
    stroke = QPen(QColor(colour), 1.5)
    stroke.setCapStyle(Qt.PenCapStyle.RoundCap)
    stroke.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(stroke)
    path = QPainterPath()
    steps = 24
    for index in range(steps + 1):
        x = index / steps
        y = fade_curve(curve, x if rising else 1 - x)
        point = QPointF(1.5 + x * (width - 3), 1.5 + (1 - y) * (height - 3))
        if index == 0:
            path.moveTo(point)
        else:
            path.lineTo(point)
    painter.drawPath(path)
    painter.end()
    return canvas


def curve_icon(curve: str, rising: bool, colour: str) -> QIcon:
    return QIcon(curve_pixmap(curve, rising, colour))
