"""自动成片的可视化演出（移植 mac 的 MagicShow）：几只"手"在时间线上分阶段把片子剪出来。

四个阶段（和 mac 一样）：V2 铺粗剪 → 刀切头尾 → 拖到 V1 → 收尾（同期声、音乐、标题）。
右上角有 暂停 / 完成 两个胶囊按钮；Esc 立刻结束；空格暂停或继续。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import QWidget

from . import theme
from .auto import Decision
from .model import Project
from .timeline import RULER, TRACK_HEADER

HANDS = (
    ("Magic 1", "#7FD1FF"),
    ("Magic 2", "#FFC46B"),
    ("Magic 3", "#A6E3A1"),
)
ROUGH_STEP = 0.16
ROUGH_LENGTH = 0.15
TRIM_STEP = 0.10
TRIM_LENGTH = 0.11
MOVE_STEP = 0.13
MOVE_LENGTH = 0.15
SOUND_STEP = 0.09
SOUND_LENGTH = 0.10
TAIL = 0.5

PHASES = {
    "rough": "粗剪到 V2",
    "trim": "切掉头尾",
    "move": "落到 V1",
    "sound": "接同期声",
    "music": "配乐",
    "title": "标题",
}


@dataclass
class Task:
    kind: str  # rough | trim | move | sound | music | title
    start: float
    duration: float
    hand: int
    track_id: str
    at: float
    length: float
    from_track_id: str | None = None
    label: str = ""


def build_tasks(project: Project, decision: Decision) -> list[Task]:
    """把已经剪好的时间线拆成四段演出脚本。"""
    video = project.video_tracks()
    audio = project.audio_tracks()
    if not video:
        return []
    v1 = video[0].id
    v2 = video[1].id if len(video) > 1 else v1
    shots = project.clips_on(v1)
    tasks: list[Task] = []
    clock = 0.12
    # 1 粗剪：全部先落在 V2
    for index, clip in enumerate(shots):
        tasks.append(Task("rough", clock, ROUGH_LENGTH, index % len(HANDS), v2, clip.start, clip.duration))
        clock += ROUGH_STEP
    # 2 切头尾
    clock += 0.12
    for index, clip in enumerate(shots):
        tasks.append(Task("trim", clock, TRIM_LENGTH, index % len(HANDS), v2, clip.start, clip.duration))
        clock += TRIM_STEP
    # 3 拖到 V1
    clock += 0.12
    for index, clip in enumerate(shots):
        tasks.append(
            Task("move", clock, MOVE_LENGTH, index % len(HANDS), v1, clip.start, clip.duration, from_track_id=v2)
        )
        clock += MOVE_STEP
    # 4 同期声
    if audio:
        clock += 0.08
        for index, clip in enumerate(shots):
            sound = next(
                (item for item in project.clips_on(audio[0].id) if abs(item.start - clip.start) < 0.02),
                None,
            )
            if sound is None:
                continue
            tasks.append(
                Task("sound", clock, SOUND_LENGTH, (index + 1) % len(HANDS), audio[0].id, sound.start, sound.duration)
            )
            clock += SOUND_STEP
    if decision.music is not None and len(audio) > 2:
        music_clip = next(
            (item for item in project.clips_on(audio[2].id) if item.asset_id == decision.music.asset.id),
            None,
        )
        if music_clip is not None:
            tasks.append(Task("music", clock + 0.08, 0.44, 0, audio[2].id, music_clip.start, music_clip.duration))
            clock += 0.42
    if decision.title and len(video) > 1:
        title = next((item for item in project.clips_on(video[1].id) if item.kind == "text"), None)
        if title is not None:
            tasks.append(Task("title", clock + 0.08, 0.55, 1, video[1].id, title.start, title.duration, label=decision.title))
            clock += 0.5
    return tasks


class MagicShow(QWidget):
    """时间线上的一层动画：多只手 + 分阶段把片子剪出来。"""

    def __init__(
        self,
        timeline,
        project: Project,
        decision: Decision,
        on_finish: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(timeline)
        self.timeline = timeline
        self.project = project
        self.decision = decision
        self.on_finish = on_finish
        self.tasks = build_tasks(project, decision)
        self.total = (max((task.start + task.duration for task in self.tasks), default=0.0) + TAIL) or 1.0
        self.elapsed = 0.0
        self._done = False
        self._paused = False
        self.colours = theme.palette()
        self._pause_rect = QRectF()
        self._finish_rect = QRectF()
        self._timer = QTimer(self)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._tick)
        self.setGeometry(timeline.rect())
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    # -- 播放控制 -----------------------------------------------------------
    def start(self) -> None:
        self.setGeometry(self.timeline.rect())
        self.show()
        self.raise_()
        self.setFocus()
        self._timer.start()

    def _tick(self) -> None:
        if self._paused:
            return
        self.elapsed += self._timer.interval() / 1000.0
        if self.timeline.rect() != self.geometry():
            self.setGeometry(self.timeline.rect())
        if self.elapsed >= self.total:
            self.finish_now()
            return
        self.update()

    def toggle_pause(self) -> None:
        self._paused = not self._paused
        self.update()

    def finish_now(self) -> None:
        """演完（或用户点了一下跳过）：收起覆盖层，露出真正的时间线。"""
        if self._done:
            return
        self._done = True
        self._timer.stop()
        self.hide()
        self.deleteLater()
        if self.on_finish is not None:
            self.on_finish()

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt API
        point = event.position()
        if self._pause_rect.contains(point):
            self.toggle_pause()
            return
        if self._finish_rect.contains(point):
            self.finish_now()
            return
        self.finish_now()

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt API
        if event.key() == Qt.Key.Key_Space:
            self.toggle_pause()
            return
        if event.key() in (Qt.Key.Key_Escape, Qt.Key.Key_Return):
            self.finish_now()
            return
        super().keyPressEvent(event)

    # -- 画面 ---------------------------------------------------------------
    def _row_of(self, track_id: str | None) -> QRectF | None:
        if not track_id:
            return None
        for track, rect in self.timeline._track_rows():
            if track.id == track_id:
                return rect
        return None

    def _ease(self, value: float) -> float:
        value = max(0.0, min(1.0, value))
        return 1.0 - (1.0 - value) ** 3

    def _colour_for(self, kind: str) -> QColor:
        key = {"sound": "audio", "music": "audio", "title": "text_clip"}.get(kind, "video")
        return QColor(self.colours.get(key, "#3A5A80"))

    def _phase_now(self) -> str:
        current = "rough"
        for task in self.tasks:
            if self.elapsed >= task.start:
                current = task.kind
        return current

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt API
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(
            QRectF(TRACK_HEADER, RULER, self.width() - TRACK_HEADER, self.height() - RULER),
            QColor(self.colours["panel"]),
        )
        for task in self.tasks:
            if self.elapsed < task.start:
                continue
            progress = min(1.0, (self.elapsed - task.start) / max(0.01, task.duration))
            row = self._row_of(task.track_id)
            if row is None:
                continue
            # 拖到 V1 的那一段：从 V2 的行滑到 V1 的行
            if task.from_track_id:
                source_row = self._row_of(task.from_track_id)
                if source_row is not None:
                    shift = (source_row.top() - row.top()) * (1.0 - self._ease(progress))
                    row = QRectF(row.left(), row.top() + shift, row.width(), row.height())
            left = self.timeline._x(task.at)
            right = self.timeline._x(task.at + task.length)
            if right - left < 2:
                continue
            lane = QRectF(left, row.top() + 3, right - left, row.height() - 6)
            outline = QPen(QColor(self.colours["text_faint"]))
            outline.setStyle(Qt.PenStyle.DashLine)
            painter.setPen(outline)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(lane, 5, 5)
            if progress <= 0.02:
                continue
            colour = self._colour_for(task.kind)
            if task.kind == "trim":
                shown = lane
            else:
                shown = QRectF(
                    lane.left(),
                    lane.top(),
                    max(3.0, lane.width() * self._ease(progress * 1.15)),
                    lane.height(),
                )
            colour.setAlpha(235 if progress >= 1 else 170)
            painter.setPen(QPen(QColor(255, 255, 255, 90), 1))
            painter.setBrush(colour)
            painter.drawRoundedRect(shown, 5, 5)
            if task.kind == "trim":
                # 一刀切开：切点从尾部往里收一点，像把多余的帧剪掉
                cut_x = lane.right() - 10 * self._ease(progress)
                painter.setPen(QPen(QColor(255, 255, 255, 220), 2))
                painter.drawLine(QPointF(cut_x, lane.top()), QPointF(cut_x, lane.bottom()))
            if task.kind == "title":
                painter.setPen(QColor("#F2F2F0"))
                painter.setFont(QFont("Microsoft YaHei UI", 9))
                painter.drawText(shown.adjusted(8, 0, -6, 0), int(Qt.AlignmentFlag.AlignVCenter), task.label)
            elif progress >= 1 and task.kind in ("rough", "move", "music"):
                painter.setPen(QColor(255, 255, 255, 120))
                painter.setFont(QFont("Consolas", 8))
                painter.drawText(shown.adjusted(7, 0, -6, 0), int(Qt.AlignmentFlag.AlignVCenter), f"{task.length:.1f}s")
            self._paint_hand(painter, task, row, lane, progress)
        self._paint_caption(painter)
        painter.end()

    def _paint_hand(self, painter: QPainter, task: Task, row: QRectF, lane: QRectF, progress: float) -> None:
        name, colour = HANDS[task.hand % len(HANDS)]
        eased = self._ease(min(1.0, progress * 2.6))
        start = QPointF(max(TRACK_HEADER + 6, lane.left() - 80), row.center().y())
        end = QPointF(lane.left() + lane.width() * max(0.06, min(1.0, progress * 1.15)), row.center().y())
        point = QPointF(
            start.x() + (end.x() - start.x()) * eased,
            start.y() + (end.y() - start.y()) * eased,
        )
        for trail in (0.16, 0.1, 0.05):
            ghost = QPointF(point.x() - 26 * trail, point.y() - 10 * trail)
            fade = QColor(colour)
            fade.setAlpha(int(60 * trail * 4))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(fade)
            painter.drawPolygon(self._arrow(ghost))
        painter.setPen(QPen(QColor("#0A0A0A"), 1.2))
        painter.setBrush(QColor(colour))
        painter.drawPolygon(self._arrow(point))
        painter.setFont(QFont("Microsoft YaHei UI", 7))
        width = painter.fontMetrics().horizontalAdvance(name) + 10
        chip = QRectF(point.x() + 12, point.y() + 18, width, 15)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(0, 0, 0, 190))
        painter.drawRoundedRect(chip, 4, 4)
        painter.setPen(QColor(colour))
        painter.drawText(chip, int(Qt.AlignmentFlag.AlignCenter), name)

    @staticmethod
    def _arrow(point: QPointF) -> QPolygonF:
        return QPolygonF(
            [
                QPointF(point.x(), point.y()),
                QPointF(point.x() + 11, point.y() + 17),
                QPointF(point.x() + 4.5, point.y() + 16),
                QPointF(point.x() + 2, point.y() + 23),
                QPointF(point.x() - 1.5, point.y() + 21.5),
                QPointF(point.x(), point.y() + 14),
                QPointF(point.x() - 5, point.y() + 12),
            ]
        )

    def _paint_caption(self, painter: QPainter) -> None:
        phase = PHASES.get(self._phase_now(), "自动成片")
        text = f"自动成片 · {phase}"
        painter.setFont(QFont("Microsoft YaHei UI", 8))
        width = painter.fontMetrics().horizontalAdvance(text) + 18
        box = QRectF(self.width() - width - 118, RULER + 8, width, 20)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(0, 0, 0, 170))
        painter.drawRoundedRect(box, 5, 5)
        painter.setPen(QColor("#F2F2F0"))
        painter.drawText(box, int(Qt.AlignmentFlag.AlignCenter), text)

        pause_text = "▶ 继续" if self._paused else "⏸ 暂停"
        pause_width = painter.fontMetrics().horizontalAdvance(pause_text) + 18
        self._pause_rect = QRectF(box.right() + 6, box.top(), pause_width, 20)
        painter.setBrush(QColor(0, 0, 0, 170))
        painter.drawRoundedRect(self._pause_rect, 5, 5)
        painter.setPen(QColor("#F2F2F0"))
        painter.drawText(self._pause_rect, int(Qt.AlignmentFlag.AlignCenter), pause_text)

        finish_text = "完成"
        finish_width = painter.fontMetrics().horizontalAdvance(finish_text) + 16
        self._finish_rect = QRectF(self._pause_rect.right() + 6, box.top(), finish_width, 20)
        painter.setBrush(QColor(self.colours["accent"]))
        painter.drawRoundedRect(self._finish_rect, 5, 5)
        painter.setPen(QColor("#0A0A0A"))
        painter.drawText(self._finish_rect, int(Qt.AlignmentFlag.AlignCenter), finish_text)

        bar = QRectF(box.left(), box.bottom() + 4, self._finish_rect.right() - box.left(), 2)
        painter.fillRect(bar, QColor(255, 255, 255, 40))
        painter.fillRect(
            QRectF(bar.left(), bar.top(), bar.width() * min(1.0, self.elapsed / self.total), bar.height()),
            QColor(self.colours["accent"]),
        )
