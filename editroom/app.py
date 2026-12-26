"""Editroom for Windows — main window and application shell."""

from __future__ import annotations

import copy
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from PySide6.QtCore import QEvent, QPoint, QPointF, QRectF, QSettings, QSize, QStringListModel, QThread, QTimer, Qt, QUrl, Signal
from PySide6.QtGui import (
    QAction,
    QActionGroup,
    QCloseEvent,
    QColor,
    QDesktopServices,
    QFont,
    QIcon,
    QKeySequence,
    QPainter,
    QPalette,
    QPen,
    QPixmap,
    QShortcut,
    QTextCursor,
)
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QCompleter,
    QCheckBox,
    QColorDialog,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressDialog,
    QPushButton,
    QScrollArea,
    QSlider,
    QSplitter,
    QStackedWidget,
    QStatusBar,
    QStyledItemDelegate,
    QStyle,
    QTabBar,
    QTextEdit,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
    QWidgetAction,
)

from . import actions as agent_actions
from . import aesthetics
from . import auto
from . import bridge as agent_bridge
from . import icons
from . import improve
from . import magic
from . import preferences
from . import theme
from . import updates
from . import writer
from .beats import BeatError, beats_of_clip, cut_to_beat
from .captions import CaptionError, layout as caption_layout, read_subtitles, transcribe, write_subtitles
from .export import (
    VIDEO_HEIGHTS,
    ExportSettings,
    export_media,
    load_export_settings,
    remembered_export_dir,
    remember_export_dir,
    save_export_settings,
    suggest_output,
)
from .icons import line_icon
from .inspector import Inspector
from .filmstrip import Filmstrip
from .magicshow import MagicShow
from .media import MEDIA_FILTER, MediaError, format_time, media_files_in, probe_media
from .meters import LevelMeterWidget, Meters
from .thumbs import thumbnail
from .waveform import peaks_for
from .model import (
    CLIP_AUDIO,
    CLIP_IMAGE,
    CLIP_SOLID,
    CLIP_TEXT,
    CLIP_VIDEO,
    TRACK_AUDIO,
    CaptionStyle,
    Clip,
    Grade,
    Project,
    TextSpec,
    new_id,
)
from .project_io import load_project, missing_assets, relocate_asset, save_project
from .render import RenderError, build_render_command, find_binary, rendered_duration
from .shortcuts import ACTIONS, ACTION_BY_ID, KeyCombo, ShortcutStore
from .timeline import TimelineWidget, apply_palette
from .workspace import Document

ASSET_ROLE = int(Qt.ItemDataRole.UserRole)
FOLDER_ROLE = int(Qt.ItemDataRole.UserRole) + 1
DETAIL_ROLE = int(Qt.ItemDataRole.UserRole) + 2
DURATION_ROLE = int(Qt.ItemDataRole.UserRole) + 3
SOURCE_FRAME_HEIGHT = 420


def parse_time_entry(text: str, fps: float = 30.0) -> float | None:
    """A typed time as seconds: `5`, `1:05`, `00:01:05.5`, or `00:00:05:12` frames."""
    value = (text or "").strip().replace(",", ".")
    if not value:
        return None
    parts = value.split(":")
    if len(parts) > 4:
        return None
    try:
        numbers = [float(part) for part in parts]
    except ValueError:
        return None
    if len(numbers) == 4:
        hours, minutes, seconds, frames = numbers
        return max(0.0, hours * 3600 + minutes * 60 + seconds + frames / max(1.0, fps))
    seconds = 0.0
    for number in numbers:
        seconds = seconds * 60 + number
    return max(0.0, seconds)


def frame_time(seconds: float, fps: float) -> str:
    """`00:00:17:05`: hours, minutes, seconds and frames, as the Mac's transport shows."""
    rate = max(1, int(round(fps or 30.0)))
    frames = int(round(max(0.0, float(seconds)) * rate))
    hours, rest = divmod(frames, rate * 3600)
    minutes, rest = divmod(rest, rate * 60)
    whole, frame = divmod(rest, rate)
    return f"{hours:02d}:{minutes:02d}:{whole:02d}:{frame:02d}"


def _is_inside(path: str, root: Path) -> bool:
    """Whether a media file lives under a media folder."""
    if not path:
        return False
    try:
        Path(path).resolve().relative_to(root.resolve())
        return True
    except (ValueError, OSError):
        return False

ROOT = Path(__file__).resolve().parents[2]
ICON_PATH = ROOT / "docs" / "icon.png"


def console_python() -> str:
    """子进程要用装齐依赖的解释器：venv 优先，界面本身跑在 pythonw 也能拿到输出。"""
    venv = ROOT / "Windows" / ".venv" / "Scripts" / "python.exe"
    if venv.is_file():
        return str(venv)
    executable = Path(sys.executable)
    console = executable.with_name("python.exe")
    return str(console if console.is_file() else executable)


def delivery_log(line: str) -> None:
    """出片流程的现场记录：pythonw 没有控制台，出错时靠这个文件定位。"""
    try:
        path = Path(tempfile.gettempdir()) / "editroom-delivery.log"
        with path.open("a", encoding="utf-8") as handle:
            handle.write(f"{time.strftime('%H:%M:%S')} {line}\n")
    except OSError:
        pass


class ExportWorker(QThread):
    progress = Signal(float)
    succeeded = Signal(str, float, bool)
    failed = Signal(str)

    def __init__(self, project: Project, output: Path, settings: ExportSettings) -> None:
        super().__init__()
        self.project = project
        self.output = output
        self.settings = settings
        self.cancelled = False

    def run(self) -> None:  # noqa: D401 - QThread entry point
        try:
            result = export_media(
                self.project,
                self.output,
                self.settings,
                on_progress=self.progress.emit,
                should_cancel=lambda: self.cancelled,
            )
        except Exception as exc:  # surfaced in the UI
            self.failed.emit(str(exc))
            return
        self.succeeded.emit(str(result.output), result.duration, result.audio)


class DeliveryWorker(QThread):
    """整库按交付标准出片：批量交给子进程跑，界面线程只收进度。

    deliver() 里有 faster-whisper 和 QPainter 绘制的重活，放进 QThread 会卡死界面，
    所以整批丢给 `python -m editroom.delivery_job` 子进程，逐行读它打印的事件。
    """

    progress = Signal(int, int, str)
    exported = Signal(str, str, object)
    failed = Signal(str)
    finished_all = Signal()

    def __init__(
        self,
        assets: list,
        folder: Path,
        remote: dict | None = None,
        seconds: float | None = None,
    ) -> None:
        super().__init__()
        self.assets = list(assets)
        self.folder = Path(folder)
        self.remote = dict(remote or {})
        self.seconds = seconds
        self.stopped = False
        self.process: subprocess.Popen | None = None

    def stop(self) -> None:
        """关窗/取消时把子进程一起收掉。"""
        self.stopped = True
        process = self.process
        if process is not None and process.poll() is None:
            process.kill()

    def run(self) -> None:  # noqa: D401 - QThread entry point
        delivery_log(f"worker run：{len(self.assets)} 条 → {self.folder}")
        job = {
            "assets": [{"name": asset.name, "path": str(asset.path)} for asset in self.assets],
            "folder": str(self.folder),
            "seconds": self.seconds,
            "remote": self.remote or None,
        }
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8"
        )
        try:
            json.dump(job, handle, ensure_ascii=False)
            handle.close()
            self.progress.emit(0, len(self.assets), "准备出片")
            self._spawn(Path(handle.name))
        except Exception as error:  # noqa: BLE001 - 线程里出错也得让界面知道
            delivery_log(f"worker 出错：{type(error).__name__}: {error}")
            self.failed.emit(f"出片任务出错：{error}")
        finally:
            try:
                Path(handle.name).unlink()
            except OSError:
                pass
            self.finished_all.emit()

    def _spawn(self, job_path: Path) -> None:
        command = [console_python(), "-m", "editroom.delivery_job", str(job_path)]
        delivery_log("启动子进程：" + " ".join(command))
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        environment = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
        try:
            self.process = subprocess.Popen(
                command,
                cwd=str(ROOT / "Windows"),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=environment,
                creationflags=flags,
            )
        except Exception as error:  # noqa: BLE001 - 起不来就报给界面
            self.failed.emit(f"出片子进程起不来：{error}")
            return
        stream = self.process.stdout
        if stream is not None:
            for line in stream:
                self._event(line.rstrip("\r\n"))
        code = self.process.wait()
        delivery_log(f"子进程退出，代码 {code}")
        if not self.stopped and code:
            self.failed.emit(f"出片子进程异常退出（代码 {code}）")

    def _event(self, line: str) -> None:
        """子进程的一行事件：START / DONE / FAIL，其余日志忽略。"""
        parts = line.split("\t")
        kind = parts[0]
        delivery_log(f"事件 {line}")  # 不截断：DONE 里的验收明细要完整留档
        if kind == "START" and len(parts) >= 4:
            try:
                self.progress.emit(int(parts[1]), int(parts[2]), parts[3])
            except ValueError:
                pass
        elif kind == "DONE" and len(parts) >= 3:
            try:
                data = json.loads("\t".join(parts[2:]))
            except ValueError:
                data = {"summary": "", "failed": []}
            self.exported.emit(
                parts[1], str(data.get("summary") or ""), list(data.get("failed") or [])
            )
        elif kind == "FAIL" and len(parts) >= 3:
            try:
                data = json.loads("\t".join(parts[2:]))
            except ValueError:
                data = {"error": "\t".join(parts[2:])}
            self.failed.emit(f"{parts[1]}：{data.get('error')}")


class ThumbnailWorker(QThread):
    """One JPEG per asset, off the UI thread."""

    ready = Signal(str, str)

    def __init__(self, assets: list) -> None:
        super().__init__()
        self.assets = assets

    def run(self) -> None:  # noqa: D401 - QThread entry point
        for asset in self.assets:
            path = thumbnail(asset.path)
            if path is not None:
                self.ready.emit(asset.id, str(path))


class WaveformWorker(QThread):
    """Audio peaks per asset, decoded once and cached."""

    done = Signal(dict)

    def __init__(self, assets: list) -> None:
        super().__init__()
        self.assets = assets

    def run(self) -> None:  # noqa: D401 - QThread entry point
        data: dict[str, list[float]] = {}
        for asset in self.assets:
            peaks = peaks_for(asset.path)
            if peaks:
                data[asset.id] = peaks
        self.done.emit(data)


class ExportDialog(QDialog):
    def __init__(self, project: Project, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("导出")
        self.setMinimumWidth(380)
        self.settings = ExportSettings(height=min(project.height, 1080))
        layout = QVBoxLayout(self)
        form = QFormLayout()

        self.format_box = QComboBox()
        self.format_box.addItem("MP4 视频", "mp4")
        self.format_box.addItem("WAV 音频", "wav")
        self.format_box.addItem("FCPXML 工程", "fcpxml")
        self.codec_box = QComboBox()
        self.codec_box.addItem("H.264", "h264")
        self.codec_box.addItem("HEVC / H.265", "hevc")
        self.quality_box = QComboBox()
        self.quality_box.addItem("高质量", "high")
        self.quality_box.addItem("网络压缩", "web")
        self.height_box = QComboBox()
        for height in VIDEO_HEIGHTS:
            self.height_box.addItem(f"{height}p", height)
        self.height_box.setCurrentIndex(
            max(0, self.height_box.findData(min(project.height, 1080)))
        )
        self.loudness_box = QComboBox()
        for label, value in (
            ("响度 -14 LUFS（网络）", -14.0),
            ("响度 -16 LUFS（播客）", -16.0),
            ("响度 -23 LUFS（广电）", 23.0 * -1),
            ("不处理", None),
        ):
            self.loudness_box.addItem(label, value)
        self.include_audio = QCheckBox("包含音频")
        self.include_audio.setChecked(True)
        self.include_captions = QCheckBox("烧入字幕")
        self.include_captions.setChecked(bool(project.captions) and not project.captions_hidden)
        self.include_captions.setEnabled(bool(project.captions))
        self.range_only = QCheckBox("只导出入点 / 出点范围")
        self.range_only.setEnabled(project.in_point is not None and project.out_point is not None)
        self.duck_music = QCheckBox("背景音乐躲避人声")
        self.duck_music.setChecked(True)
        self.acceleration_box = QComboBox()
        self.acceleration_box.addItem("GPU 优先（显卡编码 + CPU 同时出力，失败自动回退）", "auto")
        self.acceleration_box.addItem("只用 CPU（兼容性最好）", "cpu")
        self.acceleration_box.addItem("只用 GPU（硬件编码）", "gpu")
        self.path_edit = QLineEdit()
        suggested = suggest_output(project, self.settings)
        remembered = remembered_export_dir()
        self.path_edit.setText(str((remembered / suggested.name) if remembered else suggested))
        browse = QPushButton("浏览…")
        browse.clicked.connect(self._browse_output)
        target_row = QWidget()
        target_layout = QHBoxLayout(target_row)
        target_layout.setContentsMargins(0, 0, 0, 0)
        target_layout.addWidget(self.path_edit, 1)
        target_layout.addWidget(browse)

        form.addRow("格式", self.format_box)
        form.addRow("编码", self.codec_box)
        form.addRow("质量", self.quality_box)
        form.addRow("分辨率", self.height_box)
        form.addRow("导出位置", target_row)
        form.addRow("加速", self.acceleration_box)
        form.addRow("音频", self.include_audio)
        form.addRow("字幕", self.include_captions)
        form.addRow("配乐", self.duck_music)
        form.addRow("响度", self.loudness_box)
        form.addRow(self.range_only)
        layout.addLayout(form)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.format_box.currentIndexChanged.connect(self._sync)
        self._load_memory()

    def _browse_output(self) -> None:
        extension = self.result_settings().extension
        current = Path(self.path_edit.text().strip() or suggest_output(self.project, self.result_settings()))
        path, _ = QFileDialog.getSaveFileName(self, "导出位置", str(current), f"*{extension}")
        if path:
            self.path_edit.setText(path)

    @property
    def output_path(self) -> Path | None:
        text = self.path_edit.text().strip()
        if not text:
            return None
        return Path(text)

    def _load_memory(self) -> None:
        """The last export's choices, so repeat exports are one click."""
        data = load_export_settings()
        if not data:
            return
        for box, key in (
            (self.format_box, "format"),
            (self.codec_box, "codec"),
            (self.quality_box, "quality"),
            (self.height_box, "height"),
            (self.acceleration_box, "acceleration"),
        ):
            index = box.findData(data.get(key))
            if index >= 0:
                box.setCurrentIndex(index)
        if "loudness" in data:
            index = self.loudness_box.findData(data.get("loudness"))
            if index >= 0:
                self.loudness_box.setCurrentIndex(index)
        if "include_audio" in data:
            self.include_audio.setChecked(bool(data["include_audio"]))
        if "include_captions" in data:
            self.include_captions.setChecked(bool(data["include_captions"]))
        if "duck_music" in data:
            self.duck_music.setChecked(bool(data["duck_music"]))
        self._sync()

    def accept(self) -> None:
        save_export_settings(self.result_settings())
        super().accept()

    def _sync(self) -> None:
        is_video = self.format_box.currentData() == "mp4"
        for widget in (self.codec_box, self.quality_box, self.height_box, self.acceleration_box):
            widget.setEnabled(is_video)
        self.include_audio.setEnabled(self.format_box.currentData() != "fcpxml")
        self.include_captions.setEnabled(
            self.include_captions.isEnabled() and self.format_box.currentData() == "mp4"
        )

    def result_settings(self) -> ExportSettings:
        return ExportSettings(
            format=self.format_box.currentData(),
            codec=self.codec_box.currentData(),
            quality=self.quality_box.currentData(),
            height=self.height_box.currentData(),
            include_audio=self.include_audio.isChecked(),
            include_captions=self.include_captions.isChecked(),
            loudness=self.loudness_box.currentData(),
            range_only=self.range_only.isChecked(),
            duck_music=self.duck_music.isChecked(),
            acceleration=self.acceleration_box.currentData(),
        )


class OnboardingCard(QFrame):
    """第一次打开时的三步提示（mac 的引导卡）：点「知道了」之后不再出现。"""

    def __init__(self, parent: QWidget, on_close=None) -> None:
        super().__init__(parent)
        self.on_close = on_close
        palette = theme.palette()
        self.setObjectName("onboarding")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(
            "QFrame#onboarding {"
            f"background: {palette['raised']}; border: 1px solid {palette['field']}; border-radius: 12px; }}"
            "QLabel { background: transparent; }"
        )
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 14)
        layout.setSpacing(8)
        title = QLabel("三步开始")
        title.setStyleSheet(f"color: {palette['text']}; font-size: 15px; font-weight: 600;")
        layout.addWidget(title)
        steps = QLabel(
            "① 把视频拖进窗口，或 文件 → 添加素材文件夹\n"
            "② 按 Ctrl+K 说一句「自动成片 40 秒 竖屏」\n"
            "③ 按 Ctrl+E 导出成片；不满意就 Ctrl+Z 回去"
        )
        steps.setWordWrap(True)
        steps.setStyleSheet(f"color: {palette['text_dim']};")
        layout.addWidget(steps)
        row = QHBoxLayout()
        row.addStretch(1)
        button = QPushButton("知道了")
        button.clicked.connect(self.close_card)
        row.addWidget(button)
        layout.addLayout(row)

    def close_card(self) -> None:
        self.hide()
        if self.on_close is not None:
            self.on_close()

    def show_card(self) -> None:
        self._centre()
        self.show()
        self.raise_()

    def _centre(self) -> None:
        parent = self.parentWidget()
        if parent is None:
            return
        width = max(320, min(430, parent.width() - 48))
        self.resize(width, 170)
        self.move((parent.width() - width) // 2, max(24, (parent.height() - self.height()) // 2))


class MagicDialog(QDialog):
    """Magic：一边说一边改。做成非模态工具窗，开着它也能看时间线。"""

    def __init__(self, window: "MainWindow") -> None:
        super().__init__(window)
        self.window = window
        self.settings = window._settings
        self.setWindowTitle("Magic · 用一句话剪辑")
        self.setWindowModality(Qt.WindowModality.NonModal)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, False)
        # mac 的 Popover：无标题栏、贴着 Magic 按钮、点到外面就收起。
        self.setWindowFlags(Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setMinimumWidth(460)
        palette = theme.palette()
        self.setStyleSheet(
            f"QDialog {{ background: {palette['panel']}; border: 1px solid {palette['field']};"
            f" border-radius: 10px; }}"
        )
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        head = QHBoxLayout()
        head.setSpacing(6)
        title = QLabel("Magic")
        title.setStyleSheet(f"color: {palette['text']}; font-size: 13px; font-weight: 600;")
        head.addWidget(title)
        head.addStretch(1)
        close_button = QPushButton("✕")
        close_button.setObjectName("ghost")
        close_button.setFixedSize(22, 22)
        close_button.clicked.connect(self.hide)
        head.addWidget(close_button)
        layout.addLayout(head)
        self.mode = QLabel("", objectName="faint")
        self.mode.setWordWrap(True)
        layout.addWidget(self.mode)
        hint = QLabel(
            "例如：自动成片 · 每 3 秒切一刀，然后全部加叠化 · 把 @素材名 调亮一点 · 人声隔离 · 改成竖屏",
            objectName="faint",
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.input = QTextEdit()
        self.input.setPlaceholderText("说说你想怎么剪…（Ctrl+Enter 执行，@ 引用素材）")
        self.input.setFixedHeight(88)
        layout.addWidget(self.input)
        # @素材 自动补全（mac 的 MentionField）：输入 @ 就列出素材名。
        self.mentions = QCompleter(QStringListModel([], self), self)
        self.mentions.setWidget(self.input)
        self.mentions.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.mentions.setFilterMode(Qt.MatchFlag.MatchStartsWith)
        self.mentions.setCompletionMode(QCompleter.CompletionMode.PopupCompletion)
        self.mentions.activated[str].connect(self._insert_mention)
        popup = self.mentions.popup()
        popup.setStyleSheet(
            f"QListView {{ background: {theme.palette()['raised']};"
            f" color: {theme.palette()['text']}; border: 1px solid {theme.palette()['field']};"
            " outline: 0; padding: 2px; }}"
            f"QListView::item:selected {{ background: {theme.palette()['accent']};"
            f" color: {theme.palette()['on_text']}; }}"
        )
        self.input.textChanged.connect(self._refresh_mentions)
        # 三个常用动作摆在外面，不想打字也能点（mac 的 popover 也是这个思路）。
        quick = QHBoxLayout()
        quick.setSpacing(6)
        for label, handler in (
            ("自动成片", self._quick_auto),
            ("改进现有剪辑", self._quick_improve),
            ("检查连接", self._quick_status),
        ):
            button = QPushButton(label)
            button.setObjectName("ghost")
            button.clicked.connect(handler)
            quick.addWidget(button)
        quick.addStretch(1)
        layout.addLayout(quick)
        self.log = QLabel("")
        self.log.setWordWrap(True)
        layout.addWidget(self.log)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Close
        )
        execute = buttons.button(QDialogButtonBox.StandardButton.Ok)
        execute.setText("执行")
        buttons.accepted.connect(self.run_request)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        for sequence in ("Ctrl+Return", "Ctrl+Enter"):
            shortcut = QShortcut(QKeySequence(sequence), self)
            shortcut.activated.connect(self.run_request)
        draft = str(self.settings.value("magic_draft", "") or "")
        if draft:
            self.input.setPlainText(draft)
        escape = QShortcut(QKeySequence("Escape"), self)
        escape.activated.connect(self.hide)

    def _mode_text(self) -> str:
        """这次听谁的：本地规则，还是配置好的在线模型。"""
        base = str(self.settings.value("magic_base_url", "") or "").strip()
        key = str(self.settings.value("magic_api_key", "") or "").strip()
        if base and key:
            model = str(self.settings.value("magic_model", "") or "").strip() or "gpt-4o-mini"
            return f"在线模型：本地规则没听懂时交给 {model}"
        return "本地规则：不联网也能剪；在设置里填了接口和 Key 之后，没听懂的句子会交给在线模型"

    def _mention_names(self) -> list[str]:
        project = self.window.project
        if project is None:
            return []
        return [f"@{asset.name}" for asset in project.assets]

    def _refresh_mentions(self) -> None:
        """光标前是 `@xxx` 时，弹出素材候选（mac 的 MentionField）。"""
        cursor = self.input.textCursor()
        before = self.input.toPlainText()[: cursor.position()]
        match = re.search(r"@([^\s@]*)$", before)
        if match is None:
            if self.mentions.popup().isVisible():
                self.mentions.popup().hide()
            return
        names = self._mention_names()
        model = self.mentions.model()
        if isinstance(model, QStringListModel):
            model.setStringList(names)
        if not names:
            self.mentions.popup().hide()
            return
        self.mentions.setCompletionPrefix("@" + match.group(1))
        if self.mentions.completionCount() == 0:
            self.mentions.popup().hide()
            return
        popup = self.mentions.popup()
        popup.setCurrentIndex(self.mentions.completionModel().index(0, 0))
        rect = self.input.cursorRect()
        rect.setWidth(max(180, popup.sizeHintForColumn(0) + 28))
        self.mentions.complete(rect)

    def _insert_mention(self, name: str) -> None:
        """把正在输入的 `@片` 换成完整素材名。"""
        cursor = self.input.textCursor()
        before = self.input.toPlainText()[: cursor.position()]
        match = re.search(r"@[^\s@]*$", before)
        if match is not None:
            cursor.movePosition(
                QTextCursor.MoveOperation.Left,
                QTextCursor.MoveMode.KeepAnchor,
                len(match.group(0)),
            )
            cursor.insertText(name + " ")
            self.input.setTextCursor(cursor)

    def _anchor(self) -> None:
        """贴在 Magic 按钮右下角，右边缘对齐（popover 的位置）。"""
        parent = self.parentWidget()
        if parent is None:
            return
        self.adjustSize()
        button = getattr(parent, "magic_button", None)
        if button is not None:
            corner = button.mapToGlobal(QPoint(button.width(), button.height() + 6))
            self.move(corner.x() - self.width() + 4, corner.y())
            return
        self.move(
            parent.mapToGlobal(QPoint(max(12, parent.width() - self.width() - 28), 56))
        )

    def showEvent(self, event) -> None:  # noqa: N802 - Qt API
        self.mode.setText(self._mode_text())
        super().showEvent(event)
        self._anchor()
        self.input.setFocus()

    def event(self, event) -> bool:  # noqa: N802 - Qt API
        # 点到别处就收起，和 mac 的 popover 一样。
        if event.type() == QEvent.Type.WindowDeactivate and self.isVisible():
            self.hide()
        return super().event(event)

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt API
        self.settings.setValue("magic_draft", self.input.toPlainText())
        super().closeEvent(event)

    def _quick_auto(self) -> None:
        self.window.auto_edit()
        self.log.setText("整库挑镜头，重剪一版（时间线上有演出，Ctrl+Z 可撤销）。")

    def _quick_improve(self) -> None:
        seconds = None
        numbers = [float(word) for word in re.findall(r"(\d+(?:\.\d+)?)", self.input.toPlainText() or "")]
        if numbers and numbers[0] >= 3:
            seconds = numbers[0]
        self.window.improve_edit(seconds=seconds)
        self.log.setText("保留顺序和音乐，只做去重、删弱镜头、补空隙、卡拍和曝光统一。")

    def _quick_status(self) -> None:
        self.mode.setText(self._mode_text())
        self.log.setText(self._mode_text())

    def run_request(self) -> None:
        request = self.input.toPlainText().strip()
        if not request:
            return
        window = self.window
        if window.project is None:
            self.log.setText("请先导入素材或打开项目。")
            return
        plan = magic.plan_best(
            window.project,
            request,
            window.playhead,
            {
                "base_url": str(self.settings.value("magic_base_url", "") or ""),
                "api_key": str(self.settings.value("magic_api_key", "") or ""),
                "model": str(self.settings.value("magic_model", "") or ""),
            },
        )
        if plan.empty:
            self.log.setText(plan.reply)
            return
        # 自动成片 / 改进现有剪辑：走带演出的那条路（一次撤销、时间线上有动画）。
        if len(plan.steps) == 1 and plan.steps[0][0] == "transcribe":
            self.log.setText(plan.reply)
            self.input.clear()
            self.window.auto_transcribe()
            return
        if len(plan.steps) == 1 and plan.steps[0][0] in ("auto_edit", "improve_edit", "delivery_edit"):
            kind, args = plan.steps[0]
            seconds = args.get("seconds")
            if kind == "delivery_edit":
                self.window.delivery_edit(float(seconds) if seconds else None)
            elif kind == "auto_edit":
                self.window.auto_edit(
                    float(seconds) if seconds else None,
                    portrait=bool(args.get("portrait")),
                    title=args.get("title"),
                    pace=str(args.get("pace") or "normal"),
                )
            else:
                self.window.improve_edit(
                    float(seconds) if seconds else None,
                    title=args.get("title"),
                    only=args.get("only"),
                    skip=args.get("skip"),
                )
            self.log.setText(plan.reply)
            self.input.clear()
            return
        window.checkpoint()
        try:
            notes = magic.apply(window.project, plan)
        except Exception as error:  # noqa: BLE001 - shown in the dialog
            self.log.setText(f"这一步没能完成：{error}")
            return
        window.dirty = True
        window._refresh()
        window._status(plan.reply)
        self.log.setText(plan.reply + "\n" + "\n".join(notes))
        self.input.clear()


class ShortcutsDialog(QDialog):
    """Port of the mac Settings pane: record a new key for any action."""

    def __init__(self, window: "MainWindow") -> None:
        super().__init__(window)
        self.window = window
        self.store = window.shortcuts
        self._recording: str | None = None
        self.setWindowTitle("快捷键")
        self.setMinimumSize(600, 540)
        layout = QVBoxLayout(self)
        hint = QLabel(
            "选择一条动作后点“录制新键”，按下组合键即可；Esc 取消录制。快捷键存到 "
            f"{self.store.path}",
            objectName="faint",
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)

        self.tree = QTreeWidget()
        self.tree.setColumnCount(2)
        self.tree.setHeaderLabels(["动作", "快捷键"])
        self.tree.setRootIsDecorated(True)
        self.tree.setColumnWidth(0, 320)
        self.tree.header().setStretchLastSection(True)
        layout.addWidget(self.tree, 1)

        self.message = QLabel("", objectName="dim")
        self.message.setWordWrap(True)
        layout.addWidget(self.message)

        row = QHBoxLayout()
        self.record_button = QPushButton("录制新键…")
        self.record_button.setObjectName("primary")
        self.record_button.clicked.connect(self.start_recording)
        row.addWidget(self.record_button)
        for label, callback in (
            ("清除", self._clear),
            ("恢复默认", self._reset),
            ("全部恢复默认", self._reset_all),
        ):
            button = QPushButton(label)
            button.clicked.connect(callback)
            row.addWidget(button)
        row.addStretch(1)
        close_button = QPushButton("关闭")
        close_button.clicked.connect(self.accept)
        row.addWidget(close_button)
        layout.addLayout(row)
        self._reload()

    def _reload(self) -> None:
        self.tree.clear()
        parents: dict[str, QTreeWidgetItem] = {}
        for action in ACTIONS:
            parent = parents.get(action.group)
            if parent is None:
                parent = QTreeWidgetItem([action.group, ""])
                parent.setFlags(Qt.ItemFlag.ItemIsEnabled)
                font = parent.font(0)
                font.setBold(True)
                parent.setFont(0, font)
                self.tree.addTopLevelItem(parent)
                parents[action.group] = parent
            combos = self.store.combos(action)
            label = " / ".join(combo.display() for combo in combos) or "—"
            child = QTreeWidgetItem([action.title, label])
            child.setData(0, Qt.ItemDataRole.UserRole, action.id)
            parent.addChild(child)
        self.tree.expandAll()

    def _selected_action(self) -> str | None:
        item = self.tree.currentItem()
        if item is None:
            return None
        action_id = item.data(0, Qt.ItemDataRole.UserRole)
        return action_id if isinstance(action_id, str) and action_id else None

    def start_recording(self) -> None:
        action_id = self._selected_action()
        if action_id is None:
            self.message.setText("先在列表里选择一个动作。")
            return
        self._recording = action_id
        self.record_button.setText("请按新的组合键…")
        self.message.setText("正在录制：Esc 取消。")
        QApplication.instance().installEventFilter(self)

    def _stop_recording(self, message: str) -> None:
        if self._recording is not None:
            QApplication.instance().removeEventFilter(self)
        self._recording = None
        self.record_button.setText("录制新键…")
        self.message.setText(message)

    def eventFilter(self, watched, event) -> bool:  # noqa: N802 - Qt API
        if self._recording is None or event.type() != QEvent.Type.KeyPress:
            return super().eventFilter(watched, event)
        if event.key() == Qt.Key.Key_Escape:
            self._stop_recording("已取消录制。")
            return True
        combo = KeyCombo.from_event(event)
        if combo is None:
            return True
        taken = self.store.set(self._recording, combo)
        self.window._apply_shortcut_settings()
        self._reload()
        message = f"已设为 {combo.display()}"
        if taken and taken in ACTION_BY_ID:
            message += f"；{ACTION_BY_ID[taken].title} 的同一快捷键已移除"
        self._stop_recording(message)
        return True

    def _clear(self) -> None:
        action_id = self._selected_action()
        if action_id is None:
            return
        self.store.clear(action_id)
        self.window._apply_shortcut_settings()
        self._reload()
        self.message.setText("已清除该动作的快捷键。")

    def _reset(self) -> None:
        action_id = self._selected_action()
        if action_id is None:
            return
        self.store.reset(action_id)
        self.window._apply_shortcut_settings()
        self._reload()
        self.message.setText("已恢复该动作的默认快捷键。")

    def _reset_all(self) -> None:
        self.store.reset_all()
        self.window._apply_shortcut_settings()
        self._reload()
        self.message.setText("已恢复全部默认快捷键。")

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802 - Qt API
        if self._recording is not None:
            QApplication.instance().removeEventFilter(self)
            self._recording = None
        super().closeEvent(event)


class AgentHost:
    """The tools that need the window: export, saving, playback, undo and frames."""

    def __init__(self, window: "MainWindow") -> None:
        self.window = window
        self.exports: list[dict] = []

    def call_tool(self, name: str, args: dict) -> dict:
        handler = getattr(self, f"_{name}", None)
        if handler is None:
            raise agent_actions.ToolError(f"未知工具 {name}")
        return handler(args or {})

    # -- export ------------------------------------------------------------
    def _settings(self, args: dict) -> ExportSettings:
        settings = ExportSettings(loudness=None)
        if str(args.get("format") or "video") == "audio":
            settings.format = "wav"
        if args.get("height") is not None:
            height = int(args["height"])
            if not 144 <= height <= 4320:
                raise agent_actions.ToolError("height 是 144…4320。")
            settings.height = height
        if args.get("codec") == "hevc":
            settings.codec = "hevc"
        if args.get("quality") == "web":
            settings.quality = "web"
        if args.get("include_audio") is not None:
            settings.include_audio = bool(args["include_audio"])
        if args.get("loudness") is not None:
            loudness = float(args["loudness"])
            if not -40 <= loudness <= -5:
                raise agent_actions.ToolError("loudness 是 -40…-5 的 LUFS 目标。")
            settings.loudness = loudness
        if args.get("range_only"):
            project = self.window.project
            if project is None or project.in_point is None or project.out_point is None:
                raise agent_actions.ToolError("还没有入点/出点，先用 set_range。")
            settings.range_only = True
        return settings

    def _output(self, args: dict, settings: ExportSettings) -> Path:
        project = self.window.project
        folder = remembered_export_dir()
        if folder is None or not folder.is_dir():
            path = self.window.project_path
            folder = path.parent if path is not None else Path.home() / "Videos"
            if not folder.is_dir():
                folder = Path.home()
        base = str(args.get("name") or (project.name if project else "") or "editroom").strip()
        for char in ("/", "\\", ":", "*", "?", '"', "<", ">", "|"):
            base = base.replace(char, "-")
        base = base or "editroom"
        candidate = folder / f"{base}{settings.extension}"
        counter = 2
        while candidate.exists():
            candidate = folder / f"{base} {counter}{settings.extension}"
            counter += 1
        return candidate

    def _export(self, args: dict) -> dict:
        window = self.window
        project = window.project
        if project is None or not project.clips:
            raise agent_actions.ToolError("时间线为空。")
        settings = self._settings(args)
        output = self._output(args, settings)
        remember_export_dir(output.parent)
        entry: dict = {"file": str(output), "status": "running", "progress": 0.0}
        worker = ExportWorker(copy.deepcopy(project), output, settings)
        entry["worker"] = worker
        worker.progress.connect(lambda value, item=entry: item.update(progress=round(value, 2)))
        worker.succeeded.connect(
            lambda path, duration, audio, item=entry: item.update(
                status="done", duration=round(duration, 3), audio=audio, progress=1.0
            )
        )
        worker.failed.connect(lambda message, item=entry: item.update(status="failed", error=message))
        self.exports.insert(0, entry)
        del self.exports[20:]
        window.player.pause()
        worker.start()
        payload: dict = {"file": str(output), "status": "started"}
        if args.get("wait"):
            deadline = time.time() + 240
            while time.time() < deadline:
                QApplication.processEvents()
                if entry["status"] == "done":
                    payload.update(
                        status="done",
                        duration=entry.get("duration"),
                        audio=entry.get("audio"),
                    )
                    return payload
                if entry["status"] == "failed":
                    raise agent_actions.ToolError(f"导出失败：{entry.get('error')}")
                time.sleep(0.1)
            payload["status"] = "still exporting; export_status says when it's done"
        return payload

    def _export_status(self, args: dict) -> dict:
        items = [
            {key: value for key, value in entry.items() if key != "worker"}
            for entry in self.exports
        ]
        if not items:
            return {"exports": [], "note": "没有正在进行的导出。"}
        return {"exports": items}

    # -- project and playback ----------------------------------------------
    def _save_project(self, args: dict) -> dict:
        window = self.window
        project = window.project
        if project is None:
            raise agent_actions.ToolError("没有可保存的项目。")
        path = window.project_path
        if path is None:
            raise agent_actions.ToolError("这个项目还没保存过，需要人来选保存位置。")
        save_project(project, path)
        window.dirty = False
        window._status(f"已保存 {path.name}")
        return {"file": str(path)}

    def _playback(self, args: dict) -> dict:
        window = self.window
        action = str(args.get("action") or "")
        if action == "play":
            if not window.player.isPlaying():
                window.toggle_play()
        elif action == "pause":
            window.player.pause()
        elif action == "seek":
            window.seek(max(0.0, float(args.get("time") or 0.0)))
        else:
            raise agent_actions.ToolError("action 是 play、pause 或 seek。")
        return {
            "action": action,
            "playhead": round(window.playhead, 3),
            "playing": window.player.isPlaying(),
        }

    def _history(self, args: dict) -> dict:
        window = self.window
        action = str(args.get("action") or "")
        if action == "undo":
            window.undo()
        elif action == "redo":
            window.redo()
        else:
            raise agent_actions.ToolError("action 是 undo 或 redo。")
        project = window.project
        return {
            "action": action,
            "duration": round(project.duration, 3) if project else 0.0,
        }

    # -- frames ------------------------------------------------------------
    def _get_frame(self, args: dict) -> dict:
        window = self.window
        project = window.project
        if project is None or not project.clips:
            raise agent_actions.ToolError("时间线为空。")
        fps = max(project.fps, 1.0)
        total = rendered_duration(project)
        at = window.playhead if args.get("time") is None else float(args["time"])
        at = min(max(0.0, at), max(0.0, total - 1.0 / fps))
        snapshot = copy.deepcopy(project)
        snapshot.in_point = at
        snapshot.out_point = min(total, at + 1.0 / fps)
        settings = ExportSettings(quality="web", loudness=None, preset="ultrafast")
        settings.range_only = True
        settings.height = 640 if snapshot.width < snapshot.height else max(2, round(640 * snapshot.height / snapshot.width))
        target = Path(tempfile.gettempdir()) / f"editroom-frame-{int(at * 1000)}.jpg"
        try:
            plan = build_render_command(snapshot, target, settings, still=True)
        except RenderError as error:
            raise agent_actions.ToolError(str(error)) from error
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        try:
            result = subprocess.run(
                plan.argv,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=flags,
            )
        finally:
            for temporary in plan.temp_files:
                try:
                    Path(temporary).unlink()
                except OSError:
                    pass
        if result.returncode != 0 or not target.is_file():
            detail = (result.stderr or "").strip()[:400]
            raise agent_actions.ToolError(f"取帧失败：{detail or result.returncode}")
        return {
            "__image__": str(target),
            "__text__": f"{at:.3f}s 的画面（{plan.width}x{plan.height}）",
        }


class BinDelegate(QStyledItemDelegate):
    """A Media item as a tile (picture, name, how long) or as a row, the Mac's two layouts."""

    def __init__(self, view) -> None:
        super().__init__(view)
        self.view = view
        self.colours = theme.palette()

    def set_palette(self, palette: dict) -> None:
        """The theme's colours: tiles sit on the bin's own background."""
        self.colours = palette
        self.view.viewport().update()

    def thumbnails(self) -> bool:
        return self.view.property("mediaLayout") != "list"

    def sizeHint(self, option, index):  # noqa: N802 - Qt API
        del option, index
        if self.thumbnails():
            return QSize(88, 62)
        # 列表行和 mac 一样：64×36 的图 + 四周 4px 内边距。
        return QSize(240, 44)

    def paint(self, painter: QPainter, option, index) -> None:
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        rect = QRectF(option.rect).adjusted(2, 2, -2, -2)
        hover = bool(option.state & QStyle.StateFlag.State_MouseOver)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        if selected or hover:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(self.colours["selected" if selected else "raised"]))
            painter.drawRoundedRect(rect, 7, 7)
        icon = index.data(Qt.ItemDataRole.DecorationRole)
        folder = index.data(FOLDER_ROLE)
        name = index.data(Qt.ItemDataRole.DisplayRole) or ""
        duration = index.data(DURATION_ROLE) or ""
        detail = index.data(DETAIL_ROLE) or ""
        text_colour = QColor(self.colours["text"] if (hover or selected) else self.colours["chip"])
        faint = QColor(self.colours["text_dim"])
        if self.thumbnails():
            # Just the picture and how long it is, as the Mac's grid shows them.
            width = rect.width() - 8
            height = max(30.0, width * 9 / 16)
            picture = QRectF(rect.left() + 4, rect.top() + 4, width, height)
            if folder:
                self._paint_folder(painter, picture)
            else:
                self._paint_picture(painter, icon, picture)
            if duration:
                self._paint_badge(painter, picture, duration)
        else:
            picture = QRectF(rect.left() + 4, rect.top() + 4, 64, 36)
            if folder:
                self._paint_folder(painter, picture)
            else:
                self._paint_picture(painter, icon, picture)
            text_left = picture.right() + 9
            painter.setFont(QFont("Microsoft YaHei UI", 9))
            painter.setPen(text_colour)
            painter.drawText(
                QRectF(text_left, rect.top() + 4, rect.right() - text_left - 4, 17),
                int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                name,
            )
            painter.setFont(QFont("Consolas", 8))
            painter.setPen(faint)
            painter.drawText(
                QRectF(text_left, rect.top() + 21, rect.right() - text_left - 4, 15),
                int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                detail or duration,
            )
        painter.restore()

    def _paint_folder(self, painter: QPainter, rect: QRectF) -> None:
        """A folder's own tile: the glyph on a quiet card, the count in the corner."""
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(self.colours["lane"]))
        painter.drawRoundedRect(rect, 5, 5)
        size = max(16, int(min(rect.width(), rect.height()) * 0.56))
        glyph = icons.pixmap("folder", self.colours["text_dim"], size, 2)
        painter.drawPixmap(
            QPointF(rect.center().x() - size / 2, rect.center().y() - size / 2), glyph
        )

    def _paint_picture(self, painter: QPainter, icon, rect: QRectF) -> None:
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(self.colours["lane"]))
        painter.drawRoundedRect(rect, 5, 5)
        if isinstance(icon, QIcon) and not icon.isNull():
            pixmap = icon.pixmap(rect.size().toSize())
            if not pixmap.isNull():
                painter.drawPixmap(rect.toRect(), pixmap)

    def _paint_badge(self, painter: QPainter, picture: QRectF, text: str) -> None:
        """The length, in the corner of the picture, as the Mac shows it."""
        painter.setFont(QFont("Consolas", 7))
        width = painter.fontMetrics().horizontalAdvance(text) + 8
        box = QRectF(picture.right() - width - 4, picture.bottom() - 18, width, 14)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(0, 0, 0, 150))
        painter.drawRoundedRect(box, 3, 3)
        painter.setPen(QColor("#F2F2F0"))
        painter.drawText(box, int(Qt.AlignmentFlag.AlignCenter), text)


class SourceOverlay(QWidget):
    """源监视器：悬停素材时把该处画面盖在查看器上，左下角写素材名与时间码。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAutoFillBackground(False)
        self._pixmap: QPixmap | None = None
        self._name = ""
        self._time = 0.0
        self._note = ""

    def caption(self) -> str:
        text = f"{self._name}  ·  {format_time(self._time)}"
        return f"{text}  ·  {self._note}" if self._note else text

    def set_source(
        self, name: str, at: float, note: str = "", pixmap: QPixmap | None = None
    ) -> None:
        self._name = name
        self._time = max(0.0, float(at))
        self._note = note
        self._pixmap = pixmap
        self.update()

    def clear(self) -> None:
        self._pixmap = None
        self._name = ""
        self._note = ""

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt API
        del event
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#000000"))
        if self._pixmap is not None and not self._pixmap.isNull():
            scaled = self._pixmap.size()
            scaled.scale(self.size(), Qt.AspectRatioMode.KeepAspectRatio)
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.drawPixmap(
                (self.width() - scaled.width()) // 2,
                (self.height() - scaled.height()) // 2,
                self._pixmap.scaled(
                    scaled, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
                ),
            )
        else:
            painter.setPen(QColor("#5C5C59"))
            painter.drawText(
                self.rect(),
                int(Qt.AlignmentFlag.AlignCenter),
                "正在取帧…" if self._name else "",
            )
        if self._name:
            painter.setFont(QFont("Consolas", 10))
            metrics = painter.fontMetrics()
            text = self.caption()
            box = QRectF(16, self.height() - 30, metrics.horizontalAdvance(text) + 16, 22)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(0, 0, 0, 170))
            painter.drawRoundedRect(box, 4, 4)
            painter.setPen(QColor("#F2F2F0"))
            painter.drawText(box, int(Qt.AlignmentFlag.AlignCenter), text)
        painter.end()


class PreferenceSummaryThread(QThread):
    def __init__(self, feedback: list[dict], remote: dict, parent: QWidget) -> None:
        super().__init__(parent)
        self.feedback = feedback
        self.remote = remote
        self.result = None

    def run(self) -> None:
        try:
            self.result = writer.summarize_preferences(self.feedback, self.remote)
        except Exception:  # 接口异常不影响本地档案，也不显示可能含敏感信息的异常文本。
            self.result = None
        finally:
            self.remote.clear()


class PreferencesDialog(QDialog):
    """本地记录剪辑反馈，并让 API 生成待确认的偏好建议。"""

    def __init__(self, window: "MainWindow") -> None:
        super().__init__(window)
        self.window_ref = window
        self.setWindowTitle("剪辑偏好飞轮 · 分行业学习")
        self.setMinimumWidth(560)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 14)
        layout.setSpacing(10)
        heading = QLabel("剪辑偏好飞轮 · 分行业学习")
        heading.setStyleSheet("font-size: 14px; font-weight: 600;")
        layout.addWidget(heading)
        hint = QLabel(
            "反馈默认只保存在本机。点击 API 归纳并确认后，才会发送最近 30 条反馈。请勿在备注中填写敏感信息。",
            objectName="faint",
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)

        form = QFormLayout()
        self.industry = QComboBox()
        self.industry.addItems(['通用', *preferences.catalog()])
        project = window.project
        if project:
            self.industry.setCurrentText(preferences.classify(
                project.assets[0].name if project.assets else '', ''.join(c.text for c in project.captions)))
        self.sample = QComboBox()
        form.addRow('适用行业', self.industry)
        form.addRow('关联样片', self.sample)
        self.outcome = QComboBox()
        self.outcome.addItem("满意", "accepted")
        self.outcome.addItem("需要返工", "revision")
        self.outcome.addItem("退回重做", "rejected")
        self.reason = QComboBox()
        self.reason.addItems(["", "节奏", "字幕", "花字", "贴纸", "音乐", "镜头", "闪切", "其他"])
        self.note = QLineEdit()
        self.note.setPlaceholderText("可选：例如‘镜头再紧一点，花字少一些’")
        form.addRow("结果", self.outcome)
        form.addRow("原因", self.reason)
        form.addRow("备注", self.note)
        layout.addLayout(form)

        self.status = QLabel(preferences.summary(), objectName="dim")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.suggestion = QTextEdit()
        self.suggestion.setReadOnly(True)
        self.suggestion.setPlaceholderText("API 归纳结果会显示在这里，确认后才会写入本地偏好档案。")
        self.suggestion.setFixedHeight(100)
        layout.addWidget(self.suggestion)
        buttons = QHBoxLayout()
        self.note.setMaxLength(500)
        self.record_button = QPushButton("记录反馈")
        self.record_button.clicked.connect(self._record)
        self.analyze_button = QPushButton("API 归纳建议")
        self.analyze_button.clicked.connect(self._analyze)
        self.apply_button = QPushButton("保存建议到档案")
        self.apply_button.setEnabled(False)
        self.apply_button.clicked.connect(self._apply)
        self._pending = None
        self._worker = None
        buttons.addWidget(self.record_button)
        buttons.addWidget(self.analyze_button)
        buttons.addWidget(self.apply_button)
        buttons.addStretch(1)
        layout.addLayout(buttons)
        self.industry.currentTextChanged.connect(self._refresh_industry)
        self._refresh_industry()

    def _refresh_industry(self):
        industry = self.industry.currentText()
        self.sample.clear()
        self.sample.addItem('仅记录行业反馈', '')
        samples = preferences.load()['industries'].get(industry, {}).get('samples', {})
        for key, item in reversed(samples.items()):
            state = {'accepted':'认可', 'checked':'自动验收', 'revision':'返工', 'rejected':'退回'}[item['outcome']]
            self.sample.addItem(f"{item['time']} · {state} · {len(item['stickers'])} 种图案", key)
        self.status.setText(preferences.summary(industry=industry))
        self._pending = None
        self.suggestion.clear()
        self.apply_button.setEnabled(False)

    def _remote(self) -> dict:
        settings = self.window_ref._settings
        return {
            "base_url": str(settings.value("magic_base_url", "") or ""),
            "api_key": str(settings.value("magic_api_key", "") or ""),
            "model": str(settings.value("magic_model", "") or ""),
        }

    def _record(self) -> None:
        try:
            preferences.record_feedback(
                str(self.outcome.currentData()), self.reason.currentText(), self.note.text().strip(),
                context={'industry': self.industry.currentText(), 'sample': self.sample.currentData()}
            )
        except OSError:
            self.status.setText("无法写入本地档案，请检查目录权限。")
            return
        self._pending = None
        self.apply_button.setEnabled(False)
        self.suggestion.clear()
        self._refresh_industry()
        self.note.clear()

    def _analyze(self) -> None:
        if self._worker is not None:
            return
        self._pending = None
        self.apply_button.setEnabled(False)
        feedback = preferences.feedback_for(preferences.load(), self.industry.currentText())
        if not feedback:
            self.suggestion.setPlainText("请先记录至少一条反馈。")
            return
        remote = self._remote()
        if not writer.available(remote):
            self.suggestion.setPlainText("请先在设置中保存 Magic 接口和 API Key。")
            return
        if QMessageBox.question(
            self, "发送反馈给 API？",
            "将向设置中的服务发送最近 30 条反馈（结果、原因和备注），不包含视频或工程。继续吗？",
            defaultButton=QMessageBox.StandardButton.No,
        ) != QMessageBox.StandardButton.Yes:
            self.suggestion.clear()
            return
        self.record_button.setEnabled(False)
        self.analyze_button.setEnabled(False)
        self.suggestion.setPlainText("正在归纳反馈…")
        self.industry.setEnabled(False)
        self._worker = PreferenceSummaryThread(feedback, remote, self)
        self._worker.finished.connect(self._summary_ready)
        self._worker.start()

    def _summary_ready(self) -> None:
        result = self._worker.result
        self._worker.deleteLater()
        self._worker = None
        self.industry.setEnabled(True)
        self.record_button.setEnabled(True)
        self.analyze_button.setEnabled(True)
        if not result:
            self.suggestion.setPlainText("未生成建议：反馈证据不足，或 API 请求未成功。")
            return
        self._pending = result
        self.apply_button.setEnabled(True)
        lines = [str(result.get("summary") or "")]
        lines.extend(f"{preferences.LABELS[key]}：{value}" for key, value in result["preferences"].items())
        self.suggestion.setPlainText("\n".join(lines))

    def _apply(self) -> None:
        if self._pending is None:
            return
        try:
            preferences.apply_suggestion(self._pending, industry=self.industry.currentText())
        except OSError:
            self.status.setText("无法写入本地档案，请检查目录权限。")
            return
        self._refresh_industry()
        self.suggestion.setPlainText("已保存。下次剪辑会参考贴纸和花字密度，其他建议留档，不改变已有成片。")
        self._pending = None
        self.apply_button.setEnabled(False)

    def done(self, result: int) -> None:
        if self._worker is None:
            super().done(result)


class SettingsDialog(QDialog):
    """设置窗口（移植 SettingsView）：外观、时间线、在线更新与快捷键入口。"""

    def __init__(self, window: "MainWindow | None", settings: QSettings) -> None:
        super().__init__(window)
        self.window_ref = window
        self.settings = settings
        self.setWindowTitle("设置")
        self.setMinimumWidth(430)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 14)
        layout.setSpacing(12)
        heading = QLabel("设置")
        heading.setStyleSheet("font-size: 14px; font-weight: 600;")
        layout.addWidget(heading)

        form = QFormLayout()
        form.setSpacing(10)
        self.appearance_box = QComboBox()
        for value, label in theme.THEMES:
            self.appearance_box.addItem(label, value)
        current = str(settings.value("appearance", "auto") or "auto")
        for index in range(self.appearance_box.count()):
            if self.appearance_box.itemData(index) == current:
                self.appearance_box.setCurrentIndex(index)
        form.addRow("外观", self.appearance_box)

        self.thumbnails_box = QCheckBox("时间线片段显示缩略图")
        thumbnails = settings.value("timeline_thumbnails", True)
        self.thumbnails_box.setChecked(str(thumbnails).lower() not in ("false", "0"))
        form.addRow("", self.thumbnails_box)

        self.auto_update_box = QCheckBox("启动时检查更新")
        auto_update = settings.value("auto_update", False)
        self.auto_update_box.setChecked(str(auto_update).lower() in ("true", "1"))
        form.addRow("", self.auto_update_box)

        self.feed_edit = QLineEdit(str(settings.value("update_feed", "") or ""))
        self.feed_edit.setPlaceholderText("http 地址或本机 JSON 文件；留空则不检查")
        self.feed_edit.setToolTip(
            "仓库里目前只发布 macOS 版，Windows 没有安装包；\n"
            "这里留空即可，需要时再指向自建的更新源。"
        )
        form.addRow("更新源", self.feed_edit)

        check_row = QWidget()
        check_layout = QHBoxLayout(check_row)
        check_layout.setContentsMargins(0, 0, 0, 0)
        check_layout.setSpacing(8)
        self.check_button = QPushButton("立即检查")
        self.check_button.clicked.connect(self._check_now)
        self.check_status = QLabel("", objectName="dim")
        check_layout.addWidget(self.check_button)
        check_layout.addWidget(self.check_status, 1)
        form.addRow("", check_row)

        self.shortcuts_button = QPushButton("快捷键…")
        self.shortcuts_button.clicked.connect(self._open_shortcuts)
        form.addRow("", self.shortcuts_button)

        self.preferences_button = QPushButton("剪辑偏好飞轮…")
        self.preferences_button.clicked.connect(self._open_preferences)
        form.addRow("", self.preferences_button)

        self.magic_url = QLineEdit(str(settings.value("magic_base_url", "") or ""))
        self.magic_url.setPlaceholderText("OpenAI 兼容地址，MiniMax 填 https://api.minimaxi.com/v1")
        form.addRow("Magic 接口", self.magic_url)
        self.magic_model = QLineEdit(str(settings.value("magic_model", "") or ""))
        self.magic_model.setPlaceholderText("模型名，MiniMax 填 MiniMax-Text-01")
        form.addRow("模型", self.magic_model)
        self.magic_key = QLineEdit(str(settings.value("magic_api_key", "") or ""))
        self.magic_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.magic_key.setPlaceholderText("API Key；留空则只用本地规则")
        form.addRow("API Key", self.magic_key)

        self.aesthetic_status = QLabel(self._aesthetic_text(), objectName="dim")
        self.aesthetic_status.setWordWrap(True)
        form.addRow("美学模型", self.aesthetic_status)
        layout.addLayout(form)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("好")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def accept(self) -> None:  # noqa: D401 - Qt 的确认动作
        self.settings.setValue("appearance", self.appearance_box.currentData())
        self.settings.setValue("timeline_thumbnails", self.thumbnails_box.isChecked())
        self.settings.setValue("auto_update", self.auto_update_box.isChecked())
        self.settings.setValue("update_feed", self.feed_edit.text().strip())
        self.settings.setValue("magic_base_url", self.magic_url.text().strip())
        self.settings.setValue("magic_model", self.magic_model.text().strip())
        self.settings.setValue("magic_api_key", self.magic_key.text().strip())
        self.settings.sync()
        window = self.window_ref
        if window is not None:
            window.set_appearance(self.appearance_box.currentData())
            window.timeline.set_thumbnails(self.thumbnails_box.isChecked())
            action = getattr(window, "thumbnails_action", None)
            if action is not None:
                action.blockSignals(True)
                action.setChecked(self.thumbnails_box.isChecked())
                action.blockSignals(False)
        super().accept()

    def _aesthetic_text(self) -> str:
        """有没有 ONNX 美学模型：有就用它，没有就用启发式评分（mac 用的是系统模型）。"""
        found = aesthetics.model_path()
        if found is None:
            return "未找到，改用启发式评分。放一个 .onnx 到 %USERPROFILE%\\.editroom\\aesthetic.onnx 后重启即可。"
        if not aesthetics.available():
            return f"{found}（已找到，但 onnxruntime 没装好，仍用启发式）"
        return f"{found}（已启用）"

    def _check_now(self) -> None:
        address = self.feed_edit.text().strip()
        if not address:
            self.check_status.setText("未配置更新源")
            return
        self.check_status.setText("检查中…")
        QApplication.processEvents()
        found = updates.check(address)
        if found is None:
            self.check_status.setText(f"已是最新版本（{updates.__version__}）")
            return
        self.check_status.setText(f"发现新版本 {found.version}")
        answer = QMessageBox.question(
            self, "发现更新", f"新版本 {found.version}\n{found.notes}\n\n打开下载页？"
        )
        if answer == QMessageBox.StandardButton.Yes and found.url:
            QDesktopServices.openUrl(QUrl(found.url))

    def _open_shortcuts(self) -> None:
        if self.window_ref is not None:
            self.window_ref.shortcut_settings()

    def _open_preferences(self) -> None:
        if self.window_ref is not None:
            dialog = PreferencesDialog(self.window_ref)
            dialog.exec()
            dialog.deleteLater()


class MissingMediaDialog(QDialog):
    """缺失素材管理：列出找不到的文件，可整批按文件名重新链接（移植 PromisedMedia 的重新定位）。"""

    def __init__(self, window: "MainWindow") -> None:
        super().__init__(window)
        self.window_ref = window
        self.setWindowTitle("缺失素材")
        self.resize(560, 320)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 12)
        layout.setSpacing(10)
        heading = QLabel("缺失素材")
        heading.setStyleSheet("font-size: 14px; font-weight: 600;")
        layout.addWidget(heading)
        self.hint = QLabel("", objectName="dim")
        self.hint.setWordWrap(True)
        layout.addWidget(self.hint)
        self.list = QListWidget()
        self.list.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)
        layout.addWidget(self.list, 1)
        row = QHBoxLayout()
        row.setSpacing(8)
        find_button = QPushButton("在文件夹中查找…")
        find_button.clicked.connect(self._find_in_folder)
        locate_button = QPushButton("重新定位…")
        locate_button.clicked.connect(self._relocate_one)
        close_button = QPushButton("关闭")
        close_button.clicked.connect(self.reject)
        row.addWidget(find_button)
        row.addWidget(locate_button)
        row.addStretch(1)
        row.addWidget(close_button)
        layout.addLayout(row)
        self._reload()

    def _reload(self) -> None:
        project = self.window_ref.project
        self.list.clear()
        if project is None:
            self.hint.setText("还没有打开工程。")
            return
        misses = sorted(missing_assets(project), key=lambda asset: asset.name.lower())
        self.hint.setText(
            f"共 {len(misses)} 个素材找不到。时间线里的片段会保留位置与时长，素材找回后自动恢复。"
            if misses
            else "所有素材都在。"
        )
        for asset in misses:
            item = QListWidgetItem(f"{asset.name}   —   {asset.path}")
            item.setData(ASSET_ROLE, asset.id)
            self.list.addItem(item)

    def _relocate_one(self) -> None:
        project = self.window_ref.project
        if project is None:
            return
        for item in self.list.selectedItems() or ([self.list.item(0)] if self.list.count() else []):
            asset = project.asset(item.data(ASSET_ROLE))
            if asset is None:
                continue
            replacement, _ = QFileDialog.getOpenFileName(
                self, f"重新定位 {asset.name}", "", MEDIA_FILTER
            )
            if replacement:
                relocate_asset(project, asset.id, replacement)
        self.window_ref._refresh()
        self._reload()

    def _find_in_folder(self) -> None:
        """选一个文件夹，按文件名把缺的素材一次全找回来。"""
        project = self.window_ref.project
        if project is None:
            return
        folder = QFileDialog.getExistingDirectory(self, "在文件夹中查找缺失素材")
        if not folder:
            return
        found = 0
        wanted = {asset.name.lower(): asset for asset in missing_assets(project)}
        for path in Path(folder).rglob("*"):
            if not path.is_file():
                continue
            asset = wanted.pop(path.name.lower(), None)
            if asset is None:
                continue
            relocate_asset(project, asset.id, str(path))
            found += 1
        self.window_ref._refresh()
        self._reload()
        if found:
            self.window_ref._status(f"已重新链接 {found} 个素材")
        else:
            self.window_ref._status("这个文件夹里没找到匹配的文件名")


class MainWindow(QMainWindow):
    def __init__(
        self, shortcut_path: str | Path | None = None, settings: QSettings | None = None
    ) -> None:
        super().__init__()
        self.setWindowTitle("Editroom — Windows")
        self.setMinimumSize(1180, 760)
        self.resize(1360, 880)
        if ICON_PATH.is_file():
            self.setWindowIcon(QIcon(str(ICON_PATH)))

        self.documents: list[Document] = [Document()]
        self.current_doc = 0
        self.project = None
        self.project_path = None
        self.dirty = False
        self.selected_ids = set()
        self.current_clip_id = None
        self.playhead = 0.0
        self.shortcuts = ShortcutStore(shortcut_path)
        self._settings = settings or QSettings("Editroom", "Editroom")
        self._magic_window: MagicDialog | None = None
        self._magic_show: MagicShow | None = None
        self._onboarding: OnboardingCard | None = None
        self._menu_shortcuts: dict[str, QAction] = {}
        self._callbacks: dict[str, object] = {}
        self._shortcuts: list[QShortcut] = []
        self._themed_icons: list[tuple[QPushButton, str]] = []
        self._bin_folder: str | None = None
        self._bin_project = None
        self.tool = "select"
        self.loop_playback = False
        self.copied_properties: Clip | None = None
        self.copied_grade: Grade | None = None
        self.audio_scrubbing = False
        self._waveform_worker: WaveformWorker | None = None
        self._thumb_worker: ThumbnailWorker | None = None
        self._thumb_cache: dict[str, str] = {}
        self._waveform_attempted: set[str] = set()
        self._thumb_attempted: set[str] = set()
        self.setAcceptDrops(True)
        self._setting_player_position = False
        self._export_worker: ExportWorker | None = None
        self._delivery_worker: DeliveryWorker | None = None
        self._delivery_rows: list[str] = []
        self._export_dialog: QProgressDialog | None = None
        self._export_output: Path | None = None
        self._preview_temp: Path | None = None
        self._autosave_path = Path(tempfile.gettempdir()) / "editroom-recovery.room"
        self._autosave_timer = QTimer(self)
        self._autosave_timer.setInterval(60_000)
        self._autosave_timer.timeout.connect(self._autosave)
        self._agent = agent_bridge.GuiBridge()
        self._rpc = agent_bridge.Bridge(lambda: self.project, self._agent_checkpoint, AgentHost(self))
        self._agent_status = "AI 协作未启动"
        try:
            port = self._agent.start()
            self._agent_status = f"AI 协作已就绪 · 127.0.0.1:{port}"
        except OSError as error:
            self._agent_status = f"AI 协作端口未启动：{error}"
        self._agent_timer = QTimer(self)
        self._agent_timer.setInterval(120)
        self._agent_timer.timeout.connect(self._poll_agent)

        self.player = QMediaPlayer(self)
        self.audio = QAudioOutput(self)
        self.audio.setVolume(0.85)
        self.player.setAudioOutput(self.audio)
        self.video = QVideoWidget()
        self.player.setVideoOutput(self.video)
        self.meters = Meters()
        self._meter_timer = QTimer(self)
        self._meter_timer.setInterval(33)
        self._meter_timer.timeout.connect(self._tick_meters)
        self._status_timer = QTimer(self)
        self._status_timer.setSingleShot(True)
        self._status_timer.timeout.connect(self._clear_status)

        self._build_ui()
        self._build_menu()
        self.set_appearance(self.appearance(), persist=False)
        self._look_timer = QTimer(self)
        self._look_timer.setInterval(5000)
        self._look_timer.timeout.connect(self._follow_system_look)
        self._look_timer.start()
        self._connect_player()
        self.timeline.meters = self.meters
        self._apply_shortcut_settings()
        self._refresh()
        self._autosave_timer.start()
        self._agent_timer.start()
        if str(self._settings.value("auto_update", False)).lower() in ("true", "1"):
            QTimer.singleShot(6000, self._silent_update_check)
        self._onboarding = OnboardingCard(self.stack, self._dismiss_onboarding)
        if str(self._settings.value("onboarded", "false")).lower() not in ("true", "1"):
            QTimer.singleShot(400, self._onboarding.show_card)

    def _dismiss_onboarding(self) -> None:
        self._settings.setValue("onboarded", True)

    # -- documents ---------------------------------------------------------
    def _doc(self) -> Document:
        return self.documents[self.current_doc]

    @property
    def project(self) -> Project | None:
        return self._doc().project

    @project.setter
    def project(self, value: Project | None) -> None:
        self._doc().project = value

    @property
    def project_path(self) -> Path | None:
        return self._doc().path

    @project_path.setter
    def project_path(self, value: Path | None) -> None:
        self._doc().path = value

    @property
    def dirty(self) -> bool:
        return self._doc().dirty

    @dirty.setter
    def dirty(self, value: bool) -> None:
        self._doc().dirty = value

    @property
    def selected_ids(self) -> set[str]:
        return self._doc().selected_ids

    @selected_ids.setter
    def selected_ids(self, value: set[str]) -> None:
        self._doc().selected_ids = value

    @property
    def current_clip_id(self) -> str | None:
        return self._doc().current_clip_id

    @current_clip_id.setter
    def current_clip_id(self, value: str | None) -> None:
        self._doc().current_clip_id = value

    @property
    def playhead(self) -> float:
        return self._doc().playhead

    @playhead.setter
    def playhead(self, value: float) -> None:
        self._doc().playhead = value

    @property
    def undo_stack(self) -> list[Project]:
        return self._doc().undo_stack

    @property
    def redo_stack(self) -> list[Project]:
        return self._doc().redo_stack

    def new_project(self) -> None:
        self.documents.append(Document())
        self.current_doc = len(self.documents) - 1
        self.player.pause()
        self._refresh()
        self._status("已新建标签页")

    def close_tab(self) -> None:
        self._close_tab_at(self.current_doc)

    def _close_tab_at(self, index: int) -> None:
        if not (0 <= index < len(self.documents)):
            return
        doc = self.documents[index]
        self.current_doc = index
        if doc.dirty and doc.project is not None:
            answer = QMessageBox.question(
                self,
                "保存更改？",
                f"{doc.title} 有未保存的修改，是否保存？",
                QMessageBox.StandardButton.Save
                | QMessageBox.StandardButton.Discard
                | QMessageBox.StandardButton.Cancel,
            )
            if answer == QMessageBox.StandardButton.Cancel:
                self._refresh()
                return
            if answer == QMessageBox.StandardButton.Save and not self.save_project():
                self._refresh()
                return
        del self.documents[index]
        if not self.documents:
            self.documents.append(Document())
        self.current_doc = min(index, len(self.documents) - 1)
        self.player.pause()
        self.current_clip_id = None
        self._refresh()
        self.seek(self.playhead)

    def _cycle_tab(self, step: int) -> None:
        if len(self.documents) < 2:
            return
        index = (self.current_doc + step) % len(self.documents)
        self._activate_doc(index)

    def _tab_selected(self, index: int) -> None:
        if index < 0 or index == self.current_doc:
            return
        self._activate_doc(index)

    def _activate_doc(self, index: int) -> None:
        if not (0 <= index < len(self.documents)):
            return
        self.player.pause()
        self.current_doc = index
        self._refresh()
        self.seek(self.playhead)
        self._sync_tab_close_buttons()

    def _tabs_moved(self, source: int, target: int) -> None:
        if not (0 <= source < len(self.documents)):
            return
        doc = self.documents.pop(source)
        self.documents.insert(max(0, min(target, len(self.documents))), doc)
        self.current_doc = max(0, self.tabs.currentIndex())

    def _sync_tabs(self) -> None:
        if not hasattr(self, "tabs"):
            return
        self.tabs.blockSignals(True)
        while self.tabs.count() > len(self.documents):
            self.tabs.removeTab(self.tabs.count() - 1)
        while self.tabs.count() < len(self.documents):
            self.tabs.addTab("")
        for index, doc in enumerate(self.documents):
            self.tabs.setTabText(index, ("● " if doc.dirty else "") + doc.title)
            self.tabs.setTabToolTip(index, str(doc.path) if doc.path else "未保存的项目")
            if self.tabs.tabButton(index, QTabBar.ButtonPosition.RightSide) is None:
                self.tabs.setTabButton(index, QTabBar.ButtonPosition.RightSide, self._tab_close_button())
        self.tabs.setCurrentIndex(self.current_doc)
        self.tabs.blockSignals(False)
        self._sync_tab_close_buttons()
        # 单文档时不占用顶栏高度，和 Mac 的标题行一致
        single = len(self.documents) <= 1
        self.tabs.setVisible(not single)
        self.new_tab.setVisible(not single)

    def _tab_close_button(self) -> QPushButton:
        """A quiet × on the tab, the way the Mac's tab strip shows one."""
        button = QPushButton("×")
        button.setObjectName("tabclose")
        button.setToolTip("关闭标签页（Ctrl+W）")
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.clicked.connect(lambda: self._close_tab_button(button))
        return button

    def _close_tab_button(self, button: QPushButton) -> None:
        for index in range(self.tabs.count()):
            if self.tabs.tabButton(index, QTabBar.ButtonPosition.RightSide) is button:
                self._close_tab_at(index)
                return

    def _sync_tab_close_buttons(self) -> None:
        current = self.tabs.currentIndex()
        for index in range(self.tabs.count()):
            button = self.tabs.tabButton(index, QTabBar.ButtonPosition.RightSide)
            if button is not None:
                button.setVisible(index == current)

    # -- ui ----------------------------------------------------------------
    def _build_ui(self) -> None:
        central = QWidget()
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        self.setCentralWidget(central)

        # One bar across the top, as on the Mac: the tabs, then Magic and Export on the right.
        header = QFrame(objectName="header")
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(10, 6, 12, 6)
        header_layout.setSpacing(8)
        self.tabs = QTabBar()
        self.tabs.setExpanding(False)
        self.tabs.setMovable(True)
        self.tabs.setTabsClosable(True)
        self.tabs.setDocumentMode(True)
        self.tabs.setElideMode(Qt.TextElideMode.ElideRight)
        self.tabs.setUsesScrollButtons(True)
        self.tabs.currentChanged.connect(self._tab_selected)
        self.tabs.tabCloseRequested.connect(self._close_tab_at)
        self.tabs.tabMoved.connect(self._tabs_moved)
        header_layout.addWidget(self.tabs)
        self.new_tab = QPushButton("+")
        self.new_tab.setObjectName("binicon")
        self.new_tab.setToolTip("新建标签页（Ctrl+N）")
        self.new_tab.clicked.connect(self.new_project)
        header_layout.addWidget(self.new_tab)
        header_layout.addStretch(1)
        # The window's name, in the middle of the bar, as the Mac's title bar shows it.
        self.header_title = QLabel("Editroom", objectName="faint")
        self.header_title.setStyleSheet("font-size: 12px;")
        header_layout.addWidget(self.header_title)
        header_layout.addStretch(1)
        self.magic_button = self._action_button(header_layout, "Magic", self.magic_prompt)
        self._action_button(header_layout, "导出", self.export_video, accent=True)
        root.addWidget(header)

        body = QSplitter(Qt.Orientation.Horizontal)
        body.setChildrenCollapsible(False)
        root.addWidget(body, 1)

        bin_panel = QFrame(objectName="bin")
        bin_layout = QVBoxLayout(bin_panel)
        bin_layout.setContentsMargins(0, 0, 0, 8)
        bin_layout.setSpacing(8)
        # The panel's title bar, as on the Mac: MEDIA on the left, its three buttons on the right.
        bin_header = QFrame()
        bin_header.setFixedHeight(44)
        bin_header_layout = QHBoxLayout(bin_header)
        bin_header_layout.setContentsMargins(16, 0, 12, 0)
        bin_header_layout.setSpacing(2)
        bin_header_layout.addWidget(QLabel("MEDIA", objectName="caps"))
        self.bin_back = QPushButton()
        self.bin_back.setObjectName("binicon")
        self.bin_back.setToolTip("返回上一级文件夹")
        self.bin_back.setVisible(False)
        self.bin_back.clicked.connect(self._bin_up)
        self._themed_icon(self.bin_back, "chevron.left", 13)
        bin_header_layout.addWidget(self.bin_back)
        self.bin_path = QLabel("", objectName="dim")
        self.bin_path.setMaximumWidth(150)
        self.bin_path.setVisible(False)
        bin_header_layout.addWidget(self.bin_path)
        bin_header_layout.addStretch(1)
        for name, tooltip, callback in (
            ("textframe", "文字：在播放头添加文字", self.add_text_clip),
            ("solid", "色块：在播放头添加色块", self.add_solid_clip),
            ("square.and.arrow.down", "导入素材（Ctrl+I）", self.import_media),
        ):
            button = QPushButton()
            button.setObjectName("binicon")
            button.setToolTip(tooltip)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(callback)
            self._themed_icon(button, name, 13)
            bin_header_layout.addWidget(button)
        bin_header.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        bin_header.customContextMenuRequested.connect(self._panel_menu)
        bin_layout.addWidget(bin_header)
        self.bin_search = QLineEdit()
        self.bin_search.setPlaceholderText("搜索")
        self.bin_search.setClearButtonEnabled(True)
        self.bin_search.addAction(
            icons.line_icon("magnifier", theme.palette()["text_faint"], 12),
            QLineEdit.ActionPosition.LeadingPosition,
        )
        self.bin_search.textChanged.connect(lambda _text: self._reload_bin())
        search_row = QHBoxLayout()
        search_row.setContentsMargins(12, 0, 12, 0)
        search_row.addWidget(self.bin_search)
        bin_layout.addLayout(search_row)
        self.bin = QListWidget()
        self.bin.setProperty("mediaLayout", self._media_layout())
        self.bin_delegate = BinDelegate(self.bin)
        self.bin.setItemDelegate(self.bin_delegate)
        self.bin.setMouseTracking(True)
        # 素材库支持 Shift/Ctrl 多选，一次把整批素材放进时间线
        self.bin.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)
        self.bin.viewport().setMouseTracking(True)
        self.bin.viewport().installEventFilter(self)
        self.bin.itemDoubleClicked.connect(self._bin_activated)
        self.bin.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.bin.customContextMenuRequested.connect(self._bin_menu)
        bin_layout.addWidget(self.bin, 1)
        self._apply_bin_layout()
        body.addWidget(bin_panel)

        centre = QWidget()
        centre_layout = QVBoxLayout(centre)
        centre_layout.setContentsMargins(0, 0, 0, 0)
        centre_layout.setSpacing(0)
        self.stack = QStackedWidget()
        self.stack.addWidget(self._welcome_page())
        # The picture sits in a scroll area, so zooming past Fit scrolls rather than crops (as on the Mac).
        self.viewer_area = QScrollArea()
        self.viewer_area.setWidgetResizable(False)
        self.viewer_area.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.viewer_area.setFrameShape(QFrame.Shape.NoFrame)
        self.viewer_area.setStyleSheet("QScrollArea, QScrollArea > QWidget { background: #000000; }")
        self.viewer_area.setWidget(self.video)
        self.stack.addWidget(self.viewer_area)
        # 悬停素材库时的源监视器（移植 SourcePreviewState）：画面铺在黑底上，左下角写素材名与时间
        self.source_strip = Filmstrip(height=SOURCE_FRAME_HEIGHT)
        self.source_overlay = SourceOverlay(self.stack)
        self.source_overlay.hide()
        self._source_pending = None
        self._source_timer = QTimer(self)
        self._source_timer.setInterval(120)
        self._source_timer.timeout.connect(self._poll_source_frames)
        centre_layout.addWidget(self.stack, 1)
        self.caption_label = QLabel("")
        self.caption_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.caption_label.setWordWrap(True)
        self.caption_label.setMinimumHeight(24)
        self.caption_label.setStyleSheet(
            "color: #FFD640; font-size: 13px; font-weight: 600; background: transparent;"
        )
        centre_layout.addWidget(self.caption_label)

        # The transport, as on the Mac: the time on the left, the controls in the middle, meters on the right.
        controls = QFrame(objectName="controls")
        controls.setFixedHeight(58)
        controls_layout = QHBoxLayout(controls)
        controls_layout.setContentsMargins(18, 0, 14, 0)
        controls_layout.setSpacing(8)
        clock = QHBoxLayout()
        clock.setSpacing(6)
        self.time_field = QLineEdit("00:00:00.000", objectName="timecodefield")
        self.time_field.setFixedWidth(120)
        self.time_field.setToolTip("当前时间：点击输入时间码跳转")
        self.time_field.editingFinished.connect(self._seek_from_time_field)
        self.duration_label = QLabel("/ 00:00:00.000", objectName="duration")
        clock.addWidget(self.time_field)
        clock.addWidget(self.duration_label)
        controls_layout.addLayout(clock)

        controls_layout.addStretch(1)
        self._transport_button(controls_layout, "|◀", lambda: self.jump_edit(-1), "上一剪辑（Ctrl+↑）")
        self._transport_button(controls_layout, "◀", lambda: self.step_frames(-1), "上一帧（←）")
        self.play_button = QPushButton("▶")
        self.play_button.setObjectName("play")
        self.play_button.setToolTip("播放 / 暂停（空格）")
        self.play_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.play_button.setFixedSize(36, 36)
        self.play_button.clicked.connect(self.toggle_play)
        controls_layout.addWidget(self.play_button)
        self._transport_button(controls_layout, "▶", lambda: self.step_frames(1), "下一帧（→）")
        self._transport_button(controls_layout, "▶|", lambda: self.jump_edit(1), "下一剪辑（Ctrl+↓）")
        controls_layout.addStretch(1)

        self.loop_chip = self._chip(controls_layout, "", "循环播放（Ctrl+L）", False, self.toggle_loop)
        self._themed_icon(self.loop_chip, "repeat", 15)
        self.meter_widget = LevelMeterWidget(self.meters)
        controls_layout.addWidget(self.meter_widget)
        self.zoom_combo = QComboBox()
        for label, value in (("适应", None), ("25%", 0.25), ("50%", 0.5), ("100%", 1.0), ("200%", 2.0)):
            self.zoom_combo.addItem(label, value)
        self.zoom_combo.setFixedWidth(78)
        self.zoom_combo.setToolTip("查看器缩放")
        self.zoom_combo.currentIndexChanged.connect(self._viewer_zoom_changed)
        controls_layout.addWidget(self.zoom_combo)
        fullscreen = self._icon_button(controls_layout, "", "全屏查看（F11）", self.toggle_fullscreen)
        self._themed_icon(fullscreen, "arrow.up.left.and.arrow.down.right", 13)
        centre_layout.addWidget(controls)
        body.addWidget(centre)

        self.inspector = Inspector()
        self.inspector.setMinimumWidth(272)
        self.inspector.setMaximumWidth(330)
        self.inspector.beginEdit.connect(self.checkpoint)
        self.inspector.changed.connect(self._on_inspector_changed)
        self.inspector.message.connect(self._status)
        body.addWidget(self.inspector)
        body.setSizes([196, 790, 296])

        timeline_panel = QFrame(objectName="panel")
        timeline_layout = QVBoxLayout(timeline_panel)
        timeline_layout.setContentsMargins(0, 0, 0, 8)
        timeline_layout.setSpacing(4)
        # The timeline's toolbar, as on the Mac: tools and their edits on the left, modes and zoom on the right.
        timeline_header = QFrame()
        timeline_header.setFixedHeight(44)
        timeline_row = QHBoxLayout(timeline_header)
        timeline_row.setContentsMargins(12, 0, 12, 0)
        timeline_row.setSpacing(8)
        tools_box = QHBoxLayout()
        tools_box.setSpacing(2)
        self.tool_keys = {
            "select": self._tool_key(tools_box, "", "选择工具（V）", "select"),
            "cut": self._tool_key(tools_box, "", "切割工具（C）", "cut"),
        }
        self._themed_icon(self.tool_keys["select"], "cursorarrow", 14)
        self._themed_icon(self.tool_keys["cut"], "scissors", 14)
        tools_box_container = QWidget()
        tools_box_container.setLayout(tools_box)
        timeline_row.addWidget(tools_box_container)
        self._text_action(timeline_row, "分割", "在播放头分割（Ctrl+K）", self.split_at_playhead)
        self._text_action(timeline_row, "删除", "删除选中（Del）", self.lift_delete)
        self.segment_label = QLabel("0 个片段", objectName="dim")
        self.segment_label.setVisible(False)
        timeline_row.addWidget(self.segment_label)
        self.hint_label = QLabel("", objectName="faint")
        self.hint_label.setMaximumWidth(420)
        timeline_row.addWidget(self.hint_label)
        timeline_row.addStretch(1)
        self.thumb_chip = self._chip(
            timeline_row, "缩略条", "影片缩略图：关闭后按类型显示平色", self.thumbnails_enabled(), self.toggle_thumbnails
        )
        self.snap_chip = self._chip(
            timeline_row, "吸附", "吸附（S）", True, self.toggle_snapping
        )
        self.sticky_chip = self._chip(
            timeline_row, "粘性", "粘性边缘（R）：被裁剪片段边缘相接的片段一起移动", False, self.toggle_sticky
        )
        self.skim_chip = self._chip(
            timeline_row, "擦洗", "擦洗预览（K）：鼠标划过时间线时预览那一帧", False, self.toggle_skimming
        )
        self.audio_chip = self._chip(
            timeline_row, "音频", "音频擦洗（Shift+S）：拖动或划过时听到声音", self.audio_scrubbing,
            self.toggle_audio_scrubbing,
        )
        self._icon_button(timeline_row, "↔", "适应窗口（Shift+Z）", self.timeline_fit)
        timeline_layout.addWidget(timeline_header)

        self.timeline = TimelineWidget()
        self.timeline.seekRequested.connect(self.seek)
        self.timeline.selectionChanged.connect(self._selection_changed)
        self.timeline.beginEdit.connect(self.checkpoint)
        self.timeline.projectChanged.connect(self._on_timeline_changed)
        self.timeline.message.connect(self._status)
        self.timeline.requestSplit.connect(self._cut_at_clip)
        self.timeline.scrubStarted.connect(self._start_scrub)
        self.timeline.scrubFinished.connect(self._finish_scrub)
        self.timeline.captionEditRequested.connect(self._edit_caption)
        self.timeline.captionDeleteRequested.connect(self._delete_caption)
        self.timeline.skimRequested.connect(self._skim_to)
        self.timeline.skimEnded.connect(self._skim_end)
        timeline_layout.addWidget(self.timeline, 1)
        root.addWidget(timeline_panel)

    def _welcome_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(30, 30, 30, 30)
        layout.addStretch(1)
        if ICON_PATH.is_file():
            icon = QLabel()
            icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
            icon.setPixmap(
                QPixmap(str(ICON_PATH)).scaled(
                    80, 80, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
                )
            )
            layout.addWidget(icon)
        title = QLabel("开始你的剪辑")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title.setStyleSheet("font-size: 25px; font-weight: 600; margin-top: 12px;")
        layout.addWidget(title)
        subtitle = QLabel("导入视频、音频或图片，在多轨时间线上完成剪辑并导出")
        subtitle.setAlignment(Qt.AlignmentFlag.AlignCenter)
        subtitle.setObjectName("dim")
        layout.addWidget(subtitle)
        button = QPushButton("选择媒体文件")
        button.setObjectName("primary")
        button.setFixedWidth(160)
        button.clicked.connect(self.import_media)
        layout.addSpacing(18)
        layout.addWidget(button, 0, Qt.AlignmentFlag.AlignCenter)
        formats = QLabel("MP4 · MOV · MKV · WebM · AVI · MTS · WAV · MP3 · PNG · JPG")
        formats.setAlignment(Qt.AlignmentFlag.AlignCenter)
        formats.setObjectName("faint")
        layout.addSpacing(10)
        layout.addWidget(formats)
        layout.addStretch(1)
        return page

    def _action_button(self, layout: QHBoxLayout, text: str, callback, primary: bool = False, accent: bool = False) -> QPushButton:
        button = QPushButton(text)
        if primary:
            button.setObjectName("primary")
        elif accent:
            button.setObjectName("accent")
        button.clicked.connect(callback)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        layout.addWidget(button)
        return button

    def _transport_button(self, layout: QHBoxLayout, text: str, callback, tooltip: str) -> QPushButton:
        button = QPushButton(text)
        button.setObjectName("transport")
        button.setToolTip(tooltip)
        button.clicked.connect(callback)
        layout.addWidget(button)
        return button

    def _tool_key(self, layout: QHBoxLayout, text: str, tooltip: str, tool: str) -> QPushButton:
        """One key of the tool selector."""
        button = QPushButton(text)
        button.setObjectName("toolkey")
        button.setCheckable(True)
        button.setToolTip(tooltip)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setChecked(self.tool == tool)
        button.clicked.connect(lambda: self.set_tool(tool))
        layout.addWidget(button)
        return button

    def _text_action(self, layout: QHBoxLayout, text: str, tooltip: str, callback) -> QPushButton:
        button = QPushButton(text)
        button.setObjectName("textaction")
        button.setToolTip(tooltip)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.clicked.connect(callback)
        layout.addWidget(button)
        return button

    def _chip(self, layout: QHBoxLayout, text: str, tooltip: str, checked: bool, callback) -> QPushButton:
        """A labelled on/off switch."""
        button = QPushButton(text)
        button.setObjectName("chip")
        button.setCheckable(True)
        button.setChecked(bool(checked))
        button.setToolTip(tooltip)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.toggled.connect(callback)
        layout.addWidget(button)
        return button

    def _icon_button(self, layout: QHBoxLayout, text: str, tooltip: str, callback) -> QPushButton:
        button = QPushButton(text)
        button.setObjectName("binicon")
        button.setToolTip(tooltip)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.clicked.connect(callback)
        layout.addWidget(button)
        return button

    def _themed_icon(self, button: QPushButton, name: str, size: int = 13) -> QPushButton:
        """Draws one of the app's own line icons on a button, in the current theme's colour."""
        self._themed_icons.append((button, name))
        button.setText("")
        button.setIconSize(QSize(size, size))
        button.setIcon(line_icon(name, theme.palette(self.appearance())["text_dim"], size))
        return button

    def _build_menu(self) -> None:
        self._callbacks = self._build_callbacks()
        menubar = self.menuBar()

        file_menu = menubar.addMenu("文件")
        self._menu_action(file_menu, "新建项目", self.new_project, action_id="new")
        self._menu_action(file_menu, "打开项目…", self.open_project, action_id="open")
        self._menu_action(file_menu, "保存项目", self.save_project, action_id="save")
        self._menu_action(file_menu, "另存为…", self.save_project_as, action_id="saveAs")
        file_menu.addSeparator()
        self._menu_action(file_menu, "导入素材…", self.import_media, action_id="importMedia")
        self._menu_action(file_menu, "添加素材文件夹…", self.add_media_folder)
        self._menu_action(file_menu, "缺失素材管理…", self.manage_missing_media)
        file_menu.addSeparator()
        self._menu_action(file_menu, "导出…", self.export_video, action_id="export")
        file_menu.addSeparator()
        self._menu_action(file_menu, "关闭标签页", self.close_tab, action_id="closeTab")
        self._menu_action(file_menu, "快捷键设置…", self.shortcut_settings)
        self._menu_action(file_menu, "设置…", self.settings_dialog, shortcut="Ctrl+,")
        self._menu_action(file_menu, "检查更新…", self.check_updates)
        file_menu.addSeparator()
        self._menu_action(file_menu, "退出", self.close, shortcut="Alt+F4")

        edit_menu = menubar.addMenu("编辑")
        self._menu_action(edit_menu, "撤销", self.undo, action_id="undo")
        self._menu_action(edit_menu, "重做", self.redo, action_id="redo")
        edit_menu.addSeparator()
        self._menu_action(edit_menu, "分割", self.split_at_playhead, action_id="split")
        self._menu_action(edit_menu, "波纹删除", self.ripple_delete, action_id="rippleDelete")
        self._menu_action(edit_menu, "提取删除", self.lift_delete, action_id="delete")
        self._menu_action(edit_menu, "分离音频", self.detach_audio, action_id="detachAudio")
        edit_menu.addSeparator()
        self._menu_action(edit_menu, "复制片段属性", self.copy_properties, action_id="copyProperties")
        self._menu_action(edit_menu, "粘贴片段属性", self.paste_properties, action_id="pasteProperties")
        self._menu_action(edit_menu, "复制调色", self.copy_grade, action_id="copyGrade")
        self._menu_action(edit_menu, "粘贴调色", self.paste_grade, action_id="pasteGrade")

        clip_menu = menubar.addMenu("片段")
        self._menu_action(
            clip_menu, "添加叠化转场", lambda: self.add_transition("dissolve"), action_id="addDissolve"
        )
        self._menu_action(clip_menu, "添加淡入黑场", lambda: self.add_transition("dipToBlack"))
        self._menu_action(clip_menu, "添加擦除转场", lambda: self.add_transition("wipe"))
        clip_menu.addSeparator()
        self._menu_action(clip_menu, "复制片段", self.duplicate_selection, action_id="duplicate")
        self._menu_action(clip_menu, "冻结帧", self.freeze_frame, action_id="freezeFrame")
        self._menu_action(clip_menu, "倒放", self.reverse_selection, action_id="reverse")
        clip_menu.addSeparator()
        self._menu_action(clip_menu, "添加文字", self.add_text_clip, action_id="addText")
        self._menu_action(clip_menu, "在素材库中显示", self.reveal_in_media, action_id="revealInMedia")
        clip_menu.addSeparator()
        self._menu_action(clip_menu, "设置入点", self.set_in_point, action_id="setIn")
        self._menu_action(clip_menu, "设置出点", self.set_out_point, action_id="setOut")
        self._menu_action(clip_menu, "清除入点/出点", self.clear_range, action_id="clearInOut")

        track_menu = menubar.addMenu("轨道")
        self._menu_action(track_menu, "新增视频轨", lambda: self.add_track("video"))
        self._menu_action(track_menu, "新增音频轨", lambda: self.add_track("audio"))
        track_menu.addSeparator()
        self._menu_action(track_menu, "切换吸附", self.toggle_snapping, action_id="snapping")
        self._menu_action(track_menu, "添加标记", self.add_marker, action_id="addMarker")

        view_menu = menubar.addMenu("视图")
        self._menu_action(view_menu, "放大时间线", self.timeline_zoom_in, action_id="zoomIn")
        self._menu_action(view_menu, "缩小时间线", self.timeline_zoom_out, action_id="zoomOut")
        self._menu_action(view_menu, "适应窗口", self.timeline_fit, action_id="zoomToFit")
        view_menu.addSeparator()
        self._menu_action(view_menu, "渲染合成预览", self.render_preview)
        self.thumbnails_action = QAction("时间线缩略图", self)
        self.thumbnails_action.setCheckable(True)
        self.thumbnails_action.setChecked(self.thumbnails_enabled())
        self.thumbnails_action.toggled.connect(self.toggle_thumbnails)
        view_menu.addAction(self.thumbnails_action)
        self.timeline.set_thumbnails(self.thumbnails_action.isChecked())
        range_menu = view_menu.addMenu("动态范围")
        self._range_group = QActionGroup(self)
        self.range_sdr_action = QAction("SDR (Rec. 709)", self)
        self.range_hdr_action = QAction("HDR (HLG)", self)
        for action, on in ((self.range_sdr_action, False), (self.range_hdr_action, True)):
            action.setCheckable(True)
            self._range_group.addAction(action)
            range_menu.addAction(action)
            action.triggered.connect(lambda _checked=False, value=on: self.set_hdr(value))
        self.range_sdr_action.setChecked(True)
        # The five looks, as on the Mac: Settings > General's Appearance.
        look_menu = view_menu.addMenu("外观")
        self._appearance_actions: dict[str, QAction] = {}
        self._appearance_group = QActionGroup(self)
        for value, label in theme.THEMES:
            action = QAction(label, self)
            action.setCheckable(True)
            action.setChecked(value == self.appearance())
            self._appearance_group.addAction(action)
            look_menu.addAction(action)
            action.triggered.connect(lambda _checked=False, picked=value: self.set_appearance(picked))
            self._appearance_actions[value] = action

        caption_menu = menubar.addMenu("字幕")
        self._menu_action(caption_menu, "导入字幕…", self.import_captions, shortcut="Ctrl+Shift+T")
        self._menu_action(caption_menu, "导出字幕…", self.export_captions)
        self._menu_action(caption_menu, "自动转写…", self.auto_transcribe)
        caption_menu.addSeparator()
        self.captions_visible_action = QAction("在预览中显示字幕", self)
        self.captions_visible_action.setCheckable(True)
        self.captions_visible_action.setChecked(True)
        self.captions_visible_action.toggled.connect(self.toggle_captions)
        caption_menu.addAction(self.captions_visible_action)
        self._menu_action(caption_menu, "字幕样式…", self.caption_style_dialog)
        caption_menu.addSeparator()
        self._menu_action(caption_menu, "清除字幕", self.clear_captions)

        audio_menu = menubar.addMenu("音频")
        volume_action = QWidgetAction(self)
        volume_widget = QWidget()
        volume_layout = QHBoxLayout(volume_widget)
        volume_layout.setContentsMargins(10, 6, 10, 6)
        volume_layout.addWidget(QLabel("音量", objectName="dim"))
        volume_slider = QSlider(Qt.Orientation.Horizontal)
        volume_slider.setRange(0, 100)
        volume_slider.setValue(85)
        volume_slider.setFixedWidth(130)
        volume_slider.valueChanged.connect(lambda value: self.audio.setVolume(value / 100))
        volume_layout.addWidget(volume_slider)
        volume_action.setDefaultWidget(volume_widget)
        audio_menu.addAction(volume_action)
        audio_menu.addSeparator()
        self._menu_action(audio_menu, "按节拍剪辑…", self.cut_to_beats)

        magic_menu = menubar.addMenu("Magic")
        self._menu_action(magic_menu, "用一句话剪辑…", self.magic_prompt, shortcut="Ctrl+K")
        self._menu_action(magic_menu, "自动成片（整库重剪）", self.auto_edit, action_id="autoEdit")
        self._menu_action(magic_menu, "改进现有剪辑（原地优化）", self.improve_edit, action_id="improveEdit")
        self._menu_action(magic_menu, "按交付标准出成片（整库直出）", self.delivery_edit, action_id="deliveryEdit")
        magic_menu.addSeparator()
        self._menu_action(magic_menu, "复制 MCP 连接配置", self.copy_mcp_config)
        # ⌘K 之外再留一个 Ctrl+M，老习惯也能用。
        alternate = QShortcut(QKeySequence("Ctrl+M"), self)
        alternate.activated.connect(self.magic_prompt)

    def _menu_action(
        self, menu, text: str, callback, shortcut: str = "", action_id: str = ""
    ) -> QAction:
        action = QAction(text, self)
        if shortcut:
            action.setShortcut(QKeySequence(shortcut))
        action.triggered.connect(callback)
        menu.addAction(action)
        if action_id:
            self._menu_shortcuts[action_id] = action
        return action

    # -- appearance --------------------------------------------------------
    def appearance(self) -> str:
        """The look picked in the menu (maybe Auto)."""
        value = str(self._settings.value(theme.Key, theme.DEFAULT) or theme.DEFAULT).strip().lower()
        return value if value in theme.PALETTES else theme.DEFAULT

    def set_appearance(self, name: str, persist: bool = True) -> None:
        """Swap the colours: the app's stylesheet, the timeline and the few hand-painted labels."""
        if name not in theme.PALETTES:
            name = theme.DEFAULT
        if persist:
            self._settings.setValue(theme.Key, name)
        palette = theme.palette(name)
        app = QApplication.instance()
        if app is not None:
            app.setStyleSheet(theme.stylesheet(name))
            app.setPalette(self._application_palette(palette))
        apply_palette(palette)
        self.bin_delegate.set_palette(palette)
        self.header_title.setStyleSheet(f"color: {palette['text_dim']}; font-size: 12px;")
        for button, icon_name in self._themed_icons:
            button.setIcon(line_icon(icon_name, palette["text_dim"], button.iconSize().width()))
        self._appearance = name
        self._resolved_look = theme.resolved(name)
        for value, action in self._appearance_actions.items():
            action.setChecked(value == name)
        self.timeline.update()
        self.update()

    @staticmethod
    def _application_palette(palette: dict) -> QPalette:
        """Native menus and dialogs light or dark to match."""
        colours = QPalette()
        for role, key in (
            (QPalette.ColorRole.Window, "panel"),
            (QPalette.ColorRole.WindowText, "text"),
            (QPalette.ColorRole.Base, "field"),
            (QPalette.ColorRole.AlternateBase, "raised"),
            (QPalette.ColorRole.Text, "text"),
            (QPalette.ColorRole.Button, "button"),
            (QPalette.ColorRole.ButtonText, "text"),
            (QPalette.ColorRole.Highlight, "accent"),
            (QPalette.ColorRole.HighlightedText, "on_text"),
            (QPalette.ColorRole.ToolTipBase, "well"),
            (QPalette.ColorRole.ToolTipText, "text"),
            (QPalette.ColorRole.PlaceholderText, "text_faint"),
            (QPalette.ColorRole.Link, "accent"),
        ):
            colours.setColor(role, QColor(palette[key]))
        return colours

    def _follow_system_look(self) -> None:
        """On Auto, Windows switching between light and dark moves the app with it."""
        if self.appearance() != "auto":
            return
        if theme.resolved("auto") != getattr(self, "_resolved_look", None):
            self.set_appearance("auto", persist=False)

    def _build_callbacks(self) -> dict[str, object]:
        return {
            "new": self.new_project,
            "open": self.open_project,
            "save": self.save_project,
            "saveAs": self.save_project_as,
            "importMedia": self.import_media,
            "export": self.export_video,
            "closeTab": self.close_tab,
            "previousTab": lambda: self._cycle_tab(-1),
            "nextTab": lambda: self._cycle_tab(1),
            "undo": self.undo,
            "redo": self.redo,
            "copyProperties": self.copy_properties,
            "pasteProperties": self.paste_properties,
            "copyGrade": self.copy_grade,
            "pasteGrade": self.paste_grade,
            "playPause": self.toggle_play,
            "stepBack": lambda: self.step_frames(-1),
            "stepForward": lambda: self.step_frames(1),
            "previousEdit": lambda: self.jump_edit(-1),
            "nextEdit": lambda: self.jump_edit(1),
            "goToStart": lambda: self.seek(0.0),
            "goToEnd": lambda: self.seek(self.project.duration if self.project else 0.0),
            "loop": self.toggle_loop,
            "fullScreenViewer": self.toggle_fullscreen,
            "selectTool": lambda: self.set_tool("select"),
            "cutTool": lambda: self.set_tool("cut"),
            "split": self.split_at_playhead,
            "addDissolve": lambda: self.add_transition("dissolve"),
            "detachAudio": self.detach_audio,
            "duplicate": self.duplicate_selection,
            "freezeFrame": self.freeze_frame,
            "reverse": self.reverse_selection,
            "delete": self.lift_delete,
            "rippleDelete": self.ripple_delete,
            "rippleTrimStart": lambda: self.ripple_trim(True),
            "rippleTrimEnd": lambda: self.ripple_trim(False),
            "addText": self.add_text_clip,
            "revealInMedia": self.reveal_in_media,
            "addMarker": self.add_marker,
            "setIn": self.set_in_point,
            "setOut": self.set_out_point,
            "clearInOut": self.clear_range,
            "zoomIn": self.timeline_zoom_in,
            "zoomOut": self.timeline_zoom_out,
            "zoomToFit": self.timeline_fit,
            "snapping": self.toggle_snapping,
            "audioScrubbing": self.toggle_audio_scrubbing,
        }

    def _apply_shortcut_settings(self) -> None:
        """Hands every action the keys the person has set for it."""
        for shortcut in self._shortcuts:
            shortcut.setEnabled(False)
            shortcut.deleteLater()
        self._shortcuts.clear()
        for action in ACTIONS:
            callback = self._callbacks.get(action.id)
            if callback is None:
                continue
            combos = self.shortcuts.combos(action)
            menu_action = self._menu_shortcuts.get(action.id)
            if menu_action is not None:
                chosen = next((combo for combo in combos if not combo.types_text), None)
                menu_action.setShortcut(chosen.sequence() if chosen else QKeySequence())
                continue
            for combo in combos:
                if not combo.types_text:
                    self._bind(combo.sequence(), callback)
        self._update_hint()

    def _bind(self, key, callback) -> None:
        shortcut = QShortcut(QKeySequence(key), self)
        shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
        shortcut.activated.connect(callback)
        self._shortcuts.append(shortcut)

    def _update_hint(self) -> None:
        """The toolbar shows what just happened, not a permanent cheat sheet (as on the Mac)."""
        if getattr(self, "hint_label", None) is None:
            return
        self.hint_label.setText("")

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt API
        """Plain keys (letters, arrows, Delete…), so text fields keep their typing."""
        combo = KeyCombo.from_event(event)
        if combo is not None and combo.types_text:
            action = self.shortcuts.action_for(combo)
            callback = self._callbacks.get(action.id) if action is not None else None
            if callback is not None:
                callback()
                event.accept()
                return
        super().keyPressEvent(event)

    def shortcut_settings(self) -> None:
        dialog = ShortcutsDialog(self)
        dialog.exec()

    def settings_dialog(self) -> None:
        SettingsDialog(self, self._settings).exec()

    def manage_missing_media(self) -> None:
        if self.project is None:
            self._status("先打开一个工程")
            return
        MissingMediaDialog(self).exec()

    def check_updates(self) -> None:
        address = str(self._settings.value("update_feed", "") or "").strip()
        if not address:
            QMessageBox.information(
                self,
                "检查更新",
                "Windows 版目前只有源码仓库，没有发布安装包，所以没有可用的更新源。\n"
                "如需自动更新，可在「文件 → 设置…」里填写一个更新源（http 地址或本机 JSON 文件）。",
            )
            return
        found = updates.check(address)
        if found is None:
            QMessageBox.information(self, "检查更新", f"已是最新版本（{updates.__version__}）。")
            return
        answer = QMessageBox.question(
            self,
            "发现更新",
            f"新版本 {found.version}\n{found.notes}\n\n打开下载页？",
        )
        if answer == QMessageBox.StandardButton.Yes and found.url:
            QDesktopServices.openUrl(QUrl(found.url))

    def _silent_update_check(self) -> None:
        """启动时悄悄查一次；没有更新就不打扰。"""
        address = str(self._settings.value("update_feed", "") or "").strip()
        if not address:
            return
        found = updates.check(address)
        if found is not None:
            self._status(f"发现新版本 {found.version}，可在「文件 → 检查更新…」查看")

    def set_tool(self, tool: str) -> None:
        self.tool = tool
        self.timeline.tool = tool
        for name, button in getattr(self, "tool_keys", {}).items():
            button.blockSignals(True)
            button.setChecked(name == tool)
            button.blockSignals(False)
        self._status("剪切工具：点击片段在该处切开" if tool == "cut" else "选择工具：拖动、裁剪片段")

    def toggle_loop(self) -> None:
        self.loop_playback = not self.loop_playback
        self._sync_chips()
        self._status(f"循环播放已{'开启' if self.loop_playback else '关闭'}")

    def _sync_chips(self) -> None:
        """The toolbar's switches show what the editor is actually set to."""
        for name, state in (
            ("loop_chip", self.loop_playback),
            ("snap_chip", self.timeline.snapping),
            ("sticky_chip", self.timeline.sticky),
            ("skim_chip", self.timeline.skimming),
            ("audio_chip", self.audio_scrubbing),
            ("thumb_chip", self.thumbnails_enabled()),
        ):
            chip = getattr(self, name, None)
            if chip is None or chip.isChecked() == state:
                continue
            chip.blockSignals(True)
            chip.setChecked(state)
            chip.blockSignals(False)

    def toggle_fullscreen(self) -> None:
        if self.video.isFullScreen():
            self.video.showNormal()
        else:
            self.video.showFullScreen()

    def _cut_at_clip(self, clip_id: str) -> None:
        if self.project is None:
            return
        self.selected_ids = {clip_id}
        self.timeline.set_selection(self.selected_ids)
        self.split_at_playhead()

    # -- player ------------------------------------------------------------
    def _connect_player(self) -> None:
        self.player.positionChanged.connect(self._player_position_changed)
        self.player.playbackStateChanged.connect(self._playback_state_changed)
        self.player.errorOccurred.connect(self._media_error)

    def _primary_track(self):
        if not self.project:
            return None
        for track in self.project.video_tracks():
            if not track.hidden:
                return track
        return self.project.video_tracks()[0] if self.project.video_tracks() else None

    def _activate_clip(self, clip: Clip, timeline_time: float) -> None:
        if self.project is None:
            return
        asset = self.project.asset(clip.asset_id)
        self.current_clip_id = clip.id
        if asset is None or clip.kind in (CLIP_TEXT, CLIP_SOLID):
            return
        current = self.player.source().toLocalFile()
        if Path(current) != Path(asset.path):
            self.player.setSource(QUrl.fromLocalFile(asset.path))
        clamped = min(max(timeline_time, clip.start), clip.end)
        source_time = clip.source_time(clamped)
        if clamped >= clip.end:
            source_time = max(clip.source_start, clip.source_end - 0.001)
        self._set_player_position(source_time)

    def _set_player_position(self, seconds: float) -> None:
        self._setting_player_position = True
        self.player.blockSignals(True)
        self.player.setPosition(max(0, round(seconds * 1000)))
        self.player.blockSignals(False)
        self._setting_player_position = False

    def _player_position_changed(self, milliseconds: int) -> None:
        if self._setting_player_position or not self.project or not self.current_clip_id:
            return
        clip = self.project.clip(self.current_clip_id)
        if clip is None or clip.kind in (CLIP_TEXT, CLIP_SOLID):
            return
        source = milliseconds / 1000
        playing = self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
        tolerance = max(0.02, 0.5 / max(self.project.fps, 1.0))
        if playing and source >= clip.source_end - tolerance:
            following = self.project.next_clip(clip.id)
            if following is not None:
                self.playhead = following.start
                self._activate_clip(following, following.start)
                self.player.play()
            elif self.loop_playback and self.project.duration > 0:
                self.seek(0.0)
                self.player.play()
            else:
                self.playhead = clip.end
                self.player.pause()
            self._update_position_widgets()
            return
        timeline_time = clip.start + (source - clip.source_start) / max(clip.speed, 0.001)
        if clip.start - 0.05 <= timeline_time <= clip.end + 0.05:
            self.playhead = min(max(timeline_time, clip.start), clip.end)
            self._update_position_widgets()

    def _playback_state_changed(self, state) -> None:
        playing = state == QMediaPlayer.PlaybackState.PlayingState
        self.play_button.setText("❚❚" if playing else "▶")
        if playing:
            self._meter_timer.start()
        else:
            self._meter_timer.stop()
            self._refresh_meters(playing=False)

    def _tick_meters(self) -> None:
        self._refresh_meters(playing=True)

    def _refresh_meters(self, playing: bool) -> None:
        """Advance the track and output meters from the peaks under the playhead."""
        project = self.project
        if project is None:
            return
        if self.meters.update(project, self.timeline.waveforms, self.playhead, playing):
            self.timeline.update()
            self.meter_widget.update()

    def _media_error(self, error, message: str) -> None:
        if error == QMediaPlayer.Error.NoError:
            return
        self._status(f"播放器错误：{message}")

    def toggle_play(self) -> None:
        if not self.project or not self._timeline_clips():
            return
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.player.pause()
            return
        if self.playhead >= self.project.duration - 0.001:
            self.seek(0.0)
        track = self._primary_track()
        clip = self.project.clip_at(self.playhead, track.id) if track else None
        if clip is None:
            pool = self.project.clips_on(track.id) if track else []
            clip = next((item for item in pool if item.start >= self.playhead), None)
        if clip is None:
            return
        self._activate_clip(clip, max(self.playhead, clip.start))
        self.player.play()

    def stop(self) -> None:
        self.player.pause()
        self.seek(0.0)

    def step_frames(self, frames: int) -> None:
        if not self.project:
            return
        step = frames / max(self.project.fps, 1.0)
        self.seek(self.playhead + step)
        self.player.pause()

    def toggle_audio_scrubbing(self) -> None:
        self.audio_scrubbing = not self.audio_scrubbing
        self._sync_chips()
        self._status(f"音频擦洗已{'开启' if self.audio_scrubbing else '关闭'}")

    def _start_scrub(self) -> None:
        if not self.audio_scrubbing or self.project is None:
            return
        if self.player.playbackState() != QMediaPlayer.PlaybackState.PlayingState:
            self.player.play()

    def _finish_scrub(self) -> None:
        if self.audio_scrubbing:
            self.player.pause()

    def seek(self, time: float) -> None:
        if not self.project:
            return
        self.playhead = max(0.0, min(time, self.project.duration))
        track = self._primary_track()
        clip = self.project.clip_at(self.playhead, track.id) if track else None
        if clip is None and track is not None:
            pool = self.project.clips_on(track.id)
            clip = next((item for item in pool if item.start >= self.playhead), None)
            if clip is None and pool:
                clip = pool[-1]
            if clip is not None and self.playhead < clip.start:
                self.playhead = clip.start
        if clip is not None:
            self._activate_clip(clip, self.playhead)
        else:
            self.current_clip_id = None
        self._update_position_widgets()

    def _update_position_widgets(self) -> None:
        duration = self.project.duration if self.project else 0.0
        fps = self.project.fps if self.project else 30.0
        self.time_field.blockSignals(True)
        self.time_field.setText(frame_time(self.playhead, fps))
        self.time_field.blockSignals(False)
        self.duration_label.setText("/ " + frame_time(duration, fps))
        self.timeline.set_position(self.playhead)
        self._update_caption_label()

    def _seek_from_time_field(self) -> None:
        """Typing a timecode in the transport jumps there, as on the Mac."""
        fps = self.project.fps if self.project else 30.0
        seconds = parse_time_entry(self.time_field.text(), fps)
        if seconds is not None:
            self.seek(seconds)
        self._update_position_widgets()

    def _viewer_zoom_changed(self, _index: int) -> None:
        self._apply_viewer_zoom()

    def _apply_viewer_zoom(self) -> None:
        """Fit the picture, or show it at a set zoom inside the viewer's scroll area."""
        area = getattr(self, "viewer_area", None)
        if area is None:
            return
        project = self.project
        if project is None or not project.width or not project.height:
            return
        aspect = project.width / project.height
        viewport = area.viewport().size()
        fit_width = viewport.width()
        fit_height = fit_width / aspect
        if fit_height > viewport.height():
            fit_height = viewport.height()
            fit_width = fit_height * aspect
        zoom = self.zoom_combo.currentData() if hasattr(self, "zoom_combo") else None
        if zoom is None:
            width, height = int(fit_width), int(fit_height)
        else:
            width, height = int(project.width * zoom), int(project.height * zoom)
        self.video.setFixedSize(max(1, width), max(1, height))

    def _update_caption_label(self) -> None:
        project = self.project
        if project is None or project.captions_hidden:
            self.caption_label.setText("")
            return
        block = project.caption_at(self.playhead)
        self.caption_label.setText(block.text if block else "")

    # -- project plumbing --------------------------------------------------
    def _timeline_clips(self) -> list[Clip]:
        return self.project.clips if self.project else []

    def checkpoint(self) -> None:
        if self.project is None:
            return
        self.undo_stack.append(copy.deepcopy(self.project))
        if len(self.undo_stack) > 80:
            self.undo_stack.pop(0)
        self.redo_stack.clear()

    def undo(self) -> None:
        if not self.project or not self.undo_stack:
            return
        self.redo_stack.append(copy.deepcopy(self.project))
        self.project = self.undo_stack.pop()
        self._history_restored()

    def redo(self) -> None:
        if not self.project or not self.redo_stack:
            return
        self.undo_stack.append(copy.deepcopy(self.project))
        self.project = self.redo_stack.pop()
        self._history_restored()

    def _history_restored(self) -> None:
        self.player.pause()
        self.selected_ids.clear()
        self.current_clip_id = None
        self.playhead = min(self.playhead, self.project.duration if self.project else 0.0)
        self._refresh()
        self.seek(self.playhead)

    def _on_inspector_changed(self) -> None:
        if self.project is None:
            return
        self.project.sanitize()
        self.dirty = True
        self._refresh(preserve_inspector=True)

    def _on_timeline_changed(self) -> None:
        if self.project is None:
            return
        self.project.sanitize()
        self.dirty = True
        self._refresh(preserve_inspector=True)

    def _selection_changed(self, ids: list) -> None:
        self.selected_ids = set(ids)
        self.timeline.set_selection(self.selected_ids)
        primary = self.selected_ids.pop() if len(self.selected_ids) == 1 else None
        if primary:
            self.selected_ids.add(primary)
        self.inspector.refresh(self.project, primary)
        self._update_actions()

    def _refresh(self, preserve_inspector: bool = False) -> None:
        project = self.project
        has_clips = bool(project and project.clips)
        self.timeline.project = project
        self._sync_hdr_actions()
        self.timeline.fit() if not has_clips else None
        self.timeline.set_selection(self.selected_ids)
        self.timeline.update()
        self.stack.setCurrentWidget(self.viewer_area if has_clips else self.stack.widget(0))
        self._apply_viewer_zoom()
        self._reload_bin()
        self.play_button.setEnabled(has_clips)
        count = len(project.clips) if project else 0
        duration = project.duration if project else 0.0
        self.segment_label.setText(f"{count} 个片段  ·  {format_time(duration, False)}")
        self.setWindowTitle(
            f"Editroom — {self.project_path.name if self.project_path else 'Windows'}"
            f"{' *' if self.dirty else ''}"
        )
        self._sync_tabs()
        if self._onboarding is not None and project is not None and project.assets:
            self._onboarding.hide()
        if not preserve_inspector:
            ids = list(self.selected_ids)
            self.inspector.refresh(project, ids[0] if len(ids) == 1 else None)
        self._update_position_widgets()
        self._update_actions()
        self._update_status()
        self._load_waveforms()
        self._load_thumbnails()
        self._load_waveforms()
        self._load_thumbnails()

    def _update_actions(self) -> None:
        has_selection = bool(self.selected_ids)
        self._update_status()

    def _update_status(self) -> None:
        """A missing FFmpeg is worth saying; otherwise the toolbar stays quiet."""
        if find_binary("ffmpeg") is None:
            self._status("未找到 FFmpeg：导出不可用")

    def _status(self, message: str) -> None:
        label = getattr(self, "hint_label", None)
        if label is None:
            return
        label.setText(message)
        self._status_timer.start(6000)

    def _clear_status(self) -> None:
        label = getattr(self, "hint_label", None)
        if label is not None:
            label.setText("")

    def _reload_bin(self) -> None:
        """The Media panel: folders to open into, and the media at this level (the Mac's tree)."""
        self.bin.clear()
        project = self.project
        if project is None:
            self._bin_folder = None
            self._bin_project = None
            self._update_bin_header()
            return
        if self._bin_project is not project:
            self._bin_project = project
            self._bin_folder = None
        folder = self._bin_folder
        if folder is not None:
            if not Path(folder).is_dir() or self._bin_root(folder) is None:
                self._bin_folder = folder = None
        query = self.bin_search.text().strip().lower()

        if query:
            for asset, where, hit in self._bin_search(folder, query):
                self._add_bin_asset(asset, where, hit)
        else:
            for path, count, missing in self._bin_folders(folder):
                self._add_bin_folder(path, count, missing)
            for asset in self._bin_assets(folder):
                self._add_bin_asset(asset)
        self._update_bin_header()

    # -- the bin's folders -------------------------------------------------
    def _bin_root(self, folder: str) -> str | None:
        """The linked media folder a folder sits under, if any."""
        project = self.project
        if project is None:
            return None
        target = Path(folder).resolve()
        roots = []
        for linked in project.media_folders:
            root = Path(linked)
            try:
                target.relative_to(root.resolve())
            except (ValueError, OSError):
                continue
            roots.append(linked)
        if not roots:
            return None
        return max(roots, key=len)

    def _bin_folders(self, parent: str | None) -> list[tuple[str, int, bool]]:
        """One level of folders: the linked roots at the top, their subfolders below."""
        project = self.project
        if project is None:
            return []
        if parent is None:
            found = []
            for linked in project.media_folders:
                root = Path(linked)
                found.append((linked, self._bin_count(linked), not root.is_dir()))
            return found
        base = Path(parent)
        children: dict[str, str] = {}
        try:
            base_resolved = base.resolve()
        except OSError:
            return []
        for asset in project.assets:
            if not asset.path:
                continue
            try:
                relative = Path(asset.path).resolve().relative_to(base_resolved)
            except (ValueError, OSError):
                continue
            if len(relative.parts) > 1:
                child = str(base / relative.parts[0])
                children.setdefault(child.lower(), child)
        return [(child, self._bin_count(child), False) for child in sorted(children.values(), key=lambda item: Path(item).name.lower())]

    def _bin_count(self, folder: str) -> int:
        """How many media files the project has under a folder, at any depth."""
        project = self.project
        if project is None:
            return 0
        return sum(1 for asset in project.assets if asset.path and _is_inside(asset.path, Path(folder)))

    def _bin_assets(self, folder: str | None) -> list:
        """The media at this level: loose files at the top, a folder's own files inside it."""
        project = self.project
        if project is None:
            return []
        if folder is None:
            return [asset for asset in project.assets if not self._bin_root_of_asset(asset)]
        base = Path(folder)
        try:
            base_resolved = base.resolve()
        except OSError:
            return []
        return [
            asset
            for asset in project.assets
            if asset.path and Path(asset.path).resolve().parent == base_resolved
        ]

    def _bin_root_of_asset(self, asset) -> str | None:
        if not asset.path:
            return None
        for linked in (self.project.media_folders if self.project else []):
            if _is_inside(asset.path, Path(linked)):
                return linked
        return None

    def _bin_search(self, folder: str | None, query: str) -> list[tuple[object, str]]:
        """Matches in the open folder (everything under it) or, at the top, everywhere."""
        project = self.project
        if project is None:
            return []
        results: list[tuple[object, str, str]] = []
        seen: set[str] = set()

        def place(asset) -> str | None:
            if folder is not None:
                return self._bin_where(asset, folder) if _is_inside(asset.path, Path(folder)) else None
            root = self._bin_root_of_asset(asset)
            return self._bin_where(asset, root) if root else ""

        for asset in project.assets:
            if query not in asset.name.lower():
                continue
            where = place(asset)
            if where is None:
                continue
            seen.add(asset.id)
            results.append((asset, where, ""))
        # 名字没命中时再看字幕与文字片段的内容，命中后仍列出它所在的素材
        phrases: list[tuple[float, float, str]] = [
            (block.start, block.end, block.text) for block in project.captions if block.text
        ]
        for clip in project.clips:
            if clip.kind == CLIP_TEXT and clip.text is not None and clip.text.text:
                phrases.append((clip.start, clip.end, clip.text.text))
        for start, end, text in phrases:
            if query not in text.lower():
                continue
            for clip in project.clips:
                if not (clip.start < end and clip.end > start):
                    continue
                asset = project.asset(clip.asset_id)
                if asset is None or asset.id in seen:
                    continue
                where = place(asset)
                if where is None:
                    continue
                seen.add(asset.id)
                results.append((asset, where, text.strip()[:28]))
        results.sort(key=lambda pair: (pair[1].lower(), pair[0].name.lower()))
        return results

    def _bin_where(self, asset, folder: str | None) -> str:
        """The subfolder a search result sits in, relative to the folder searched."""
        if folder is None or not asset.path:
            return ""
        try:
            relative = Path(asset.path).resolve().parent.relative_to(Path(folder).resolve())
        except (ValueError, OSError):
            return ""
        return relative.as_posix() if relative.parts else ""

    def _add_bin_folder(self, folder: str, count: int, missing: bool) -> None:
        name = Path(folder).name or folder
        item = QListWidgetItem(name)
        item.setData(FOLDER_ROLE, folder)
        item.setData(DETAIL_ROLE, "文件夹缺失" if missing else f"{count} 个素材")
        item.setData(DURATION_ROLE, f"{count}")
        item.setToolTip(f"{folder}\n" + ("文件夹缺失，右键定位" if missing else f"{count} 个素材"))
        self.bin.addItem(item)

    def _update_bin_header(self) -> None:
        folder = self._bin_folder
        self.bin_back.setVisible(folder is not None)
        self.bin_path.setVisible(folder is not None)
        self.bin_path.setText(self._bin_trail(folder) if folder else "")
        self.bin_search.setPlaceholderText("搜索文件夹" if folder else "搜索")

    def _bin_trail(self, folder: str) -> str:
        root = self._bin_root(folder)
        path = Path(folder)
        if root is None:
            return path.name
        try:
            relative = path.resolve().relative_to(Path(root).resolve())
        except (ValueError, OSError):
            return path.name
        names = [Path(root).name] + list(relative.parts)
        return " › ".join(part for part in names if part)

    def _open_bin_folder(self, folder: str) -> None:
        self._bin_folder = str(folder)
        self.bin_search.clear()
        self._reload_bin()

    def _bin_up(self) -> None:
        """Back out of the open folder, up to the linked folder and then to the top."""
        folder = self._bin_folder
        if folder is None:
            return
        root = self._bin_root(folder)
        if root is None or Path(folder).resolve() == Path(root).resolve():
            self._bin_folder = None
        else:
            self._bin_folder = str(Path(folder).parent)
        self.bin_search.clear()
        self._reload_bin()

    def _add_bin_asset(self, asset, where: str = "", hit: str = "") -> None:
        item = QListWidgetItem(asset.name)
        item.setData(ASSET_ROLE, asset.id)
        detail = self._asset_detail(asset)
        if hit:
            detail = f"字幕：{hit}"
        if where:
            detail = f"{detail} · {where}"
        item.setData(DETAIL_ROLE, detail)
        item.setData(DURATION_ROLE, "" if asset.kind == CLIP_IMAGE else format_time(asset.duration, False))
        tip = self._asset_tooltip(asset)
        item.setToolTip(f"{tip}\n字幕命中：{hit}" if hit else tip)
        cached = self._thumb_cache.get(asset.id)
        if cached:
            pixmap = QPixmap(cached)
            if not pixmap.isNull():
                item.setIcon(QIcon(pixmap))
        self.bin.addItem(item)

    def _asset_detail(self, asset) -> str:
        """Under the name: how long it is, the Mac's one line."""
        if asset.kind == CLIP_IMAGE:
            return "图片"
        if asset.kind == CLIP_AUDIO:
            return f"{format_time(asset.duration, False)} · 音频"
        return format_time(asset.duration, False)

    def _asset_tooltip(self, asset) -> str:
        """On hover: everything about the file."""
        parts = [asset.name]
        if asset.kind != CLIP_IMAGE:
            parts.append(format_time(asset.duration, False))
        if asset.width and asset.height:
            parts.append(f"{asset.width}×{asset.height}")
        if asset.kind == CLIP_VIDEO and asset.fps:
            parts.append(f"{round(asset.fps, 2):g} fps")
        if asset.kind == CLIP_AUDIO:
            parts.append("音频")
        return " · ".join(parts)

    def _media_layout(self) -> str:
        value = self._settings.value("media_layout", "thumbnails")
        return "list" if str(value).strip().lower() == "list" else "thumbnails"

    def set_media_layout(self, layout: str) -> None:
        self._settings.setValue("media_layout", layout)
        self.bin.setProperty("mediaLayout", layout)
        self._apply_bin_layout()
        self._reload_bin()

    def _apply_bin_layout(self) -> None:
        """Thumbnails (a grid of pictures) or a list of rows, as the Mac offers."""
        layout = self.bin.property("mediaLayout") or "thumbnails"
        if layout == "list":
            self.bin.setViewMode(QListWidget.ViewMode.ListMode)
            self.bin.setIconSize(QSize(64, 36))
            self.bin.setGridSize(QSize())
            self.bin.setSpacing(1)
        else:
            self.bin.setViewMode(QListWidget.ViewMode.IconMode)
            self.bin.setIconSize(QSize(80, 45))
            self.bin.setGridSize(QSize(92, 66))
            self.bin.setResizeMode(QListWidget.ResizeMode.Adjust)
            self.bin.setMovement(QListWidget.Movement.Static)
            self.bin.setWrapping(True)
            self.bin.setSpacing(2)
        self.bin.doItemsLayout()

    # -- waveforms and thumbnails -----------------------------------------
    def _load_waveforms(self) -> None:
        project = self.project
        if project is None:
            return
        if self._waveform_worker is not None and self._waveform_worker.isRunning():
            return
        missing = [
            asset
            for asset in project.assets
            if asset.id not in self.timeline.waveforms
            and asset.id not in self._waveform_attempted
            and (asset.kind == CLIP_AUDIO or asset.has_audio)
            and Path(asset.path).is_file()
        ]
        if not missing:
            return
        self._waveform_attempted.update(asset.id for asset in missing)
        worker = WaveformWorker(missing)
        worker.done.connect(self._waveforms_ready)
        self._waveform_worker = worker
        worker.start()

    def _waveforms_ready(self, data: dict) -> None:
        self.timeline.waveforms.update(data)
        self.timeline.update()
        self._waveform_worker = None
        self._load_waveforms()

    def _load_thumbnails(self) -> None:
        project = self.project
        if project is None:
            return
        if self._thumb_worker is not None and self._thumb_worker.isRunning():
            return
        missing = [
            asset
            for asset in project.assets
            if asset.id not in self._thumb_cache
            and asset.id not in self._thumb_attempted
            and asset.kind != CLIP_AUDIO
            and Path(asset.path).is_file()
        ]
        if not missing:
            return
        self._thumb_attempted.update(asset.id for asset in missing)
        worker = ThumbnailWorker(missing)
        worker.ready.connect(self._thumbnail_ready)
        self._thumb_worker = worker
        worker.start()

    def _thumbnail_ready(self, asset_id: str, path: str) -> None:
        self._thumb_cache[asset_id] = path
        pixmap = QPixmap(path)
        if pixmap.isNull():
            return
        for row in range(self.bin.count()):
            item = self.bin.item(row)
            if item.data(ASSET_ROLE) == asset_id:
                item.setIcon(QIcon(pixmap))

    def _bin_menu(self, pos) -> None:
        item = self.bin.itemAt(pos)
        if item is None:
            return
        menu = QMenu(self.bin)
        folder = item.data(FOLDER_ROLE)
        if folder:
            folder = str(folder)
            menu.addAction("打开文件夹", lambda: self._open_bin_folder(folder))
            menu.addAction("在资源管理器中显示", lambda: self._reveal_folder(folder))
            menu.addSeparator()
            menu.addAction("重新扫描文件夹", lambda: self._reload_folder(folder))
            if self.project is not None and folder in self.project.media_folders:
                menu.addAction("移除素材文件夹", lambda: self.remove_media_folder(folder))
        else:
            asset_id = item.data(ASSET_ROLE)
            if asset_id:
                action = menu.addAction("插入到时间线")
                action.triggered.connect(lambda: self._bin_activated(item))
                asset = self.project.asset(asset_id) if self.project else None
                if asset is not None:
                    menu.addAction(
                        "在资源管理器中显示", lambda: self._reveal_file(Path(asset.path))
                    )
        menu.exec(self.bin.viewport().mapToGlobal(pos))

    def _panel_menu(self, pos) -> None:
        """The Media panel's title bar: what its buttons do, in words."""
        menu = QMenu(self)
        menu.addAction("导入素材…", self.import_media).setShortcut(QKeySequence("Ctrl+I"))
        menu.addAction("添加素材文件夹…", self.add_media_folder)
        menu.addSeparator()
        menu.addAction("添加文字", self.add_text_clip)
        menu.addAction("添加色块", self.add_solid_clip)
        menu.addSeparator()
        menu.addAction("新增视频轨", lambda: self.add_track("video"))
        menu.addAction("新增音频轨", lambda: self.add_track("audio"))
        menu.addSeparator()
        thumbnails = menu.addAction("以缩略图显示")
        thumbnails.setCheckable(True)
        thumbnails.setChecked(self._media_layout() == "thumbnails")
        thumbnails.triggered.connect(lambda: self.set_media_layout("thumbnails"))
        rows = menu.addAction("以列表显示")
        rows.setCheckable(True)
        rows.setChecked(self._media_layout() == "list")
        rows.triggered.connect(lambda: self.set_media_layout("list"))
        menu.exec(self.sender().mapToGlobal(pos))

    # -- media folders -----------------------------------------------------
    def add_media_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "添加素材文件夹")
        if not folder:
            return
        self._import_folder(folder)

    def _import_folder(self, folder: str) -> None:
        project = self.project
        resolved = str(Path(folder).resolve())
        if project is None:
            project = Project()
            self.project = project
        if resolved not in project.media_folders:
            project.media_folders.append(resolved)
        known = {str(Path(asset.path).resolve()).lower() for asset in project.assets if asset.path}
        found = [path for path in media_files_in(resolved) if str(path.resolve()).lower() not in known]
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        added = []
        try:
            for path in found:
                try:
                    added.append(probe_media(path))
                except MediaError:
                    continue
        finally:
            QApplication.restoreOverrideCursor()
        if added:
            self.checkpoint()
            project.assets.extend(added)
        self.dirty = True
        self._bin_folder = resolved
        self._refresh()
        self._status(f"素材文件夹已添加：{Path(resolved).name}（新增 {len(added)} 个素材）")

    def remove_media_folder(self, folder: str) -> None:
        project = self.project
        if project is None:
            return
        project.media_folders = [item for item in project.media_folders if item != folder]
        self.dirty = True
        self._refresh()
        self._status("已移除素材文件夹（素材仍保留在项目中）")

    def _reveal_folder(self, folder: str) -> None:
        if os.name == "nt":
            subprocess.Popen(["explorer", str(folder)])
        else:
            QDesktopServices.openUrl(QUrl.fromLocalFile(folder))

    def _reload_folder(self, folder: str) -> None:
        """Look at the folder on disk again: whatever appeared since it was linked is added."""
        project = self.project
        if project is None:
            return
        known = {str(Path(asset.path).resolve()).lower() for asset in project.assets if asset.path}
        found = [path for path in media_files_in(folder) if str(path.resolve()).lower() not in known]
        if not found:
            self._status("文件夹里没有新素材")
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        added = []
        try:
            for path in found:
                try:
                    added.append(probe_media(path))
                except MediaError:
                    continue
        finally:
            QApplication.restoreOverrideCursor()
        if not added:
            self._status("没有可读取的新素材")
            return
        self.checkpoint()
        project.assets.extend(added)
        self.dirty = True
        self._refresh()
        self._status(f"已重新扫描：新增 {len(added)} 个素材")

    # -- media import ------------------------------------------------------
    def import_media(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(self, "导入媒体", "", MEDIA_FILTER)
        if files:
            self._import_files(files)

    def _import_files(self, files: list[str]) -> None:
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            assets = [probe_media(path) for path in files]
        except MediaError as exc:
            QApplication.restoreOverrideCursor()
            QMessageBox.critical(self, "无法导入素材", str(exc))
            return
        finally:
            if QApplication.overrideCursor() is not None:
                QApplication.restoreOverrideCursor()

        self.checkpoint()
        if self.project is None:
            self.project = Project.from_asset(assets[0])
            if len(assets) > 1:
                self.project.assets.extend(assets[1:])
                for asset in assets[1:]:
                    self._insert_asset_clip(asset)
        else:
            for asset in assets:
                self.project.assets.append(asset)
                self._insert_asset_clip(asset)
        self.project.sanitize()
        self.dirty = True
        self._refresh()
        self.seek(self.playhead)
        self._status(f"已导入 {len(assets)} 个素材")

    # -- drag and drop -----------------------------------------------------
    def dragEnterEvent(self, event) -> None:  # noqa: N802 - Qt API
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dragMoveEvent(self, event) -> None:  # noqa: N802 - Qt API
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event) -> None:  # noqa: N802 - Qt API
        paths = [
            Path(url.toLocalFile())
            for url in event.mimeData().urls()
            if url.isLocalFile() and url.toLocalFile()
        ]
        if not paths:
            return
        event.acceptProposedAction()
        self.open_paths(paths)

    def open_paths(self, paths: list[Path | str]) -> None:
        """Dropped files: a project opens in a tab, media goes to the bin."""
        projects = [Path(path) for path in paths if str(path).lower().endswith(".json")]
        media = [str(path) for path in paths if str(path).lower().endswith(".json") is False]
        if projects:
            self.open_project_path(projects[0])
            media = [path for path in media if path]
        if media:
            self._import_files(media)

    def _insert_asset_clip(self, asset) -> None:
        if self.project is None:
            return
        if asset.kind == CLIP_AUDIO:
            tracks = self.project.audio_tracks()
            track = tracks[0] if tracks else self.project.add_track(TRACK_AUDIO)
            start = self.playhead
        elif asset.width and asset.height and not self.project.tracks[0].hidden:
            track = self.project.video_tracks()[0]
            start = self.project.duration if self.project.clips else 0.0
        else:
            track = self.project.video_tracks()[0]
            start = self.project.duration if self.project.clips else 0.0
        clip = Clip(
            asset_id=asset.id,
            start=start,
            duration=asset.duration,
            kind=asset.kind,
            track_id=track.id,
        )
        self.project.clips.append(clip)
        self.selected_ids = {clip.id}
        self.current_clip_id = clip.id

    # -- 源监视器（悬停素材库取帧）----------------------------------------
    def eventFilter(self, watched, event) -> bool:  # noqa: N802 - Qt API
        view = getattr(self, "bin", None)
        if view is not None and watched is view.viewport():
            if event.type() == QEvent.Type.MouseMove:
                self._hover_bin(event.position().toPoint())
            elif event.type() in (QEvent.Type.Leave, QEvent.Type.Hide):
                self._clear_source()
        return super().eventFilter(watched, event)

    def _hover_bin(self, pos) -> None:
        """悬停素材：按指针在磁贴上的横向位置取该处画面，和 Mac 的 hover 取帧一致。"""
        if self.project is None:
            self._clear_source()
            return
        index = self.bin.indexAt(pos)
        if not index.isValid():
            self._clear_source()
            return
        item = self.bin.item(index.row())
        if item is None or item.data(FOLDER_ROLE):
            self._clear_source()
            return
        asset = self.project.asset(item.data(ASSET_ROLE))
        if asset is None or not asset.duration:
            self._clear_source()
            return
        rect = self.bin.visualItemRect(item)
        fraction = 0.5
        if rect.width() > 0:
            fraction = min(1.0, max(0.0, (pos.x() - rect.left()) / rect.width()))
        at = asset.duration * fraction
        self._show_source(asset, at)

    def _show_source(self, asset, at: float, note: str = "") -> None:
        self._source_pending = (asset, at, note)
        pixmap = self.source_strip.image(asset.id, asset.path, at)
        self.source_overlay.setGeometry(self.stack.rect())
        self.source_overlay.set_source(asset.name, at, note, pixmap)
        self.source_overlay.show()
        self.source_overlay.raise_()
        if pixmap is None:
            self._source_timer.start()
        else:
            self._source_timer.stop()

    def _poll_source_frames(self) -> None:
        if self._source_pending is None or not self.source_overlay.isVisible():
            self._source_timer.stop()
            return
        if not self.source_strip.poll():
            return
        asset, at, note = self._source_pending
        pixmap = self.source_strip.image(asset.id, asset.path, at)
        if pixmap is not None:
            self.source_overlay.set_source(asset.name, at, note, pixmap)
            self._source_timer.stop()

    def _clear_source(self) -> None:
        self._source_pending = None
        if hasattr(self, "_source_timer"):
            self._source_timer.stop()
        overlay = getattr(self, "source_overlay", None)
        if overlay is None:
            return
        overlay.clear()
        overlay.hide()

    def _bin_activated(self, item: QListWidgetItem) -> None:
        folder = item.data(FOLDER_ROLE)
        if folder:
            self._open_bin_folder(str(folder))
            return
        if self.project is None:
            return
        asset = self.project.asset(item.data(Qt.ItemDataRole.UserRole))
        if asset is None:
            return
        # 多选时按列表顺序依次放进时间线，画面排在画面轨、声音接在播放头之后
        rows = sorted({self.bin.row(i) for i in self.bin.selectedItems()} or {self.bin.row(item)})
        chosen = []
        for row in rows:
            entry = self.bin.item(row)
            if entry is None or entry.data(FOLDER_ROLE):
                continue
            picked = self.project.asset(entry.data(ASSET_ROLE))
            if picked is not None:
                chosen.append(picked)
        if not chosen:
            chosen = [asset]
        self.checkpoint()
        cursor = self.playhead
        inserted: set[str] = set()
        for picked in chosen:
            self._insert_asset_clip(picked)
            clip = self.project.clip(self.current_clip_id)
            if picked.kind == CLIP_AUDIO:
                clip.start = cursor
                cursor = clip.start + clip.duration
            inserted.add(clip.id)
        self.selected_ids = inserted
        self.dirty = True
        self._refresh()
        self.seek(self.playhead)
        if len(inserted) > 1:
            self._status(f"已插入 {len(inserted)} 个素材")

    # -- editing actions ---------------------------------------------------
    def split_at_playhead(self) -> None:
        if not self.project or not self.project.clips:
            return
        targets = [
            clip
            for clip in self.project.clips
            if clip.start < self.playhead < clip.end
            and (not self.selected_ids or clip.id in self.selected_ids or clip.track_id in self._selected_tracks())
        ]
        if not targets:
            self._status("请将播放头放在片段内部再分割")
            return
        self.checkpoint()
        created = self.project.split({clip.id for clip in targets}, self.playhead)
        if not created:
            self.undo_stack.pop()
            self._status("切点距离片段边缘太近")
            return
        self.selected_ids = created
        self.dirty = True
        self._refresh()
        self.seek(self.playhead)
        self._status("已在播放头位置分割")

    def _selected_tracks(self) -> set[str]:
        if not self.project:
            return set()
        return {
            clip.track_id for clip in self.project.clips if clip.id in self.selected_ids
        }

    def ripple_delete(self) -> None:
        self._delete(ripple=True)

    def lift_delete(self) -> None:
        self._delete(ripple=False)

    def _delete(self, ripple: bool) -> None:
        if not self.project or not self.selected_ids:
            return
        targets = [clip for clip in (self.project.clip(cid) for cid in self.selected_ids) if clip]
        if not targets:
            return
        self.checkpoint()
        position = min(clip.start for clip in targets)
        self.project.remove({clip.id for clip in targets}, ripple=ripple)
        self.selected_ids.clear()
        self.current_clip_id = None
        self.player.pause()
        self.dirty = True
        self._refresh()
        self.seek(position)
        self._status("已删除片段" + ("并闭合间隙" if ripple else ""))

    # -- clip properties ---------------------------------------------------
    def _picked_clips(self) -> list[Clip]:
        if not self.project:
            return []
        picked = [clip for clip in self.project.clips if clip.id in self.selected_ids]
        if picked:
            return picked
        clip = self.project.clip_at(self.playhead) if self.project.clips else None
        return [clip] if clip is not None else []

    def copy_properties(self) -> None:
        picked = self._picked_clips()
        if len({clip.link_id or clip.id for clip in picked}) != 1 or not picked:
            self._status("先选择一个片段再复制属性")
            return
        source = next((clip for clip in picked if clip.kind != CLIP_AUDIO), picked[0])
        self.copied_properties = copy.deepcopy(source)
        self._status("已复制片段属性")

    def paste_properties(self) -> None:
        source = self.copied_properties
        targets = self._picked_clips()
        if source is None or not targets:
            self._status("没有可粘贴的属性")
            return
        self.checkpoint()
        for clip in targets:
            if clip.kind == CLIP_AUDIO:
                clip.gain_db = source.gain_db
                clip.fade_in = min(source.fade_in, clip.duration)
                clip.fade_out = min(source.fade_out, clip.duration)
                clip.eq = copy.deepcopy(source.eq)
                clip.enhance = source.enhance
                continue
            clip.fade_in = min(source.fade_in, clip.duration)
            clip.fade_out = min(source.fade_out, clip.duration)
            clip.transform = copy.deepcopy(source.transform)
            if clip.kind in (CLIP_VIDEO, CLIP_IMAGE) and source.kind in (CLIP_VIDEO, CLIP_IMAGE):
                clip.grade = copy.deepcopy(source.grade)
        self.dirty = True
        self._refresh(preserve_inspector=True)
        self._status(f"已粘贴属性到 {len(targets)} 个片段")

    def copy_grade(self) -> None:
        picked = [clip for clip in self._picked_clips() if clip.kind in (CLIP_VIDEO, CLIP_IMAGE)]
        if not picked:
            self._status("先选择一个视频片段再复制调色")
            return
        self.copied_grade = copy.deepcopy(picked[0].grade)
        self._status("已复制调色")

    def paste_grade(self) -> None:
        targets = [clip for clip in self._picked_clips() if clip.kind in (CLIP_VIDEO, CLIP_IMAGE)]
        if self.copied_grade is None or not targets:
            self._status("没有可粘贴的调色")
            return
        self.checkpoint()
        for clip in targets:
            clip.grade = copy.deepcopy(self.copied_grade)
        self.dirty = True
        self._refresh(preserve_inspector=True)
        self._status(f"已粘贴调色到 {len(targets)} 个片段")

    def duplicate_selection(self) -> None:
        project = self.project
        picked = self._picked_clips()
        if project is None or not picked:
            self._status("先选择要复制的片段")
            return
        self.checkpoint()
        t0 = min(clip.start for clip in picked)
        t1 = max(clip.end for clip in picked)
        links: dict[str, str] = {}
        made: set[str] = set()
        for original in picked:
            clone = original.deep_copy()
            clone.start = original.start - t0 + t1
            if original.link_id:
                if original.link_id not in links:
                    links[original.link_id] = new_id()
                clone.link_id = links[original.link_id]
            project.clips.append(clone)
            made.add(clone.id)
        project.sanitize()
        self.selected_ids = made
        self.dirty = True
        self._refresh()
        self._status(f"已复制 {len(made)} 个片段")

    def freeze_frame(self, hold: float = 2.0) -> None:
        project = self.project
        if project is None:
            return
        t = self.playhead
        target = next(
            (
                clip
                for clip in project.clips
                if clip.id in self.selected_ids
                and clip.kind == CLIP_VIDEO
                and not clip.freeze
                and clip.start <= t < clip.end
            ),
            None,
        )
        if target is None:
            self._status("先选择播放头下的视频片段再冻结")
            return
        source = target.source_time(t)
        asset = project.asset(target.asset_id)
        if target.reversed and asset is not None:
            source = max(0.0, asset.duration - source - 0.001)
        self.checkpoint()
        project.split({target.id}, t)
        for clip in project.clips:
            if clip.track_id == target.track_id and clip.start >= t - 0.0001:
                clip.start += hold
        frozen = Clip(
            asset_id=target.asset_id,
            start=t,
            duration=hold,
            source_start=source,
            kind=CLIP_VIDEO,
            track_id=target.track_id,
        )
        frozen.freeze = True
        frozen.grade = copy.deepcopy(target.grade)
        frozen.transform = copy.deepcopy(target.transform)
        project.clips.append(frozen)
        project.sanitize()
        self.selected_ids = {frozen.id}
        self.current_clip_id = frozen.id
        self.dirty = True
        self._refresh()
        self.seek(t)
        self._status(f"已在播放头插入 {hold:g} 秒冻结帧")

    def reverse_selection(self) -> None:
        project = self.project
        if project is None:
            return
        picked = [clip for clip in self._picked_clips() if not clip.freeze]
        if not picked:
            self._status("先选择要倒放的片段")
            return
        self.checkpoint()
        for clip in picked:
            asset = project.asset(clip.asset_id)
            if asset is None:
                continue
            clip.source_start = max(0.0, asset.duration - (clip.source_start + clip.source_length))
            clip.reversed = not clip.reversed
        project.sanitize()
        self.dirty = True
        self._refresh(preserve_inspector=True)
        self._status("已切换倒放")

    def ripple_trim(self, head: bool) -> None:
        project = self.project
        if project is None:
            return
        t = self.playhead
        under = [clip for clip in project.clips if clip.start < t < clip.end]
        picked = [clip for clip in under if clip.id in self.selected_ids]
        tracks = {clip.track_id for clip in (picked or under)}
        if not picked:
            tracks = {track.id for track in project.tracks}
        edges = [clip for clip in under if clip.track_id in tracks]
        if not edges:
            self._status("播放头下没有可裁剪的片段")
            return
        start = max(clip.start for clip in edges) if head else t
        end = t if head else min(clip.end for clip in edges)
        if end - start < 0.5 / max(project.fps, 1.0):
            self._status("可裁剪的范围太小")
            return
        self.checkpoint()
        self._ripple_remove_range(start, end, tracks)
        project.sanitize()
        self.dirty = True
        self._refresh()
        self.seek(start if head else end)
        self._status("已波纹裁剪")

    def _ripple_remove_range(self, start: float, end: float, tracks: set[str]) -> None:
        project = self.project
        if project is None:
            return
        project.remove_range(start, end, tracks)

    def jump_edit(self, direction: int) -> None:
        project = self.project
        if project is None:
            return
        edges = sorted(
            {clip.start for clip in project.clips} | {clip.end for clip in project.clips}
        )
        if not edges:
            return
        if direction > 0:
            target = next((edge for edge in edges if edge > self.playhead + 0.0001), project.duration)
        else:
            target = next(
                (edge for edge in reversed(edges) if edge < self.playhead - 0.0001), 0.0
            )
        self.seek(target)

    def reveal_in_media(self) -> None:
        picked = self._picked_clips()
        if not picked:
            return
        asset_id = picked[0].asset_id
        if self.bin_search.text():
            self.bin_search.clear()
        self._reload_bin()
        for row in range(self.bin.count()):
            item = self.bin.item(row)
            if item.data(ASSET_ROLE) == asset_id:
                self.bin.setCurrentItem(item)
                self.bin.scrollToItem(item)
                break
        self._status("已在素材库中显示")


    def add_transition(self, kind: str) -> None:
        if not self.project or not self.selected_ids:
            self._status("先选择片段，Ctrl+D 添加转场")
            return
        self.checkpoint()
        applied = 0
        for clip_id in self.selected_ids:
            clip = self.project.clip(clip_id)
            if clip is None:
                continue
            previous = self.project.previous_clip(clip.id)
            if previous is None or abs(clip.start - previous.end) > 0.01:
                continue
            self.project.set_transition(clip.id, kind, 0.5)
            applied += 1
        if not applied:
            self.undo_stack.pop()
            self._status("转场需要与前一片段相邻")
            return
        self.dirty = True
        self._refresh(preserve_inspector=True)
        self._status("已添加转场")

    def detach_audio(self) -> None:
        if not self.project or not self.selected_ids:
            return
        self.checkpoint()
        applied = 0
        for clip_id in list(self.selected_ids):
            clip = self.project.clip(clip_id)
            if clip is None or clip.kind == CLIP_AUDIO:
                continue
            asset = self.project.asset(clip.asset_id)
            if asset is None or not asset.has_audio:
                continue
            self.project.link_audio(clip)
            applied += 1
        if not applied:
            self.undo_stack.pop()
            self._status("所选片段没有可分离的音频")
            return
        self.dirty = True
        self._refresh(preserve_inspector=True)
        self._status("已分离音频到音频轨")

    def add_text_clip(self) -> None:
        self._add_generated_clip(CLIP_TEXT, "文字")

    def add_solid_clip(self) -> None:
        self._add_generated_clip(CLIP_SOLID, "色块")

    def _add_generated_clip(self, kind: str, label: str) -> None:
        if self.project is None:
            self.project = Project()
        self.checkpoint()
        track = self.project.video_tracks()[0]
        duration = 3.0
        start = self.playhead
        clip = Clip(
            kind=kind,
            start=start,
            duration=duration,
            track_id=track.id,
            text=TextSpec(text=label if kind == CLIP_TEXT else "", size=0.08),
        )
        clip.grade = copy.deepcopy(Clip().grade)
        self.project.clips.append(clip)
        self.selected_ids = {clip.id}
        self.dirty = True
        self._refresh()
        self.seek(start)
        self._status(f"已添加{label}片段")

    def add_track(self, kind: str = "video") -> None:
        if self.project is None:
            self.project = Project()
        self.checkpoint()
        track = self.project.add_track(kind)
        self.dirty = True
        self._refresh()
        self._status(f"已新增轨道 {track.name}")

    def add_marker(self) -> None:
        if not self.project:
            return
        self.checkpoint()
        self.project.markers.append(round(self.playhead, 3))
        self.project.markers = sorted(set(self.project.markers))
        self.dirty = True
        self.timeline.update()
        self._status(f"已添加标记 {format_time(self.playhead, False)}")

    def set_in_point(self) -> None:
        if not self.project:
            return
        self.project.in_point = self.playhead
        self._status(f"入点 {format_time(self.playhead, False)}")

    def set_out_point(self) -> None:
        if not self.project:
            return
        self.project.out_point = self.playhead
        self._status(f"出点 {format_time(self.playhead, False)}")

    def clear_range(self) -> None:
        if not self.project:
            return
        self.project.in_point = None
        self.project.out_point = None
        self._status("已清除入点/出点")

    def toggle_snapping(self) -> None:
        self.timeline.snapping = not self.timeline.snapping
        self._sync_chips()
        self._status("吸附已" + ("开启" if self.timeline.snapping else "关闭"))

    def toggle_sticky(self) -> None:
        self.timeline.sticky = not self.timeline.sticky
        self._sync_chips()
        self._status("粘性边缘已" + ("开启" if self.timeline.sticky else "关闭"))

    def toggle_skimming(self) -> None:
        self.timeline.skimming = not self.timeline.skimming
        self._sync_chips()
        self._status("擦洗预览已" + ("开启" if self.timeline.skimming else "关闭"))

    def _skim_to(self, time: float) -> None:
        """Hovering the timeline shows that frame, leaving the playhead where it is."""
        project = self.project
        if project is None or self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            return
        track = self._primary_track()
        if track is None:
            return
        clip = project.clip_at(time, track.id)
        if clip is None or clip.kind in (CLIP_TEXT, CLIP_SOLID):
            return
        self._activate_clip(clip, time)

    def _skim_end(self) -> None:
        """The pointer left the timeline: the viewer goes back to the playhead."""
        project = self.project
        if project is None:
            return
        track = self._primary_track()
        clip = project.clip_at(self.playhead, track.id) if track is not None else None
        if clip is not None and clip.kind not in (CLIP_TEXT, CLIP_SOLID):
            self._activate_clip(clip, self.playhead)

    def timeline_zoom_in(self) -> None:
        self.timeline.zoom_in()

    def timeline_zoom_out(self) -> None:
        self.timeline.zoom_out()

    def timeline_fit(self) -> None:
        self.timeline.fit()

    def thumbnails_enabled(self) -> bool:
        value = self._settings.value("timeline_thumbnails", True)
        if isinstance(value, str):
            return value.strip().lower() not in ("false", "0", "")
        return bool(value)

    def toggle_thumbnails(self, on: bool) -> None:
        self._settings.setValue("timeline_thumbnails", bool(on))
        self.timeline.set_thumbnails(bool(on))
        self._sync_chips()
        self._status("时间线缩略图已开启" if on else "时间线缩略图已关闭（按类型显示平色）")

    def set_hdr(self, on: bool) -> None:
        """The sequence in HDR (HLG) or SDR (Rec. 709), an undoable edit."""
        project = self.project
        if project is None or project.hdr == on:
            self._sync_hdr_actions()
            return
        self.checkpoint()
        project.hdr = bool(on)
        self.dirty = True
        self._sync_hdr_actions()
        self._refresh()
        self._status(
            "序列换成 HDR（HLG）：导出为 10-bit HEVC"
            if on
            else "序列换成 SDR（Rec. 709）：HDR 素材会转换过来"
        )

    def _sync_hdr_actions(self) -> None:
        project = self.project
        on = bool(project and project.hdr)
        self.range_hdr_action.setChecked(on)
        self.range_sdr_action.setChecked(not on)

    # -- captions ----------------------------------------------------------
    def import_captions(self) -> None:
        if self.project is None:
            self._status("请先导入素材或打开项目。")
            return
        path, _ = QFileDialog.getOpenFileName(
            self, "导入字幕", "", "字幕文件 (*.srt *.vtt);;所有文件 (*.*)"
        )
        if not path:
            return
        try:
            blocks = caption_layout(read_subtitles(path))
        except CaptionError as error:
            QMessageBox.warning(self, "无法导入字幕", str(error))
            return
        self.checkpoint()
        self.project.set_captions(blocks)
        self.captions_visible_action.setChecked(True)
        self.dirty = True
        self._refresh()
        self._status(f"已导入 {len(self.project.captions)} 条字幕")

    def export_captions(self) -> None:
        if self.project is None or not self.project.captions:
            self._status("当前项目没有字幕。")
            return
        path, _ = QFileDialog.getSaveFileName(self, "导出字幕", "subtitles.srt", "SRT 字幕 (*.srt)")
        if not path:
            return
        write_subtitles(self.project.captions, path)
        self._status(f"字幕已导出：{Path(path).name}")

    def auto_transcribe(self) -> None:
        if self.project is None or not self.project.assets:
            self._status("请先导入素材。")
            return
        asset = self._transcribe_target()
        if asset is None:
            self._status("没有可转写的素材。")
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            blocks = transcribe(asset.path)
        except CaptionError as error:
            QApplication.restoreOverrideCursor()
            QMessageBox.information(self, "自动转写不可用", str(error))
            return
        except Exception as error:  # noqa: BLE001 - surfaced to the user
            QApplication.restoreOverrideCursor()
            QMessageBox.warning(self, "自动转写失败", str(error))
            return
        finally:
            if QApplication.overrideCursor() is not None:
                QApplication.restoreOverrideCursor()
        self.checkpoint()
        self.project.set_captions(blocks)
        self.captions_visible_action.setChecked(True)
        self.dirty = True
        self._refresh()
        self._status(f"已生成 {len(self.project.captions)} 条字幕")

    def _transcribe_target(self):
        clip = self.project.clip(next(iter(self.selected_ids), "")) if self.selected_ids else None
        if clip is not None:
            asset = self.project.asset(clip.asset_id)
            if asset is not None:
                return asset
        return self.project.assets[0] if self.project.assets else None

    def toggle_captions(self, visible: bool) -> None:
        if self.project is None:
            return
        self.project.captions_hidden = not visible
        self.dirty = True
        self._update_caption_label()

    def clear_captions(self) -> None:
        if self.project is None or not self.project.captions:
            return
        self.checkpoint()
        self.project.set_captions([])
        self.dirty = True
        self._refresh()
        self._status("已清除字幕")

    # -- caption editing on the timeline ----------------------------------
    def _edit_caption(self, index: int) -> None:
        project = self.project
        if project is None or not (0 <= index < len(project.captions)):
            return
        block = project.captions[index]
        dialog = QDialog(self)
        dialog.setWindowTitle("编辑字幕")
        dialog.setMinimumWidth(360)
        form = QFormLayout(dialog)
        text = QLineEdit(block.text)
        start = QDoubleSpinBox()
        start.setRange(0.0, 36000.0)
        start.setDecimals(3)
        start.setSingleStep(0.1)
        start.setSuffix(" s")
        start.setValue(block.start)
        end = QDoubleSpinBox()
        end.setRange(0.0, 36000.0)
        end.setDecimals(3)
        end.setSingleStep(0.1)
        end.setSuffix(" s")
        end.setValue(block.end)
        form.addRow("文字", text)
        form.addRow("开始", start)
        form.addRow("结束", end)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        self._apply_caption_edit(index, text.text(), start.value(), end.value())

    def _apply_caption_edit(self, index: int, text: str, start: float, end: float) -> None:
        project = self.project
        if project is None or not (0 <= index < len(project.captions)):
            return
        blocks = list(project.captions)
        blocks[index] = type(project.captions[index])(
            start=max(0.0, start), end=max(start + 0.05, end), text=text
        )
        self.checkpoint()
        project.set_captions(blocks)
        self.timeline.caption_index = None
        self.dirty = True
        self._refresh()
        self._update_caption_label()
        self._status("已更新字幕")

    def _delete_caption(self, index: int) -> None:
        project = self.project
        if project is None or not (0 <= index < len(project.captions)):
            return
        self.checkpoint()
        blocks = list(project.captions)
        del blocks[index]
        project.set_captions(blocks)
        self.timeline.caption_index = None
        self.dirty = True
        self._refresh()
        self._update_caption_label()
        self._status("已删除该条字幕")

    def caption_style_dialog(self) -> None:
        if self.project is None:
            return
        style = self.project.caption_style
        dialog = QDialog(self)
        dialog.setWindowTitle("字幕样式")
        form = QFormLayout(dialog)
        size = QDoubleSpinBox()
        size.setRange(0.02, 0.2)
        size.setSingleStep(0.005)
        size.setDecimals(3)
        size.setValue(style.size)
        position = QDoubleSpinBox()
        position.setRange(0.0, 1.0)
        position.setSingleStep(0.01)
        position.setDecimals(2)
        position.setValue(style.y)
        outline = QCheckBox("描边")
        outline.setChecked(style.outline)
        selected = {"color": QColor(style.color)}
        colour_button = QPushButton("文字颜色")
        colour_button.setStyleSheet(f"background: {selected['color'].name()}; color: #0A0A0A;")

        def pick_colour() -> None:
            colour = QColorDialog.getColor(selected["color"], dialog, "字幕颜色")
            if colour.isValid():
                selected["color"] = colour
                colour_button.setStyleSheet(f"background: {colour.name()}; color: #0A0A0A;")

        colour_button.clicked.connect(pick_colour)
        form.addRow("字号（画面比例）", size)
        form.addRow("垂直位置", position)
        form.addRow(outline)
        form.addRow(colour_button)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        self.checkpoint()
        self.project.caption_style = CaptionStyle(
            size=size.value(),
            y=position.value(),
            color=selected["color"].name(),
            outline=outline.isChecked(),
        )
        self.dirty = True
        self._refresh()
        self._update_caption_label()

    # -- beat editing ------------------------------------------------------
    def cut_to_beats(self) -> None:
        if self.project is None or not self.project.clips:
            self._status("请先把音乐放到时间线。")
            return
        clip = self._beat_source()
        if clip is None:
            self._status("没有找到可分析的音乐片段。")
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            beats = beats_of_clip(self.project, clip)
        except BeatError as error:
            QApplication.restoreOverrideCursor()
            QMessageBox.warning(self, "无法分析节拍", str(error))
            return
        except Exception as error:  # noqa: BLE001 - surfaced to the user
            QApplication.restoreOverrideCursor()
            QMessageBox.warning(self, "无法分析节拍", str(error))
            return
        finally:
            if QApplication.overrideCursor() is not None:
                QApplication.restoreOverrideCursor()
        if not beats:
            self._status("没有检测到明显的节拍。")
            return
        self.checkpoint()
        made = cut_to_beat(self.project, beats, limit=clip.end)
        self.dirty = True
        self._refresh()
        self._status(f"{len(beats)} 个节拍 · 完成 {made} 次切割")

    def _beat_source(self) -> Clip | None:
        if self.project is None:
            return None
        for clip_id in self.selected_ids:
            clip = self.project.clip(clip_id)
            if clip is not None and clip.kind == CLIP_AUDIO:
                return clip
        audio = [clip for clip in self.project.clips if clip.kind == CLIP_AUDIO]
        if audio:
            return audio[0]
        for track in self.project.tracks:
            if track.is_video:
                continue
            pool = self.project.clips_on(track.id)
            if pool:
                return pool[0]
        return self.project.clips[0]

    # -- autosave ----------------------------------------------------------
    def _autosave(self) -> None:
        if self.project is None or not self.dirty:
            return
        try:
            save_project(self.project, self._autosave_path)
        except OSError:
            pass

    def offer_recovery(self) -> None:
        if not self._autosave_path.is_file():
            return
        answer = QMessageBox.question(
            self,
            "恢复项目？",
            "发现上次自动保存的项目，是否恢复？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            try:
                self._autosave_path.unlink()
            except OSError:
                pass
            return
        try:
            self.project = load_project(self._autosave_path)
        except Exception:  # noqa: BLE001 - a broken recovery file is simply dropped
            self._status("自动保存的项目无法读取。")
            return
        self.project_path = None
        self.dirty = True
        self._refresh()
        self.seek(0.0)

    # -- magic / agents ----------------------------------------------------
    def magic_prompt(self) -> "MagicDialog":
        """Magic 是一个非模态工具窗：开着它也能继续看时间线、拖片段。"""
        dialog = self._magic_window
        if dialog is None:
            dialog = MagicDialog(self)
            self._magic_window = dialog
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()
        dialog.input.setFocus()
        return dialog

    def auto_edit(
        self,
        seconds: float | None = None,
        portrait: bool = False,
        title: str | None = None,
        pace: str = "normal",
    ) -> None:
        """自动成片：整库挑镜头重剪，并在时间线上演一遍（一次可撤销，点一下就跳过演出）。"""
        if self.project is None or not self.project.assets:
            self._status("先在素材库导入素材")
            return
        if self._magic_show is not None:
            self._magic_show.finish_now()
        if isinstance(seconds, bool):
            seconds = None
        if portrait:
            self.project.width, self.project.height = 1080, 1920
        self._status("正在分析素材…")
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        QApplication.processEvents()

        def progress(index: int, total: int, name: str) -> None:
            self._status(f"正在分析 {index + 1}/{total}：{name}")
            QApplication.processEvents()

        try:
            decision = auto.plan(
                self.project,
                auto.Recipe(seconds=seconds, pace=pace, title=title, loop=True),
                on_progress=progress,
            )
        finally:
            QApplication.restoreOverrideCursor()
        if decision is None:
            self._status("自动成片没做成：素材不够，或画面读不出来")
            return
        self.checkpoint()
        auto.apply(self.project, decision)
        self.dirty = True
        self.seek(0.0)
        self._refresh()
        sentence = auto.note(decision)

        def done() -> None:
            self._magic_show = None
            self._status(sentence)

        self._magic_show = MagicShow(self.timeline, self.project, decision, on_finish=done)
        self._magic_show.start()

    def delivery_edit(self, seconds: float | None = None) -> None:
        """按交付标准整库出片：素材库里每条视频各出一条竖屏成片，导出到选的文件夹。"""
        if self._delivery_worker is not None:
            self._status("正在出片，等这一批跑完")
            return
        if self.project is None or not self.project.assets:
            self._status("先在素材库导入口播素材")
            return
        assets = [
            item
            for item in self.project.assets
            if item.kind == CLIP_VIDEO and Path(item.path).is_file()
        ]
        if not assets:
            self._status("素材库里没有可用的视频")
            return
        start = remembered_export_dir() or (Path.home() / "Desktop")
        delivery_log(f"整库直出：{len(assets)} 条素材，默认目录 {start}")
        folder = QFileDialog.getExistingDirectory(self, "成片导出到哪个文件夹", str(start))
        target = Path(folder) if folder else start  # 没选就落到上次的导出目录
        delivery_log(f"选择目录返回 {folder!r}，实际用 {target}")
        if not target.is_dir():
            self._status("没有可用的导出文件夹")
            return
        try:
            remember_export_dir(target)
            worker = DeliveryWorker(
                assets,
                target,
                seconds=seconds,
                remote={
                    "base_url": str(self._settings.value("magic_base_url", "") or ""),
                    "api_key": str(self._settings.value("magic_api_key", "") or ""),
                    "model": str(self._settings.value("magic_model", "") or ""),
                },
            )
            self._delivery_rows = []
            self._delivery_worker = worker
            worker.progress.connect(
                lambda index, total, name: self._status(f"正在出第 {index}/{total} 条：{name}")
            )
            worker.exported.connect(self._delivery_one)
            worker.failed.connect(lambda text: self._delivery_rows.append(f"失败 · {text}"))
            worker.finished_all.connect(self._delivery_finished)
            self._status(f"按交付标准出片：共 {len(assets)} 条…")
            delivery_log("worker.start()")
            worker.start()
            delivery_log("worker.start() 返回")
        except Exception as error:  # noqa: BLE001 - 现场记日志，别静默失败
            import traceback

            delivery_log("delivery_edit 出错：" + traceback.format_exc())
            self._status(f"出片启动失败：{error}")
            QMessageBox.warning(self, "出片启动失败", f"{error}")

    def _delivery_one(self, path: str, summary: str, failed: list) -> None:
        """一条出完：记下验收结果，最后一起给用户看。"""
        tail = f"（未达标：{'、'.join(failed)}）" if failed else ""
        self._delivery_rows.append(f"{Path(path).name} · {summary}{tail}")
        self._status(f"已出 {Path(path).name} · {summary}")

    def _delivery_finished(self) -> None:
        worker, self._delivery_worker = self._delivery_worker, None
        if worker is not None:
            worker.wait(3000)
        rows = list(self._delivery_rows)
        self._delivery_rows = []
        broken = [item for item in rows if item.startswith("失败")]
        title = "成片出完了" if not broken else "成片出完了（有失败）"
        QMessageBox.information(self, title, "\n".join(rows) or "没有产出成片")

    def improve_edit(
        self,
        seconds: float | None = None,
        title: str | None = None,
        only: list[str] | None = None,
        skip: list[str] | None = None,
    ) -> None:
        """改进现有剪辑：保留顺序与音乐，只做去重、删弱镜头、补空隙、卡拍、统一曝光。"""
        if self.project is None:
            self._status("先导入素材或打开项目")
            return
        if self._magic_show is not None:
            self._magic_show.finish_now()
        if isinstance(seconds, bool):
            seconds = None
        self._status("正在检查现有剪辑…")
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        QApplication.processEvents()

        def progress(index: int, total: int, name: str) -> None:
            self._status(f"正在检查 {index + 1}/{total}：{name}")
            QApplication.processEvents()

        try:
            report = improve.improve(
                self.project,
                seconds=seconds,
                title=title,
                only=only,
                skip=skip,
                on_progress=progress,
            )
        finally:
            QApplication.restoreOverrideCursor()
        if report is None:
            self._status("时间线上至少要两个镜头才能改进")
            return
        self.dirty = True
        self._refresh()
        sentence = report.get("note") or "改进完成"

        def done() -> None:
            self._magic_show = None
            self._status(sentence)

        self._magic_show = MagicShow(self.timeline, self.project, auto.Decision(shots=[]), on_finish=done)
        self._magic_show.start()

    def magic_shortcut(self) -> None:
        """mac 的 ⌘K：一句快捷键唤出 Magic。"""
        self.magic_prompt()

    def _agent_checkpoint(self) -> None:
        self.checkpoint()
        self.dirty = True

    def _poll_agent(self) -> None:
        if not self._agent.drain(self._handle_agent_message):
            return
        if self.project is not None:
            self.project.sanitize()
        self.dirty = True
        self._refresh(preserve_inspector=True)

    def _handle_agent_message(self, payload: dict) -> dict:
        response = self._rpc.handle(payload)
        if response is None:
            return {"jsonrpc": "2.0", "id": payload.get("id"), "result": {}}
        return response

    def copy_mcp_config(self) -> None:
        config = {
            "mcpServers": {
                "editroom": {
                    "command": sys.executable,
                    "args": ["-m", "editroom.mcp_server"],
                    "cwd": str(Path(__file__).resolve().parents[1]),
                }
            }
        }
        QApplication.clipboard().setText(json.dumps(config, ensure_ascii=False, indent=2))
        self._status("MCP 配置已复制，粘贴到 Claude / Codex 的 MCP 设置里即可")


    # -- project files -----------------------------------------------------
    def open_project(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "打开项目", "", "Editroom 项目 (*.editroom.json *.json)")
        if not path:
            return
        self.open_project_path(Path(path))

    def open_project_path(self, path: Path | str) -> None:
        source = Path(path)
        try:
            project = load_project(source)
        except Exception as exc:  # noqa: BLE001 - report any parse failure
            QMessageBox.critical(self, "无法打开项目", str(exc))
            return
        misses = missing_assets(project)
        if misses:
            answer = QMessageBox.question(
                self,
                "缺少素材",
                f"有 {len(misses)} 个素材找不到，是否立即重新定位？",
            )
            if answer == QMessageBox.StandardButton.Yes:
                for asset in list(misses):
                    replacement, _ = QFileDialog.getOpenFileName(
                        self, f"重新定位 {asset.name}", "", MEDIA_FILTER
                    )
                    if replacement:
                        relocate_asset(project, asset.id, replacement)
        if self.project is None and not self.dirty:
            document = self._doc()
        else:
            document = Document()
            self.documents.append(document)
        document.project = project
        document.path = source
        document.dirty = False
        document.undo_stack.clear()
        document.redo_stack.clear()
        document.selected_ids.clear()
        document.current_clip_id = None
        document.playhead = 0.0
        self.current_doc = self.documents.index(document)
        self.player.pause()
        self._refresh()
        self.seek(0.0)
        self._status(f"已打开 {document.title}")

    def save_project(self) -> bool:
        document = self._doc()
        if document.project is None:
            self._status("没有可保存的项目")
            return False
        if document.path is None:
            return self.save_project_as()
        save_project(document.project, document.path)
        document.dirty = False
        self._refresh()
        self._status(f"已保存 {document.path.name}")
        return True

    def save_project_as(self) -> bool:
        document = self._doc()
        if document.project is None:
            return False
        path, _ = QFileDialog.getSaveFileName(
            self,
            "保存项目",
            str((document.path or Path.home() / "未命名.editroom.json")),
            "Editroom 项目 (*.editroom.json)",
        )
        if not path:
            return False
        if not path.endswith(".json"):
            path += ".editroom.json"
        document.path = Path(path)
        save_project(document.project, document.path)
        document.dirty = False
        self._refresh()
        self._status(f"已保存 {document.path.name}")
        return True

    # -- preview / export --------------------------------------------------
    def render_preview(self) -> None:
        if not self.project or not self.project.clips:
            return
        settings = ExportSettings(height=360, quality="web", loudness=None, preset="ultrafast", max_bitrate=None)
        temp = Path(tempfile.gettempdir()) / "editroom_preview.mp4"
        snapshot = copy.deepcopy(self.project)
        try:
            self._status("正在渲染合成预览…")
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
            export_media(snapshot, temp, settings)
        except RenderError as exc:
            QApplication.restoreOverrideCursor()
            QMessageBox.critical(self, "预览渲染失败", str(exc))
            return
        finally:
            if QApplication.overrideCursor() is not None:
                QApplication.restoreOverrideCursor()
        self.player.pause()
        self._preview_temp = temp
        self.player.setSource(QUrl.fromLocalFile(str(temp)))
        self.current_clip_id = None
        self.player.play()
        self._status("合成预览已开始播放（低分辨率草稿）")

    def export_video(self) -> None:
        if self.project is None or not self.project.clips:
            self._status("时间线为空，无法导出")
            return
        dialog = ExportDialog(self.project, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        settings = dialog.result_settings()
        output = dialog.output_path
        if output is None:
            suggested = suggest_output(self.project, settings)
            remembered = remembered_export_dir()
            if remembered is not None:
                suggested = remembered / suggested.name
            path, _ = QFileDialog.getSaveFileName(
                self, "导出到", str(suggested), f"*{settings.extension}"
            )
            if not path:
                return
            output = Path(path)
        if output.suffix.lower() != settings.extension:
            output = output.with_suffix(settings.extension)
        remember_export_dir(output.parent)
        source_paths = {Path(asset.path).resolve() for asset in self.project.assets if asset.path}
        if output.resolve() in source_paths:
            QMessageBox.warning(self, "导出路径无效", "不能覆盖原始素材，请选择另一个文件名。")
            return
        if output.exists():
            answer = QMessageBox.question(self, "文件已存在", "覆盖已有文件？")
            if answer != QMessageBox.StandardButton.Yes:
                return

        self.player.pause()
        self._export_output = output
        progress = QProgressDialog(f"正在导出 {output.name}", "取消", 0, 1000, self)
        progress.setWindowTitle("导出")
        progress.setWindowModality(Qt.WindowModality.WindowModal)
        progress.setMinimumDuration(0)
        progress.setValue(0)
        self._export_dialog = progress

        snapshot = copy.deepcopy(self.project)
        worker = ExportWorker(snapshot, output, settings)
        started = time.monotonic()

        def show_progress(value: float) -> None:
            progress.setValue(int(value * 1000))
            if value <= 0.01:
                progress.setLabelText(f"正在导出 {output.name} · 准备中…")
                return
            spent = time.monotonic() - started
            left = spent / max(value, 0.001) * (1.0 - value)
            progress.setLabelText(
                f"正在导出 {output.name} · {value * 100:.0f}%（约剩 {max(0, int(round(left)))} 秒）"
            )

        worker.progress.connect(show_progress)
        worker.succeeded.connect(lambda path, duration, audio: self._export_succeeded(Path(path), duration))
        worker.failed.connect(self._export_failed)
        progress.canceled.connect(self._cancel_export)
        self._export_worker = worker
        worker.start()

    def _cancel_export(self) -> None:
        if self._export_worker is not None:
            self._export_worker.cancelled = True

    def _export_succeeded(self, output: Path, duration: float) -> None:
        self._close_export_dialog()
        self._status(f"导出完成：{output.name}")
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Information)
        box.setWindowTitle("导出完成")
        box.setText(f"已导出 {format_time(duration)} 到：\n{output}")
        open_button = box.addButton("打开所在文件夹", QMessageBox.ButtonRole.ActionRole)
        box.addButton(QMessageBox.StandardButton.Ok)
        box.exec()
        if box.clickedButton() is open_button:
            self._reveal_file(output)

    def _reveal_file(self, path: Path) -> None:
        if os.name == "nt":
            subprocess.Popen(["explorer", "/select,", str(path)])
        else:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.parent)))

    def _export_failed(self, message: str) -> None:
        self._close_export_dialog()
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Critical)
        box.setWindowTitle("导出失败")
        box.setText("FFmpeg 未能完成导出。")
        box.setDetailedText(message[-16000:])
        box.exec()

    def _close_export_dialog(self) -> None:
        if self._export_dialog is not None:
            self._export_dialog.close()
            self._export_dialog.deleteLater()
            self._export_dialog = None
        if self._export_worker is not None:
            self._export_worker.wait(2000)
            self._export_worker = None

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802 - Qt API
        for index, document in enumerate(self.documents):
            if not document.dirty or document.project is None:
                continue
            self.current_doc = index
            self._refresh()
            answer = QMessageBox.question(
                self,
                "保存更改？",
                f"{document.title} 有未保存的修改，是否保存？",
                QMessageBox.StandardButton.Save
                | QMessageBox.StandardButton.Discard
                | QMessageBox.StandardButton.Cancel,
            )
            if answer == QMessageBox.StandardButton.Cancel:
                event.ignore()
                return
            if answer == QMessageBox.StandardButton.Save and not self.save_project():
                event.ignore()
                return
        if self._export_worker is not None:
            self._export_worker.cancelled = True
            self._export_worker.wait(3000)
        if self._delivery_worker is not None:
            self._delivery_worker.stop()
            self._delivery_worker.wait(3000)
        if self._preview_temp and self._preview_temp.is_file():
            try:
                self._preview_temp.unlink()
            except OSError:
                pass
        self._autosave_timer.stop()
        self._agent_timer.stop()
        self._agent.stop()
        if not any(document.dirty for document in self.documents) and self._autosave_path.is_file():
            try:
                self._autosave_path.unlink()
            except OSError:
                pass
        event.accept()


def run() -> None:
    app = QApplication(sys.argv)
    app.setApplicationName("Editroom")
    app.setOrganizationName("Editroom")
    app.setStyle("Fusion")
    app.setFont(QFont("Microsoft YaHei UI", 9))
    app.setStyleSheet(theme.stylesheet(theme.saved()))
    if ICON_PATH.is_file():
        app.setWindowIcon(QIcon(str(ICON_PATH)))
    window = MainWindow()
    window.show()
    window.offer_recovery()
    sys.exit(app.exec())
