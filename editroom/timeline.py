"""Multi-track timeline widget with zoom, snapping, drag, trim and transitions."""

from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
    QPolygonF,
    QWheelEvent,
)
from PySide6.QtWidgets import QWidget

from . import theme
from .filmstrip import MAX_TILES, Filmstrip, step_for
from .media import format_time
from .meters import Reading, paint_meter
from .model import CLIP_AUDIO, CLIP_IMAGE, CLIP_SOLID, CLIP_TEXT, CLIP_VIDEO, EPSILON, Clip, Project
from .waveform import PEAKS_PER_SECOND

BG = QColor("#0A0A0A")
PANEL = QColor("#111111")
LANE = QColor("#0D0D0D")
LANE_ALT = QColor("#0A0A0A")
TEXT = QColor("#F2F2F0")
TEXT_DIM = QColor("#9A9A96")
TEXT_FAINT = QColor("#5C5C59")
ACCENT = QColor("#FF4A1C")
CLIP = QColor("#1E1E1E")
CLIP_VIDEO_TOP = QColor("#262626")
CLIP_TYPE_VIDEO = QColor("#3A5A80")
CLIP_TYPE_AUDIO = QColor("#2F6A47")
CLIP_TYPE_TEXT = QColor("#664675")
CLIP_TYPE_SOLID = QColor("#7A6428")
CLIP_AUDIO = QColor("#151515")
CLIP_TEXT = QColor("#1B1B1B")
CLIP_SELECTED = QColor("#333333")
STROKE = QColor("#2C2C2C")
SNAP = QColor("#F2C14E")
WELL = QColor("#262626")
# Clips stay dark in every theme, so what's drawn on them reads the same everywhere.
CLIP_INK = QColor("#F2F2F0")
CLIP_INK_DIM = QColor("#C9C9C5")
# A selected clip's edge: white on the dark themes, near-black on Light.
SELECTION = QColor("#FFFFFF")


def apply_palette(palette: dict) -> None:
    """Take a theme's colours (see theme.py) for everything the timeline draws."""
    def take(target: QColor, key: str) -> None:
        parsed = QColor(palette[key])
        target.setRgb(parsed.red(), parsed.green(), parsed.blue())

    take(BG, "bg")
    take(PANEL, "panel")
    take(LANE, "lane")
    take(LANE_ALT, "lane_alt")
    take(TEXT, "text")
    take(TEXT_DIM, "text_dim")
    take(TEXT_FAINT, "text_faint")
    take(ACCENT, "accent")
    take(CLIP, "video")
    CLIP_VIDEO_TOP.setRgb(QColor(theme.mix(palette["video"], palette["ink"], 0.08)).rgb())
    take(CLIP_AUDIO, "audio")
    take(CLIP_TEXT, "text_clip")
    take(CLIP_SELECTED, "selected")
    take(STROKE, "clip_stroke")
    take(SNAP, "snap")
    take(WELL, "well")
    take(CLIP_INK, "clip_ink")
    take(CLIP_INK_DIM, "clip_ink_dim")
    take(SELECTION, "ink")

TRACK_HEADER = 108
RULER = 24
ROW = 46
ROW_GAP = 3
HANDLE = 6
CAPTION_ROW = 26


def short_time(seconds: float) -> str:
    """`0:07`, or `1:02:03` past an hour: the Mac's ruler labels."""
    seconds = max(0.0, float(seconds))
    hours = int(seconds // 3600)
    minutes = int((seconds - hours * 3600) // 60)
    whole = int(seconds - hours * 3600 - minutes * 60)
    if hours:
        return f"{hours}:{minutes:02d}:{whole:02d}"
    return f"{minutes}:{whole:02d}"


class TimelineWidget(QWidget):
    seekRequested = Signal(float)
    selectionChanged = Signal(list)
    beginEdit = Signal()
    projectChanged = Signal()
    requestSplit = Signal(str)
    message = Signal(str)
    scrubStarted = Signal()
    scrubFinished = Signal()
    captionEditRequested = Signal(int)
    captionDeleteRequested = Signal(int)
    skimRequested = Signal(float)
    skimEnded = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.project: Project | None = None
        self.position = 0.0
        self.selected_ids: set[str] = set()
        self.zoom = 1.0
        self.view_start = 0.0
        self.snapping = True
        self.sticky = False
        self.skimming = False
        self.tool = "select"
        self.waveforms: dict[str, list[float]] = {}
        self.caption_index: int | None = None
        self._drag_mode: str | None = None
        self._drag_clip: str | None = None
        self._drag_offset = 0.0
        self._drag_origin = 0.0
        self._drag_track: str | None = None
        self._pending_checkpoint = False
        self._snap_hint: float | None = None
        self._sticky_partners: list = []
        self._sticky_edge = 0.0
        self.filmstrip = Filmstrip()
        self.show_thumbnails = True
        self.meters = None
        self._frame_timer = QTimer(self)
        self._frame_timer.setInterval(150)
        self._frame_timer.timeout.connect(self._poll_frames)
        self._frame_timer.start()
        self.setMinimumHeight(150)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    # -- public API --------------------------------------------------------
    def set_project(self, project: Project | None) -> None:
        self.project = project
        self.position = 0.0
        self.selected_ids.clear()
        self.caption_index = None
        self.zoom = 1.0
        self.view_start = 0.0
        self.filmstrip.clear()
        self.update()

    def set_thumbnails(self, on: bool) -> None:
        """Filmstrip pictures in video and image clips (the Mac's "Strip" switch)."""
        self.show_thumbnails = bool(on)
        self.update()

    def toggle_thumbnails(self) -> None:
        self.set_thumbnails(not self.show_thumbnails)

    def _poll_frames(self) -> None:
        if self.filmstrip.poll():
            self.update()

    def set_position(self, position: float) -> None:
        self.position = max(0.0, position)
        self.update()

    def set_selection(self, ids: set[str]) -> None:
        self.selected_ids = set(ids)
        self.update()

    def fit(self) -> None:
        self.zoom = 1.0
        self.view_start = 0.0
        self.update()

    def set_zoom(self, zoom: float) -> None:
        self.zoom = max(1.0, min(40.0, zoom))
        self._clamp_view()
        self.update()

    def zoom_in(self) -> None:
        self._zoom_at(self.position, 1.4)

    def zoom_out(self) -> None:
        self._zoom_at(self.position, 1 / 1.4)

    # -- geometry ----------------------------------------------------------
    def _duration(self) -> float:
        if not self.project:
            return 0.0
        return max(self.project.duration, 0.5)

    def _view_duration(self) -> float:
        return self._duration() / self.zoom

    def _fit_pps(self) -> float:
        width = max(1.0, self.width() - TRACK_HEADER - 16)
        return width / self._duration()

    def _pps(self) -> float:
        return self._fit_pps() * self.zoom

    def _x(self, time: float) -> float:
        return TRACK_HEADER + (time - self.view_start) * self._pps()

    def _time(self, x: float) -> float:
        return self.view_start + (x - TRACK_HEADER) / self._pps()

    def _lane_x(self) -> tuple[float, float]:
        return TRACK_HEADER, max(TRACK_HEADER + 10, self.width() - 8)

    def _track_rows(self) -> list[tuple[object, QRectF]]:
        if not self.project:
            return []
        rows = []
        y = RULER + 6
        for track in self.project.tracks:
            rows.append((track, QRectF(0, y, self.width(), ROW)))
            y += ROW + ROW_GAP
        return rows

    def _row_at(self, y: float):
        for track, rect in self._track_rows():
            if rect.top() <= y <= rect.bottom():
                return track, rect
        return None, None

    def _clip_at(self, x: float, y: float) -> Clip | None:
        if not self.project:
            return None
        track, _ = self._row_at(y)
        if track is None:
            return None
        time = self._time(x)
        clip = self.project.clip_at(time, track.id)
        return clip

    def _clamp_view(self) -> None:
        if not self.project:
            self.view_start = 0.0
            return
        limit = max(0.0, self._duration() - self._view_duration())
        self.view_start = max(0.0, min(limit, self.view_start))

    def _zoom_at(self, time: float, factor: float) -> None:
        before = self._time(TRACK_HEADER + (self.width() - TRACK_HEADER) / 2)
        self.zoom = max(1.0, min(40.0, self.zoom * factor))
        self.view_start = before - (self._time(TRACK_HEADER + (self.width() - TRACK_HEADER) / 2) - self.view_start)
        self._clamp_view()
        self.update()

    # -- painting ----------------------------------------------------------
    def paintEvent(self, event) -> None:  # noqa: N802 - Qt API
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), BG)
        painter.fillRect(QRectF(0, 0, self.width(), RULER), PANEL)
        painter.setPen(QPen(STROKE, 1))
        painter.drawLine(0, RULER, self.width(), RULER)
        painter.drawLine(TRACK_HEADER - 1, 0, TRACK_HEADER - 1, self.height())

        if not self.project:
            painter.setPen(TEXT_FAINT)
            painter.setFont(QFont("Microsoft YaHei UI", 10))
            painter.drawText(self.rect(), int(Qt.AlignmentFlag.AlignCenter), "导入素材后开始剪辑")
            return

        self._paint_ruler(painter)
        for index, (track, rect) in enumerate(self._track_rows()):
            self._paint_track(painter, track, rect, index)
            self._paint_clips(painter, track, rect)
        self._paint_captions(painter)
        self._paint_markers(painter)
        self._paint_playhead(painter)

    def _paint_ruler(self, painter: QPainter) -> None:
        duration = self._duration()
        step = max(0.1, self._nice_step())
        painter.setFont(QFont("Consolas", 8))
        tick = 0.0
        while tick <= duration + step:
            x = self._x(tick)
            if TRACK_HEADER - 1 <= x <= self.width():
                painter.setPen(QPen(STROKE, 1))
                painter.drawLine(int(x), RULER - 5, int(x), RULER)
                painter.setPen(TEXT_FAINT)
                painter.drawText(
                    QRectF(x + 4, 2, 90, 16),
                    int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                    short_time(tick),
                )
            tick += step

    def _track_buttons(self, rect: QRectF) -> dict[str, QRectF]:
        """The mute, solo and lock squares on a track's header."""
        top = rect.top() + 9
        return {
            "mute": QRectF(38, top, 17, 15),
            "solo": QRectF(58, top, 17, 15),
            "lock": QRectF(78, top, 17, 15),
        }

    def _nice_step(self) -> float:
        pps = self._pps()
        for step in (0.04, 0.1, 0.2, 0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 1800, 3600):
            if step * pps >= 74:
                return step
        return 7200.0

    def _paint_track(self, painter: QPainter, track, rect: QRectF, index: int) -> None:
        lane = rect.adjusted(TRACK_HEADER, 2, -8, -2)
        painter.fillRect(lane, LANE if index % 2 == 0 else LANE_ALT)
        painter.fillRect(QRectF(0, rect.top(), TRACK_HEADER - 1, rect.height()), PANEL)
        painter.setPen(QPen(STROKE, 1))
        painter.drawLine(0, rect.bottom() + 1, self.width(), rect.bottom() + 1)

        painter.setPen(TEXT_DIM if not track.hidden else TEXT_FAINT)
        painter.setFont(QFont("Consolas", 10, QFont.Weight.DemiBold))
        label = track.name or ("V" if track.is_video else "A")
        painter.drawText(QRectF(12, rect.top() + 6, 24, 18), int(Qt.AlignmentFlag.AlignLeft), label)
        self._paint_track_buttons(painter, track, rect)
        if self.meters is not None and not track.is_video:
            paint_meter(
                painter,
                QRectF(TRACK_HEADER - 9, rect.top() + 7, 5, max(6.0, rect.height() - 12)),
                self.meters.tracks.get(track.id, Reading()),
            )

    def _paint_track_buttons(self, painter: QPainter, track, rect: QRectF) -> None:
        """Mute, solo and lock, as small squares on every track header."""
        for name, box in self._track_buttons(rect).items():
            on = {"mute": track.muted, "solo": track.solo, "lock": track.locked}[name]
            painter.setPen(QPen(STROKE if not on else TEXT, 1))
            painter.setBrush(WELL if on else QColor(0, 0, 0, 0))
            painter.drawRoundedRect(box, 3, 3)
            if name == "lock":
                self._paint_lock(painter, box, on)
                continue
            painter.setPen(TEXT if on else TEXT_FAINT)
            painter.setFont(QFont("Microsoft YaHei UI", 8, QFont.Weight.DemiBold))
            painter.drawText(
                box, int(Qt.AlignmentFlag.AlignCenter), "M" if name == "mute" else "S"
            )

    def _paint_lock(self, painter: QPainter, box: QRectF, on: bool) -> None:
        """A padlock, drawn rather than typed."""
        centre = box.center()
        body = QRectF(centre.x() - 3.5, centre.y() - 0.5, 7, 5.5)
        painter.setPen(QPen(TEXT if on else TEXT_FAINT, 1))
        painter.setBrush(TEXT if on else QColor(0, 0, 0, 0))
        painter.drawRoundedRect(body, 1.2, 1.2)
        painter.setBrush(QColor(0, 0, 0, 0))
        painter.drawArc(
            QRectF(centre.x() - 2.6, centre.y() - 5.4, 5.2, 6.0),
            int(0 * 16),
            int(180 * 16),
        )

    def _clip_color(self, clip: Clip, track, selected: bool) -> QColor:
        if selected:
            return CLIP_SELECTED
        if clip.kind == CLIP_AUDIO:
            return CLIP_TYPE_AUDIO
        if clip.kind == CLIP_TEXT:
            return CLIP_TYPE_TEXT
        if clip.kind == CLIP_SOLID:
            return CLIP_TYPE_SOLID
        return CLIP_TYPE_VIDEO

    def _paint_clips(self, painter: QPainter, track, rect: QRectF) -> None:
        if not self.project:
            return
        for clip in self.project.clips_on(track.id):
            left = self._x(clip.start)
            right = self._x(clip.end)
            if right < TRACK_HEADER or left > self.width():
                continue
            clip_rect = QRectF(left + 0.5, rect.top() + 6, max(2.0, right - left - 1), rect.height() - 14)
            selected = clip.id in self.selected_ids
            painter.setBrush(self._clip_color(clip, track, selected))
            painter.setPen(QPen(SELECTION if selected else STROKE, 1.5 if selected else 1.0))
            painter.drawRoundedRect(clip_rect, 4, 4)

            if clip_rect.width() < 12:
                continue
            painter.save()
            rounded = QPainterPath()
            rounded.addRoundedRect(clip_rect, 4, 4)
            painter.setClipPath(rounded)
            pictured = (
                self.show_thumbnails
                and clip.kind in (CLIP_VIDEO, CLIP_IMAGE)
                and clip_rect.height() > 24
            )
            if pictured:
                self._paint_filmstrip(painter, clip, clip_rect)
            self._paint_waveform(painter, clip, clip_rect)
            asset = self.project.asset(clip.asset_id)
            if pictured:
                # Keep the name readable over the pictures.
                painter.fillRect(
                    QRectF(clip_rect.left(), clip_rect.top(), clip_rect.width(), 18),
                    QColor(0, 0, 0, 130),
                )
                if clip_rect.height() > 38:
                    painter.fillRect(
                        QRectF(clip_rect.left(), clip_rect.bottom() - 17, clip_rect.width(), 17),
                        QColor(0, 0, 0, 130),
                    )
            label = asset.name if asset else ("文字" if clip.kind == CLIP_TEXT else "色块")
            painter.setPen(CLIP_INK)
            painter.setFont(QFont("Microsoft YaHei UI", 9, QFont.Weight.DemiBold))
            painter.drawText(
                QRectF(clip_rect.left() + 7, clip_rect.top() + 2, max(4.0, clip_rect.width() - 12), 15),
                int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                label,
            )
            if clip_rect.height() > 38:
                painter.setPen(CLIP_INK_DIM)
                painter.setFont(QFont("Consolas", 8))
                details = f"{format_time(clip.source_start, False)} → {format_time(clip.source_end, False)}"
                if abs(clip.speed - 1.0) > EPSILON:
                    details += f"  {clip.speed:.2f}x"
                if clip.freeze:
                    details += "  冻结"
                if clip.reversed:
                    details += "  倒放"
                painter.drawText(
                    QRectF(clip_rect.left() + 7, clip_rect.top() + 17, clip_rect.width() - 12, 14),
                    int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop),
                    details,
                )

            if clip.fade_in > EPSILON:
                span = min(clip.fade_in * self._pps(), clip_rect.width())
                painter.setPen(QPen(QColor(242, 242, 240, 200), 1.2))
                painter.setBrush(QColor(255, 255, 255, 40))
                painter.drawPolygon(
                    QPolygonF(
                        [
                            QPointF(clip_rect.left(), clip_rect.bottom()),
                            QPointF(clip_rect.left() + span, clip_rect.top()),
                            QPointF(clip_rect.left(), clip_rect.top()),
                        ]
                    )
                )
            if clip.fade_out > EPSILON:
                span = min(clip.fade_out * self._pps(), clip_rect.width())
                painter.setPen(QPen(QColor(242, 242, 240, 200), 1.2))
                painter.setBrush(QColor(255, 255, 255, 40))
                painter.drawPolygon(
                    QPolygonF(
                        [
                            QPointF(clip_rect.right() - span, clip_rect.top()),
                            QPointF(clip_rect.right(), clip_rect.bottom()),
                            QPointF(clip_rect.right(), clip_rect.top()),
                        ]
                    )
                )
            painter.restore()

            if clip.transition_in is not None:
                painter.setBrush(ACCENT)
                painter.setPen(Qt.PenStyle.NoPen)
                size = 6
                painter.drawPolygon(
                    QPolygonF(
                        [
                            QPointF(clip_rect.left(), clip_rect.top()),
                            QPointF(clip_rect.left() + size, clip_rect.top()),
                            QPointF(clip_rect.left(), clip_rect.top() + size),
                        ]
                    )
                )
            if self._snap_hint is not None and selected:
                painter.setPen(QPen(SNAP, 1, Qt.PenStyle.DashLine))
                painter.drawLine(
                    QPointF(self._x(self._snap_hint), rect.top()),
                    QPointF(self._x(self._snap_hint), rect.bottom()),
                )

    def _paint_filmstrip(self, painter: QPainter, clip: Clip, clip_rect: QRectF) -> None:
        """Frames from across the clip, side by side like a contact sheet (port of drawFilmstrip)."""
        if not self.project:
            return
        asset = self.project.asset(clip.asset_id)
        if asset is None or not asset.path or asset.width <= 0 or asset.height <= 0:
            return
        pps = self._pps()
        if pps <= 0:
            return
        tile = max(24.0, clip_rect.height() * asset.width / asset.height)
        visible_left = max(clip_rect.left(), TRACK_HEADER)
        visible_right = min(clip_rect.right(), self.width())
        if visible_right - visible_left < 2:
            return
        top = clip_rect.top()
        height = clip_rect.height()
        drawn = 0
        painter.setOpacity(0.88)
        if clip.kind == CLIP_IMAGE:
            # A photo is one picture: repeat it across the clip (as on the Mac).
            first = math.floor((visible_left - clip_rect.left()) / tile)
            last = math.ceil((visible_right - clip_rect.left()) / tile)
            for index in range(int(first), int(last) + 1):
                if drawn >= MAX_TILES:
                    break
                x = clip_rect.left() + index * tile
                self._draw_frame(painter, clip, asset, clip.source_start, x, top, tile, height)
                drawn += 1
        elif clip.is_ramped:
            # A ramp plays the file unevenly: sample the timeline instead of the source.
            first = math.floor((visible_left - clip_rect.left()) / tile)
            last = math.ceil((visible_right - clip_rect.left()) / tile)
            for index in range(int(first), int(last) + 1):
                if drawn >= MAX_TILES:
                    break
                x = clip_rect.left() + index * tile
                moment = clip.start + (x + tile / 2 - clip_rect.left()) / pps
                source = clip.source_time(min(max(moment, clip.start), clip.end))
                self._draw_frame(painter, clip, asset, source, x, top, tile, height)
                drawn += 1
        else:
            # Source seconds per tile: the smallest power of two that keeps tiles a thumbnail wide.
            speed = max(clip.speed, 0.01)
            step = step_for(clip.speed, pps, tile)
            tile = step / speed * pps  # frames sit `step` of source apart, so each is this wide
            first = math.floor(
                (clip.source_start + (visible_left - clip_rect.left()) / pps * speed) / step
            )
            last = math.ceil(
                (clip.source_start + (visible_right - clip_rect.left()) / pps * speed) / step
            )
            for k in range(int(first), int(last) + 1):
                if drawn >= MAX_TILES:
                    break
                source = k * step
                x = clip_rect.left() + (source - clip.source_start) / speed * pps
                self._draw_frame(painter, clip, asset, source, x, top, tile, height)
                drawn += 1
        painter.setOpacity(1.0)

    def _draw_frame(self, painter: QPainter, clip: Clip, asset, source: float, x: float,
                    top: float, tile: float, height: float) -> None:
        if clip.freeze:
            source = clip.source_start
        shown = asset.duration - source if clip.reversed else source
        sample = min(max(0.0, shown), max(0.0, asset.duration - 0.05))
        pixmap = self.filmstrip.image(asset.id, asset.path, sample)
        if pixmap is None:
            return
        painter.drawPixmap(
            QRectF(x, top, max(1.0, tile - 1), height), pixmap, QRectF(pixmap.rect())
        )

    def _paint_waveform(self, painter: QPainter, clip: Clip, clip_rect: QRectF) -> None:
        """The audio peaks of an audio clip, mapped through its trims and speed."""
        if clip.kind != CLIP_AUDIO:
            return
        peaks = self.waveforms.get(clip.asset_id)
        if not peaks or clip_rect.width() < 6:
            return
        center = clip_rect.center().y() + 6
        half = max(2.0, (clip_rect.height() - 30) / 2)
        painter.setPen(QPen(QColor("#4E9C74"), 1))
        x = clip_rect.left() + 1
        step = 2
        while x < clip_rect.right() - 1:
            time = min(max(self._time(x), clip.start), clip.end)
            index = int(clip.source_time(time) * PEAKS_PER_SECOND)
            level = peaks[index] if 0 <= index < len(peaks) else 0.0
            height = max(0.6, min(1.0, level) * half)
            painter.drawLine(QPointF(x, center - height), QPointF(x, center + height))
            x += step

    # -- captions ----------------------------------------------------------
    def _caption_rect(self) -> QRectF:
        return QRectF(0, max(RULER, self.height() - CAPTION_ROW - 4), self.width(), CAPTION_ROW)

    def _caption_at(self, x: float) -> int | None:
        if not self.project:
            return None
        time = self._time(x)
        for index, block in enumerate(self.project.captions):
            if block.start - EPSILON <= time <= block.end:
                return index
        return None

    def _paint_captions(self, painter: QPainter) -> None:
        if not self.project:
            return
        rect = self._caption_rect()
        painter.fillRect(rect, PANEL)
        painter.setPen(QPen(STROKE, 1))
        painter.drawLine(0, int(rect.top()), self.width(), int(rect.top()))
        painter.setPen(TEXT_DIM)
        painter.setFont(QFont("Microsoft YaHei UI", 8))
        painter.drawText(
            QRectF(14, rect.top() + 6, 90, 18), int(Qt.AlignmentFlag.AlignLeft), "字幕"
        )
        lane = rect.adjusted(TRACK_HEADER, 3, -8, -3)
        painter.fillRect(lane, LANE)
        for index, block in enumerate(self.project.captions):
            left = self._x(block.start)
            right = self._x(block.end)
            if right < TRACK_HEADER or left > self.width():
                continue
            box = QRectF(left + 1, lane.top() + 1, max(2.0, right - left - 2), lane.height() - 2)
            selected = index == self.caption_index
            painter.setBrush(QColor("#3C2E14") if selected else QColor("#2A2113"))
            painter.setPen(QPen(ACCENT if selected else QColor("#4A3A1A"), 1.4 if selected else 1.0))
            painter.drawRoundedRect(box, 3, 3)
            if box.width() > 16:
                painter.save()
                painter.setClipRect(box)
                painter.setPen(QColor("#FFD640"))
                painter.setFont(QFont("Microsoft YaHei UI", 8))
                painter.drawText(
                    box.adjusted(5, 0, -4, 0),
                    int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                    block.text,
                )
                painter.restore()

    def _paint_markers(self, painter: QPainter) -> None:
        if not self.project:
            return
        painter.setPen(QPen(QColor("#F0B429"), 1))
        for marker in self.project.markers:
            x = self._x(marker)
            if TRACK_HEADER <= x <= self.width():
                painter.drawLine(int(x), RULER, int(x), RULER + 8)

    def _paint_playhead(self, painter: QPainter) -> None:
        x = self._x(self.position)
        if x < TRACK_HEADER - 2:
            return
        painter.setPen(QPen(ACCENT, 1.4))
        painter.drawLine(int(x), 0, int(x), self.height())
        painter.setBrush(ACCENT)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawPolygon(
            QPolygonF(
                [QPointF(x - 5, 0), QPointF(x + 5, 0), QPointF(x + 5, 6), QPointF(x, 11), QPointF(x - 5, 6)]
            )
        )

    # -- interaction -------------------------------------------------------
    def _toggle_track(self, track, name: str) -> None:
        """The header's mute, solo and lock squares, an undoable edit."""
        self.beginEdit.emit()
        if name == "mute":
            track.muted = not track.muted
        elif name == "solo":
            track.solo = not track.solo
        else:
            track.locked = not track.locked
        self.projectChanged.emit()
        self.update()

    def _edge_hit(self, clip: Clip, x: float) -> str | None:
        left = self._x(clip.start)
        right = self._x(clip.end)
        if abs(x - left) <= HANDLE:
            return "head"
        if abs(x - right) <= HANDLE:
            return "tail"
        return None

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802 - Qt API
        if not self.project:
            return
        pos = event.position()
        if event.button() == Qt.MouseButton.RightButton:
            if self._caption_rect().contains(pos):
                index = self._caption_at(pos.x())
                if index is not None:
                    self.caption_index = index
                    self.update()
                    self.captionDeleteRequested.emit(index)
            return
        if event.button() != Qt.MouseButton.LeftButton:
            return
        if self._caption_rect().contains(pos):
            self.caption_index = self._caption_at(pos.x())
            self.update()
            return
        if pos.y() <= RULER:
            self._drag_mode = "scrub"
            self.scrubStarted.emit()
            self.seekRequested.emit(max(0.0, min(self._time(pos.x()), self.project.duration)))
            return

        if pos.x() < TRACK_HEADER:
            track, rect = self._row_at(pos.y())
            if track is not None:
                for name, box in self._track_buttons(rect).items():
                    if box.contains(pos):
                        self._toggle_track(track, name)
                        return

        clip = self._clip_at(pos.x(), pos.y())
        track, rect = self._row_at(pos.y())
        if clip is None:
            if not (event.modifiers() & Qt.KeyboardModifier.ShiftModifier):
                self.selected_ids.clear()
                self.selectionChanged.emit([])
            self._drag_mode = "scrub"
            self.scrubStarted.emit()
            self.seekRequested.emit(max(0.0, min(self._time(pos.x()), self.project.duration)))
            self.update()
            return

        if track is not None and track.locked:
            self.message.emit("该轨道已锁定")
            return

        if self.tool == "cut":
            time = max(0.0, min(self._time(pos.x()), self.project.duration))
            self.seekRequested.emit(time)
            self.requestSplit.emit(clip.id)
            return

        if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            self.selected_ids.symmetric_difference_update({clip.id})
        elif clip.id not in self.selected_ids:
            self.selected_ids = {clip.id}
        self.selectionChanged.emit(sorted(self.selected_ids))

        edge = self._edge_hit(clip, pos.x())
        self._drag_clip = clip.id
        self._drag_track = clip.track_id
        self._drag_origin = clip.start
        self._drag_offset = self._time(pos.x()) - clip.start
        self._drag_mode = "trim-head" if edge == "head" else "trim-tail" if edge == "tail" else "move"
        self._pending_checkpoint = True
        # Sticky edges: whatever touches the edge being trimmed moves with it.
        self._sticky_partners = []
        if self.sticky and edge in ("head", "tail"):
            self._sticky_edge = clip.start if edge == "head" else clip.end
            touching = clip.end if edge == "head" else clip.start
            self._sticky_partners = [
                other
                for other in self.project.clips_on(clip.track_id)
                if other.id != clip.id and abs(touching - (other.end if edge == "head" else other.start)) < 0.02
            ]
        self.update()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802 - Qt API
        pos = event.position()
        if not self.project:
            return
        if self._drag_mode is None:
            clip = self._clip_at(pos.x(), pos.y())
            if self.tool == "cut":
                self.setCursor(
                    Qt.CursorShape.CrossCursor if clip is not None else Qt.CursorShape.ArrowCursor
                )
                return
            if clip is not None:
                edge = self._edge_hit(clip, pos.x())
                self.setCursor(
                    Qt.CursorShape.SizeHorCursor if edge else Qt.CursorShape.OpenHandCursor
                )
            elif pos.y() <= RULER:
                self.setCursor(Qt.CursorShape.PointingHandCursor)
            else:
                self.setCursor(Qt.CursorShape.ArrowCursor)
            if self.skimming and pos.x() > TRACK_HEADER and pos.y() > RULER:
                self.skimRequested.emit(max(0.0, min(self._time(pos.x()), self._duration())))
            return
        if self._drag_mode == "scrub":
            self.seekRequested.emit(max(0.0, min(self._time(pos.x()), self.project.duration)))
            return
        if not self._drag_clip:
            return

        clip = self.project.clip(self._drag_clip)
        if clip is None:
            return
        if self._pending_checkpoint:
            self.beginEdit.emit()
            self._pending_checkpoint = False

        time = self._time(pos.x())
        threshold = 8 / max(self._pps(), 0.001)
        if self._drag_mode == "move":
            start = max(0.0, time - self._drag_offset)
            if self.snapping:
                snapped = self.project.snap(start, threshold)
                self._snap_hint = snapped if abs(snapped - start) > EPSILON else None
                start = snapped
                snapped_end = self.project.snap(start + clip.duration, threshold)
                if abs(snapped_end - (start + clip.duration)) > EPSILON and snapped_end - clip.duration >= 0:
                    start = snapped_end - clip.duration
            else:
                self._snap_hint = None
            clip.start = start
            track, _ = self._row_at(pos.y())
            if track is not None and track.kind == ("audio" if clip.kind == CLIP_AUDIO else "video"):
                clip.track_id = track.id
            if clip.link_id:
                linked = self.project.audio_clip_for(clip)
                if linked is not None and track is not None and track.is_video:
                    linked.start = start
        elif self._drag_mode == "trim-head":
            low, high = self.project.trim_limit(clip.id, "head")
            target = max(low, min(time, high))
            if self.snapping:
                snapped = self.project.snap(target, threshold)
                self._snap_hint = snapped if abs(snapped - target) > EPSILON else None
                target = max(low, min(snapped, high))
            else:
                self._snap_hint = None
            clip.trim_head(max(0.0, target))
        elif self._drag_mode == "trim-tail":
            low, high = self.project.trim_limit(clip.id, "tail")
            target = max(low, min(time, high))
            if self.snapping:
                snapped = self.project.snap(target, threshold)
                self._snap_hint = snapped if abs(snapped - target) > EPSILON else None
                target = max(low, min(snapped, high))
            else:
                self._snap_hint = None
            clip.trim_tail(max(low, target))
        if self.sticky and self._drag_mode in ("trim-head", "trim-tail") and self._sticky_partners:
            edge_time = clip.start if self._drag_mode == "trim-head" else clip.end
            delta = edge_time - self._sticky_edge
            if abs(delta) > EPSILON:
                for partner in self._sticky_partners:
                    partner.start = max(0.0, partner.start + delta)
                self._sticky_edge = edge_time
        self.projectChanged.emit()
        self.update()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802 - Qt API
        del event
        if self._drag_mode == "scrub":
            self.scrubFinished.emit()
        if self._drag_mode in ("trim-head", "trim-tail") and self._drag_clip:
            clip = self.project.clip(self._drag_clip) if self.project else None
            if clip is not None and clip.duration <= 1e-4:
                clip.duration = 1.0 / max(self.project.fps, 1)
        self._drag_mode = None
        self._drag_clip = None
        self._pending_checkpoint = False
        self._snap_hint = None
        self._sticky_partners = []
        self.update()

    def leaveEvent(self, event) -> None:  # noqa: N802 - Qt API
        if self.skimming:
            self.skimEnded.emit()
        super().leaveEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:  # noqa: N802 - Qt API
        pos = event.position()
        if self._caption_rect().contains(pos):
            index = self._caption_at(pos.x())
            if index is not None:
                self.caption_index = index
                self.update()
                self.captionEditRequested.emit(index)
            return
        clip = self._clip_at(pos.x(), pos.y())
        if clip is not None:
            self.seekRequested.emit(clip.start)

    def wheelEvent(self, event: QWheelEvent) -> None:  # noqa: N802 - Qt API
        delta = event.angleDelta().y()
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self._zoom_at(self.position, 1.15 if delta > 0 else 1 / 1.15)
        else:
            if self.zoom <= 1.001:
                super().wheelEvent(event)
                return
            self.view_start -= delta / max(self._pps(), 1) * 0.6
            self._clamp_view()
            self.update()
        event.accept()

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt API
        key = event.key()
        if key == Qt.Key.Key_Plus or key == Qt.Key.Key_Equal:
            self.zoom_in()
        elif key == Qt.Key.Key_Minus:
            self.zoom_out()
        else:
            super().keyPressEvent(event)
