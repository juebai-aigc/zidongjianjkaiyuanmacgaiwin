"""Inspector panel: inspect and edit every clip/track parameter."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QConicalGradient, QIcon, QPainter, QPen
from PySide6.QtWidgets import (
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from . import theme
from .icons import curve_icon, curve_pixmap
from .model import (
    BLEND_MODES,
    CLIP_AUDIO,
    CLIP_IMAGE,
    CLIP_SOLID,
    CLIP_TEXT,
    CLIP_VIDEO,
    FADE_CURVES,
    FADE_CURVE_LABELS,
    HUE_RANGES,
    TRANSITION_KINDS,
    ChromaKey,
    Clip,
    ClipBlend,
    ClipMask,
    FilmGrain,
    HueSaturation,
    HueShift,
    Levels,
    Project,
    Shadow,
    starter_axis,
    starter_zoom,
)

TRANSITION_LABELS = {"dissolve": "叠化", "dipToBlack": "淡入黑场", "wipe": "擦除"}
MOVE_LABELS = (("无", ""), ("推近", "in"), ("拉远", "out"), ("推近并拉回", "inOut"))
ENHANCE_LABELS = (("关闭", "off"), ("降噪", "denoise"), ("人声隔离", "voice"))
EFFECT_LABELS = (
    ("蒙版", "mask"),
    ("绿幕抠像", "green_screen"),
    ("投影", "drop_shadow"),
    ("胶片颗粒", "grain"),
    ("色相/饱和度", "hue_saturation"),
    ("色阶", "levels"),
    ("混合模式", "blend"),
)
HUE_RANGE_LABELS = {
    "master": "全部",
    "reds": "红色",
    "yellows": "黄色",
    "greens": "绿色",
    "cyans": "青色",
    "blues": "蓝色",
    "magentas": "洋红",
}
BLEND_LABELS = {
    "normal": "正常",
    "darken": "变暗",
    "multiply": "正片叠底",
    "colorBurn": "颜色加深",
    "linearBurn": "线性加深",
    "lighten": "变亮",
    "screen": "滤色",
    "colorDodge": "颜色减淡",
    "add": "相加",
    "overlay": "叠加",
    "softLight": "柔光",
    "hardLight": "强光",
    "difference": "差值",
    "exclusion": "排除",
    "hue": "色相",
    "saturation": "饱和度",
    "color": "颜色",
    "luminosity": "明度",
}


def _spin(minimum: float, maximum: float, step: float, decimals: int = 2, suffix: str = "") -> QDoubleSpinBox:
    box = QDoubleSpinBox()
    box.setRange(minimum, maximum)
    box.setSingleStep(step)
    box.setDecimals(decimals)
    if suffix:
        box.setSuffix(suffix)
    box.setKeyboardTracking(False)
    box.setMaximumWidth(96)
    return box


class CurveButton(QPushButton):
    """A fade's shape drawn small, with the four curves in a menu (the Mac's CurveMenu)."""

    picked = Signal(str)

    def __init__(self, rising: bool, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.rising = rising
        self.curve = "linear"
        self.active = False
        self.setObjectName("chip")
        self.setFixedSize(42, 22)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clicked.connect(self._open_menu)
        self._refresh()

    def set_curve(self, curve: str, active: bool) -> None:
        self.curve = curve if curve in FADE_CURVES else "linear"
        self.active = bool(active)
        self.setToolTip(f"淡入形状：{FADE_CURVE_LABELS[self.curve]}" if self.rising
                        else f"淡出形状：{FADE_CURVE_LABELS[self.curve]}")
        self._refresh()

    def _colour(self) -> str:
        colours = theme.palette()
        return colours["accent"] if self.active else colours["text_dim"]

    def _refresh(self) -> None:
        self.setIcon(QIcon(curve_pixmap(self.curve, self.rising, self._colour(), 20, 11)))
        self.setIconSize(QSize(20, 11))

    def _open_menu(self) -> None:
        menu = QMenu(self)
        for curve in FADE_CURVES:
            action = menu.addAction(
                curve_icon(curve, self.rising, theme.palette()["text"]), FADE_CURVE_LABELS[curve]
            )
            action.setCheckable(True)
            action.setChecked(curve == self.curve)
            action.triggered.connect(lambda _checked=False, picked=curve: self._pick(picked))
        menu.exec(self.mapToGlobal(self.rect().bottomLeft()))

    def _pick(self, curve: str) -> None:
        self.set_curve(curve, self.active)
        self.picked.emit(self.curve)


class SliderRow(QWidget):
    """标签 + 细滑块 + 数值：Mac 检查器里最常见的参数行。"""

    valueChanged = Signal(float)

    def __init__(
        self,
        label: str,
        minimum: float,
        maximum: float,
        step: float = 0.01,
        decimals: int = 2,
        suffix: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.minimum = float(minimum)
        self.maximum = float(maximum)
        self.step = abs(float(step)) or 0.01
        self.decimals = decimals
        self.suffix = suffix
        self._loading = False
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        self.name = QLabel(label, objectName="dim")
        self.name.setFixedWidth(58)
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(0, 1000)
        self.slider.valueChanged.connect(self._moved)
        self.readout = QLabel(objectName="value")
        self.readout.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.readout.setFixedWidth(46)
        row.addWidget(self.name)
        row.addWidget(self.slider, 1)
        row.addWidget(self.readout)
        self.setValue(self.minimum)

    def value(self) -> float:
        span = self.maximum - self.minimum
        raw = self.minimum + span * (self.slider.value() / 1000.0)
        # 按步长取整，滑块也能精确落在 0 / 1 这类基准值上
        steps = round((raw - self.minimum) / self.step)
        return round(self.minimum + steps * self.step, self.decimals)

    def setValue(self, value: float) -> None:  # noqa: N802 - Qt 风格
        span = self.maximum - self.minimum
        clamped = max(self.minimum, min(self.maximum, float(value or 0.0)))
        self._loading = True
        self.slider.setValue(int(round((clamped - self.minimum) / span * 1000)) if span else 0)
        self._loading = False
        self._show()

    def _show(self) -> None:
        text = f"{self.value():.{self.decimals}f}{self.suffix}"
        self.readout.setText(text)

    def _moved(self) -> None:
        self._show()
        if not self._loading:
            self.valueChanged.emit(self.value())


class ColourWheel(QWidget):
    """A grade wheel: red/cyan across, green/magenta up. Drag the dot, double-click to centre it."""

    changed = Signal()

    def __init__(self, label: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.label = label
        self._x = 0.0
        self._y = 0.0
        self.setFixedSize(72, 72)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(f"{label}：拖动色轮调色，双击归零")

    def offset(self) -> tuple[float, float]:
        return self._x, self._y

    def setOffset(self, x: float, y: float) -> None:
        self._x = max(-1.0, min(1.0, float(x or 0.0)))
        self._y = max(-1.0, min(1.0, float(y or 0.0)))
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt API
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(2, 2, self.width() - 4, self.height() - 4)
        ring = QConicalGradient(rect.center(), 90)
        for position, colour in (
            (0.0, "#FF4D4D"),
            (0.17, "#FFB84D"),
            (0.33, "#FFE94D"),
            (0.5, "#4DFF8B"),
            (0.67, "#4DDBFF"),
            (0.83, "#7A6BFF"),
            (1.0, "#FF4D4D"),
        ):
            ring.setColorAt(position, QColor(colour))
        painter.setBrush(QBrush(ring))
        painter.setPen(QPen(QColor("#2C2C2C"), 1))
        painter.drawEllipse(rect)

        inner = rect.adjusted(11, 11, -11, -11)
        painter.setBrush(QColor("#131313"))
        painter.drawEllipse(inner)
        painter.setPen(QPen(QColor("#242424"), 1))
        centre = rect.center()
        painter.drawLine(QPointF(inner.left(), centre.y()), QPointF(inner.right(), centre.y()))
        painter.drawLine(QPointF(centre.x(), inner.top()), QPointF(centre.x(), inner.bottom()))

        radius = inner.width() / 2
        dot = QPointF(centre.x() + self._x * radius, centre.y() - self._y * radius)
        painter.setBrush(QColor("#F2F2F0"))
        painter.setPen(QPen(QColor("#0A0A0A"), 1))
        painter.drawEllipse(dot, 4.0, 4.0)
        painter.end()

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt API
        self._move_to(event.position())

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 - Qt API
        if event.buttons() & Qt.MouseButton.LeftButton:
            self._move_to(event.position())

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802 - Qt API
        del event
        self.setOffset(0.0, 0.0)
        self.changed.emit()

    def _move_to(self, position) -> None:
        rect = QRectF(2, 2, self.width() - 4, self.height() - 4).adjusted(11, 11, -11, -11)
        radius = max(1.0, rect.width() / 2)
        cx = (position.x() - rect.center().x()) / radius
        cy = (rect.center().y() - position.y()) / radius
        length = (cx * cx + cy * cy) ** 0.5
        if length > 1.0:
            cx, cy = cx / length, cy / length
        self.setOffset(cx, cy)
        self.changed.emit()


class Inspector(QScrollArea):
    beginEdit = Signal()
    changed = Signal()
    message = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.project: Project | None = None
        self.clip_id: str | None = None
        self._loading = False

        body = QWidget()
        self.setWidget(body)
        self.layout = QVBoxLayout(body)
        self.layout.setContentsMargins(12, 8, 12, 12)
        self.layout.setSpacing(6)

        self.title = QLabel("未选择片段")
        self.title.setStyleSheet("font-size: 13px; font-weight: 600;")
        self.layout.addWidget(self.title)
        self.subtitle = QLabel("在时间线或素材库中选择片段", objectName="faint")
        self.subtitle.setWordWrap(True)
        self.layout.addWidget(self.subtitle)

        self.track_group, self.track_form = self._section("轨道")
        self.hidden_box = QCheckBox("隐")
        self.hidden_box.setToolTip("隐藏轨道")
        self.muted_box = QCheckBox("静")
        self.muted_box.setToolTip("静音轨道")
        self.solo_box = QCheckBox("独")
        self.solo_box.setToolTip("独奏轨道")
        self.locked_box = QCheckBox("锁")
        self.locked_box.setToolTip("锁定轨道")
        flag_row = QHBoxLayout()
        flag_row.setSpacing(8)
        for box in (self.hidden_box, self.muted_box, self.solo_box, self.locked_box):
            box.toggled.connect(self._apply_track)
            flag_row.addWidget(box)
        flag_row.addStretch(1)
        self.track_form.addRow(flag_row)
        self.track_gain = _spin(-24, 12, 0.5, 1, " dB")
        self.track_gain.valueChanged.connect(self._apply_track)
        self.track_form.addRow("轨道增益", self.track_gain)

        self.timing_group, self.timing_form = self._section("时间")
        self.start_spin = _spin(0, 100000, 0.1, 3, " s")
        self.duration_spin = _spin(0.01, 100000, 0.1, 3, " s")
        self.speed_spin = _spin(0.05, 10, 0.05, 2, " x")
        self.fade_in_spin = _spin(0, 60, 0.1, 2, " s")
        self.fade_out_spin = _spin(0, 60, 0.1, 2, " s")
        self.start_spin.valueChanged.connect(self._apply_timing)
        self.duration_spin.valueChanged.connect(self._apply_timing)
        self.speed_spin.valueChanged.connect(self._apply_timing)
        self.fade_in_spin.valueChanged.connect(self._apply_timing)
        self.fade_out_spin.valueChanged.connect(self._apply_timing)
        self.timing_form.addRow("起始", self.start_spin)
        self.timing_form.addRow("时长", self.duration_spin)
        self.timing_form.addRow("速度", self.speed_spin)
        reverse_row = QHBoxLayout()
        self.reverse_box = QCheckBox("倒放")
        self.freeze_box = QCheckBox("冻结帧")
        self.reverse_box.toggled.connect(self._apply_timing)
        self.freeze_box.toggled.connect(self._apply_timing)
        reverse_row.addWidget(self.reverse_box)
        reverse_row.addWidget(self.freeze_box)
        self.timing_form.addRow(reverse_row)

        self.ramp_start = _spin(0.1, 5, 0.05, 2, " x")
        self.ramp_end = _spin(0.1, 5, 0.05, 2, " x")
        for box in (self.ramp_start, self.ramp_end):
            box.setMaximumWidth(58)
        ramp_row = QHBoxLayout()
        ramp_row.setSpacing(4)
        ramp_apply = QPushButton("应用")
        ramp_apply.setToolTip("按两端速度生成变速曲线")
        ramp_clear = QPushButton("清除")
        ramp_clear.setToolTip("清除变速曲线")
        ramp_apply.clicked.connect(self._apply_ramp)
        ramp_clear.clicked.connect(self._clear_ramp)
        ramp_row.addWidget(self.ramp_start)
        ramp_row.addWidget(self.ramp_end)
        ramp_row.addWidget(ramp_apply)
        ramp_row.addWidget(ramp_clear)
        self.timing_form.addRow("变速曲线", ramp_row)

        # Fades, split the way the Mac splits them: picture fades above, sound fades below.
        self.video_fade_group, self.video_fade_form = self._section("视频淡入淡出")
        (
            self.video_fade_in_slider,
            self.video_fade_in_pill,
            self.video_fade_in_curve,
            self.video_fade_out_slider,
            self.video_fade_out_pill,
            self.video_fade_out_curve,
        ) = self._fade_rows(self.video_fade_form)
        self.audio_fade_group, self.audio_fade_form = self._section("音频淡入淡出")
        (
            self.audio_fade_in_slider,
            self.audio_fade_in_pill,
            self.audio_fade_in_curve,
            self.audio_fade_out_slider,
            self.audio_fade_out_pill,
            self.audio_fade_out_curve,
        ) = self._fade_rows(self.audio_fade_form)

        self.transform_group, self.transform_form = self._section("变换")
        self.scale_spin = SliderRow("缩放", 0.05, 10, 0.01, 2)
        self.zoom_spin = SliderRow("镜头缩放", 0.05, 10, 0.01, 2)
        self.x_spin = SliderRow("水平", -1, 1, 0.01, 2)
        self.y_spin = SliderRow("垂直", -1, 1, 0.01, 2)
        for box in (self.scale_spin, self.zoom_spin, self.x_spin, self.y_spin):
            box.valueChanged.connect(self._apply_transform)
        self.transform_form.addRow(self.scale_spin)
        self.transform_form.addRow(self.zoom_spin)
        self.transform_form.addRow(self.x_spin)
        self.transform_form.addRow(self.y_spin)
        self.zoom_move_combo = QComboBox()
        for label, mode in MOVE_LABELS:
            self.zoom_move_combo.addItem(label, mode)
        self.zoom_move_combo.currentIndexChanged.connect(self._apply_zoom_move)
        self.pan_move_combo = QComboBox()
        for label, mode in MOVE_LABELS:
            self.pan_move_combo.addItem(label, mode)
        self.pan_move_combo.currentIndexChanged.connect(self._apply_pan_move)
        self.transform_form.addRow("镜头运动", self.zoom_move_combo)
        self.transform_form.addRow("画面平移", self.pan_move_combo)
        reset_transform = QPushButton("重置变换")
        reset_transform.clicked.connect(self._reset_transform)
        self.transform_form.addRow(reset_transform)

        self.grade_group, self.grade_form = self._section("调色")
        self.shadow_wheel, self.midtone_wheel, self.highlight_wheel = self._wheels()
        self.exposure_spin = SliderRow("曝光", -2, 2, 0.05, 2)
        self.contrast_spin = SliderRow("对比度", 0, 2, 0.02, 2)
        self.saturation_spin = SliderRow("饱和度", 0, 3, 0.02, 2)
        self.temperature_spin = SliderRow("色温", -1, 1, 0.02, 2)
        self.tint_spin = SliderRow("色调", -1, 1, 0.02, 2)
        self.shadows_spin = SliderRow("阴影", -1, 1, 0.02, 2)
        self.highlights_spin = SliderRow("高光", -1, 1, 0.02, 2)
        for box in (
            self.exposure_spin,
            self.contrast_spin,
            self.saturation_spin,
            self.temperature_spin,
            self.tint_spin,
            self.shadows_spin,
            self.highlights_spin,
        ):
            box.valueChanged.connect(self._apply_grade)
            self.grade_form.addRow(box)
        self.lut_row = QHBoxLayout()
        self.lut_label = QLabel("未加载")
        self.lut_label.setObjectName("faint")
        self.lut_button = QPushButton("选择 .cube")
        self.lut_button.clicked.connect(self._choose_lut)
        self.lut_clear = QPushButton("清除")
        self.lut_clear.clicked.connect(self._clear_lut)
        self.lut_row.addWidget(self.lut_label, 1)
        self.lut_row.addWidget(self.lut_button)
        self.lut_row.addWidget(self.lut_clear)
        self.grade_form.addRow(self.lut_row)
        self.lut_strength = SliderRow("LUT 强度", 0, 1, 0.05, 2)
        self.lut_strength.valueChanged.connect(self._apply_grade)
        self.grade_form.addRow(self.lut_strength)
        reset_grade = QPushButton("重置调色")
        reset_grade.clicked.connect(self._reset_grade)
        self.grade_form.addRow(reset_grade)
        # Grade sits at the top of the inspector, as it does on the Mac.
        self.layout.removeWidget(self.grade_group)
        self.layout.insertWidget(2, self.grade_group)

        self.effects_group, self.effects_form = self._section("画面效果")
        self._build_effects()

        self.audio_group, self.audio_form = self._section("音频")
        self.gain_spin = SliderRow("增益", -40, 24, 0.5, 1, " dB")
        self.gain_spin.valueChanged.connect(self._apply_audio)
        self.clip_mute_box = QCheckBox("静音此片段")
        self.clip_mute_box.toggled.connect(self._apply_audio)
        self.bass_spin = SliderRow("低频", -12, 12, 0.5, 1, " dB")
        self.mid_spin = SliderRow("中频", -12, 12, 0.5, 1, " dB")
        self.treble_spin = SliderRow("高频", -12, 12, 0.5, 1, " dB")
        self.highpass_spin = _spin(0, 400, 5, 0, " Hz")
        for box in (self.bass_spin, self.mid_spin, self.treble_spin, self.highpass_spin):
            box.valueChanged.connect(self._apply_audio)
        self.audio_form.addRow(self.gain_spin)
        self.audio_form.addRow(self.clip_mute_box)
        self.enhance_combo = QComboBox()
        for label, value in ENHANCE_LABELS:
            self.enhance_combo.addItem(label, value)
        self.enhance_combo.currentIndexChanged.connect(self._apply_audio)
        self.audio_form.addRow("语音净化", self.enhance_combo)
        self.audio_form.addRow(self.bass_spin)
        self.audio_form.addRow(self.mid_spin)
        self.audio_form.addRow(self.treble_spin)
        self.audio_form.addRow("低切", self.highpass_spin)

        self.text_group, self.text_form = self._section("文字 / 色块")
        self.text_edit = QLineEdit()
        self.text_edit.textChanged.connect(self._apply_text)
        self.text_size = _spin(0.01, 0.6, 0.005, 3)
        self.text_size.valueChanged.connect(self._apply_text)
        self.text_x = _spin(0, 1, 0.01, 2)
        self.text_y = _spin(0, 1, 0.01, 2)
        self.text_x.valueChanged.connect(self._apply_text)
        self.text_y.valueChanged.connect(self._apply_text)
        self.text_box = QCheckBox("背景框")
        self.text_box.toggled.connect(self._apply_text)
        self.text_color_button = QPushButton("文字颜色")
        self.text_color_button.clicked.connect(self._choose_text_color)
        self.text_form.addRow("内容", self.text_edit)
        self.text_form.addRow("字号(比例)", self.text_size)
        self.text_form.addRow("水平", self.text_x)
        self.text_form.addRow("垂直", self.text_y)
        self.text_form.addRow(self.text_box)
        self.text_form.addRow(self.text_color_button)

        self.transition_group, self.transition_form = self._section("转场（片头）")
        self.transition_kind = QComboBox()
        self.transition_kind.addItem("无", "none")
        for kind in TRANSITION_KINDS:
            self.transition_kind.addItem(TRANSITION_LABELS[kind], kind)
        self.transition_kind.currentIndexChanged.connect(self._apply_transition)
        self.transition_duration = _spin(0, 10, 0.1, 2, " s")
        self.transition_duration.valueChanged.connect(self._apply_transition)
        self.transition_form.addRow("类型", self.transition_kind)
        self.transition_form.addRow("时长", self.transition_duration)

        self.hint = QLabel(
            "提示：转场只在前一片段与本片段相邻时生效；修改会立即写入时间线。",
            objectName="faint",
        )
        self.hint.setWordWrap(True)
        self.layout.addWidget(self.hint)
        self.layout.addStretch(1)
        self._set_enabled(False)

    # -- effects -----------------------------------------------------------
    @staticmethod
    def _enable_form(form: QFormLayout, enabled: bool) -> None:
        for row in range(form.rowCount()):
            for role in (QFormLayout.ItemRole.LabelRole, QFormLayout.ItemRole.FieldRole):
                item = form.itemAt(row, role)
                if item is None:
                    continue
                widget = item.widget()
                if widget is not None:
                    widget.setEnabled(enabled)
                layout = item.layout()
                if layout is not None:
                    for index in range(layout.count()):
                        child = layout.itemAt(index).widget()
                        if child is not None:
                            child.setEnabled(enabled)

    def _load_effects(self, clip: Clip) -> None:
        mask = clip.mask
        self.mask_box.setVisible(mask is not None)
        if mask is not None:
            self.mask_on.setChecked(mask.on)
            self.mask_width.setValue(mask.width)
            self.mask_height.setValue(mask.height)
            self.mask_x.setValue(mask.x)
            self.mask_y.setValue(mask.y)
            self.mask_corners.setValue(mask.corners)
            self.mask_feather.setValue(mask.feather)
            self.mask_rotation.setValue(
                ((mask.rotation + 180.0) % 360.0) - 180.0
            )
            self.mask_outside.setChecked(mask.keep_outside)
            self.mask_shadow.setValue(mask.shadow or 0.0)

        key = clip.green_screen
        self.key_box.setVisible(key is not None)
        if key is not None:
            self.key_on.setChecked(key.on)
            self.key_blue.setChecked(key.blue)
            self.key_threshold.setValue(key.threshold)
            self.key_feather.setValue(key.feather)

        shadow = clip.drop_shadow
        self.shadow_box.setVisible(shadow is not None)
        if shadow is not None:
            self.shadow_on.setChecked(shadow.on)
            self._shadow_colour = shadow.color
            self.shadow_color.setText(shadow.color)
            self.shadow_opacity.setValue(shadow.opacity * 100.0)
            self.shadow_blur.setValue(shadow.blur)
            self.shadow_distance.setValue(shadow.distance)
            self.shadow_angle.setValue(180.0 if shadow.angle is None else shadow.angle)

        grain = clip.grain
        self.grain_box.setVisible(grain is not None)
        if grain is not None:
            self.grain_on.setChecked(grain.on)
            self.grain_amount.setValue(grain.amount)
            self.grain_size.setValue(grain.size)
            self.grain_roughness.setValue(grain.roughness)
            self.grain_chroma.setValue(grain.colour)

        hue = clip.hue_saturation
        self.hue_box.setVisible(hue is not None)
        if hue is not None:
            self.hue_on.setChecked(hue.on)
            self._load_hue_values(hue.shift(self.hue_range.currentData()))

        levels = clip.levels
        self.levels_box.setVisible(levels is not None)
        if levels is not None:
            self.levels_on.setChecked(levels.on)
            self.levels_black.setValue(levels.black)
            self.levels_gamma.setValue(levels.gamma)
            self.levels_white.setValue(levels.white)

        blend = clip.blend
        self.blend_box.setVisible(blend is not None)
        if blend is not None:
            self.blend_on.setChecked(blend.on)
            self.blend_mode.setCurrentIndex(max(0, self.blend_mode.findData(blend.mode)))
            self.blend_opacity.setValue(blend.opacity)

        self._sync_effect_enabled(clip)

    def _sync_effect_enabled(self, clip: Clip) -> None:
        self._enable_form(self.mask_form, bool(clip.mask and clip.mask.on))
        self._enable_form(self.key_form, bool(clip.green_screen and clip.green_screen.on))
        self._enable_form(self.shadow_form, bool(clip.drop_shadow and clip.drop_shadow.on))
        self._enable_form(self.grain_form, bool(clip.grain and clip.grain.on))
        self._enable_form(self.hue_form, bool(clip.hue_saturation and clip.hue_saturation.on))
        self._enable_form(self.levels_form, bool(clip.levels and clip.levels.on))
        self._enable_form(self.blend_form, bool(clip.blend and clip.blend.on))

    def _add_effect(self) -> None:
        clip = self._clip()
        if clip is None:
            return
        key = self.effect_choice.currentData()
        factories = {
            "mask": ClipMask,
            "green_screen": ChromaKey,
            "drop_shadow": Shadow,
            "grain": FilmGrain,
            "hue_saturation": HueSaturation,
            "levels": Levels,
            "blend": ClipBlend,
        }
        factory = factories.get(key)
        if factory is None:
            return

        def apply() -> None:
            setattr(clip, key, factory())

        self._edit(apply)
        self.refresh(self.project, self.clip_id)

    def _remove_effect(self, key: str) -> None:
        clip = self._clip()
        if clip is None:
            return

        def apply() -> None:
            setattr(clip, key, None)

        self._edit(apply)
        self.refresh(self.project, self.clip_id)

    def _apply_effects(self) -> None:
        if self._loading:
            return
        clip = self._clip()
        if clip is None:
            return

        def apply() -> None:
            if clip.mask is not None:
                clip.mask.on = self.mask_on.isChecked()
                clip.mask.width = self.mask_width.value()
                clip.mask.height = self.mask_height.value()
                clip.mask.x = self.mask_x.value()
                clip.mask.y = self.mask_y.value()
                clip.mask.corners = self.mask_corners.value()
                clip.mask.feather = self.mask_feather.value()
                clip.mask.rotation = self.mask_rotation.value() % 360.0
                clip.mask.keep_outside = self.mask_outside.isChecked()
                clip.mask.shadow = self.mask_shadow.value()
            if clip.green_screen is not None:
                clip.green_screen.on = self.key_on.isChecked()
                clip.green_screen.blue = self.key_blue.isChecked()
                clip.green_screen.threshold = self.key_threshold.value()
                clip.green_screen.feather = self.key_feather.value()
            if clip.drop_shadow is not None:
                clip.drop_shadow.on = self.shadow_on.isChecked()
                clip.drop_shadow.color = getattr(self, "_shadow_colour", "#000000")
                clip.drop_shadow.opacity = self.shadow_opacity.value() / 100.0
                clip.drop_shadow.blur = self.shadow_blur.value()
                clip.drop_shadow.distance = self.shadow_distance.value()
                angle = self.shadow_angle.value()
                clip.drop_shadow.angle = None if abs(angle - 180.0) < 0.01 else angle
            if clip.grain is not None:
                clip.grain.on = self.grain_on.isChecked()
                clip.grain.amount = self.grain_amount.value()
                clip.grain.size = self.grain_size.value()
                clip.grain.roughness = self.grain_roughness.value()
                clip.grain.chroma = self.grain_chroma.value()
            if clip.hue_saturation is not None:
                clip.hue_saturation.on = self.hue_on.isChecked()
            if clip.levels is not None:
                clip.levels.on = self.levels_on.isChecked()
                clip.levels.black = self.levels_black.value()
                gamma = self.levels_gamma.value()
                clip.levels.midtones = None if abs(gamma - 1.0) < 0.005 else gamma
                clip.levels.white = self.levels_white.value()
            if clip.blend is not None:
                clip.blend.on = self.blend_on.isChecked()
                clip.blend.mode = self.blend_mode.currentData() or "normal"
                clip.blend.opacity = self.blend_opacity.value()

        self._edit(apply)
        self._sync_effect_enabled(clip)

    def _load_hue_values(self, shift: HueShift) -> None:
        was_loading = self._loading
        self._loading = True
        try:
            self.hue_shift.setValue(shift.hue)
            self.hue_saturation.setValue(shift.saturation)
            self.hue_lightness.setValue(shift.lightness)
        finally:
            self._loading = was_loading

    def _load_hue_range(self) -> None:
        if self._loading:
            return
        clip = self._clip()
        if clip is None or clip.hue_saturation is None:
            return
        self._load_hue_values(clip.hue_saturation.shift(self.hue_range.currentData()))

    def _apply_hue_shift(self) -> None:
        if self._loading:
            return
        clip = self._clip()
        if clip is None or clip.hue_saturation is None:
            return
        name = self.hue_range.currentData()
        shift = HueShift(
            hue=self.hue_shift.value(),
            saturation=self.hue_saturation.value(),
            lightness=self.hue_lightness.value(),
        )

        def apply() -> None:
            clip.hue_saturation.set_shift(name, shift)

        self._edit(apply)

    def _choose_shadow_color(self) -> None:
        clip = self._clip()
        if clip is None:
            return
        current = getattr(self, "_shadow_colour", "#000000")
        colour = QColorDialog.getColor(QColor(current), self, "投影颜色")
        if not colour.isValid():
            return
        self._shadow_colour = colour.name()
        self.shadow_color.setText(self._shadow_colour)

        def apply() -> None:
            if clip.drop_shadow is not None:
                clip.drop_shadow.color = self._shadow_colour

        self._edit(apply)

    # -- construction helpers ---------------------------------------------
    def _effect_block(self, title: str):
        """One added effect's heading (an eye and a remove button) and its rows."""
        container = QWidget()
        layout = QVBoxLayout(container)
        layout.setContentsMargins(0, 6, 0, 0)
        layout.setSpacing(4)
        header = QHBoxLayout()
        label = QLabel(title)
        label.setStyleSheet("font-weight: 600;")
        on_box = QCheckBox("启用")
        on_box.toggled.connect(self._apply_effects)
        remove = QPushButton("移除")
        header.addWidget(label, 1)
        header.addWidget(on_box)
        header.addWidget(remove)
        layout.addLayout(header)
        form = QFormLayout()
        form.setContentsMargins(0, 0, 0, 0)
        form.setSpacing(4)
        layout.addLayout(form)
        self.effects_form.addRow(container)
        container.setVisible(False)
        return container, form, on_box, remove

    def _build_effects(self) -> None:
        add_row = QHBoxLayout()
        self.effect_choice = QComboBox()
        for label, key in EFFECT_LABELS:
            self.effect_choice.addItem(label, key)
        add_button = QPushButton("添加")
        add_button.clicked.connect(self._add_effect)
        add_row.addWidget(self.effect_choice, 1)
        add_row.addWidget(add_button)
        self.effects_form.addRow(add_row)

        self.mask_box, self.mask_form, self.mask_on, mask_remove = self._effect_block("蒙版")
        mask_remove.clicked.connect(lambda: self._remove_effect("mask"))
        self.mask_width = SliderRow("宽度", 0.01, 2, 0.02, 3)
        self.mask_height = SliderRow("高度", 0.01, 2, 0.02, 3)
        self.mask_x = SliderRow("中心 X", -1, 2, 0.01, 3)
        self.mask_y = SliderRow("中心 Y", -1, 2, 0.01, 3)
        self.mask_corners = SliderRow("圆角", 0, 100, 1, 0)
        self.mask_feather = SliderRow("羽化", 0, 200, 1, 0)
        self.mask_rotation = SliderRow("旋转", -180, 180, 1, 0, "°")
        self.mask_shadow = SliderRow("投影", 0, 100, 1, 0)
        self.mask_outside = QCheckBox("保留外部")
        for box in (
            self.mask_width,
            self.mask_height,
            self.mask_x,
            self.mask_y,
            self.mask_corners,
            self.mask_feather,
            self.mask_rotation,
            self.mask_shadow,
        ):
            box.valueChanged.connect(self._apply_effects)
        self.mask_outside.toggled.connect(self._apply_effects)
        self.mask_form.addRow(self.mask_width)
        self.mask_form.addRow(self.mask_height)
        self.mask_form.addRow(self.mask_x)
        self.mask_form.addRow(self.mask_y)
        self.mask_form.addRow(self.mask_corners)
        self.mask_form.addRow(self.mask_feather)
        self.mask_form.addRow(self.mask_rotation)
        self.mask_form.addRow(self.mask_outside)
        self.mask_form.addRow(self.mask_shadow)

        self.key_box, self.key_form, self.key_on, key_remove = self._effect_block("绿幕抠像")
        key_remove.clicked.connect(lambda: self._remove_effect("green_screen"))
        self.key_blue = QCheckBox("蓝色幕布")
        self.key_threshold = SliderRow("抠除量", 0, 100, 1, 0)
        self.key_feather = SliderRow("边缘羽化", 0, 100, 1, 0)
        self.key_blue.toggled.connect(self._apply_effects)
        self.key_threshold.valueChanged.connect(self._apply_effects)
        self.key_feather.valueChanged.connect(self._apply_effects)
        self.key_form.addRow(self.key_blue)
        self.key_form.addRow(self.key_threshold)
        self.key_form.addRow(self.key_feather)

        self.shadow_box, self.shadow_form, self.shadow_on, shadow_remove = self._effect_block("投影")
        shadow_remove.clicked.connect(lambda: self._remove_effect("drop_shadow"))
        self.shadow_color = QPushButton("颜色")
        self.shadow_color.clicked.connect(self._choose_shadow_color)
        self.shadow_opacity = SliderRow("不透明度", 0, 100, 1, 0, "%")
        self.shadow_blur = SliderRow("模糊", 0, 120, 1, 0)
        self.shadow_distance = SliderRow("距离", 0, 120, 1, 0)
        self.shadow_angle = SliderRow("角度", 0, 360, 1, 0, "°")
        for box in (self.shadow_opacity, self.shadow_blur, self.shadow_distance, self.shadow_angle):
            box.valueChanged.connect(self._apply_effects)
        self.shadow_form.addRow(self.shadow_color)
        self.shadow_form.addRow(self.shadow_opacity)
        self.shadow_form.addRow(self.shadow_blur)
        self.shadow_form.addRow(self.shadow_distance)
        self.shadow_form.addRow(self.shadow_angle)

        self.grain_box, self.grain_form, self.grain_on, grain_remove = self._effect_block("胶片颗粒")
        grain_remove.clicked.connect(lambda: self._remove_effect("grain"))
        self.grain_amount = SliderRow("强度", 0, 100, 1, 0)
        self.grain_size = SliderRow("颗粒大小", 0, 100, 1, 0)
        self.grain_roughness = SliderRow("粗糙度", 0, 100, 1, 0)
        self.grain_chroma = SliderRow("彩色", 0, 100, 1, 0)
        for box in (self.grain_amount, self.grain_size, self.grain_roughness, self.grain_chroma):
            box.valueChanged.connect(self._apply_effects)
            self.grain_form.addRow(box)

        self.hue_box, self.hue_form, self.hue_on, hue_remove = self._effect_block("色相/饱和度")
        hue_remove.clicked.connect(lambda: self._remove_effect("hue_saturation"))
        self.hue_range = QComboBox()
        for name in HUE_RANGES:
            self.hue_range.addItem(HUE_RANGE_LABELS[name], name)
        self.hue_range.currentIndexChanged.connect(self._load_hue_range)
        self.hue_shift = SliderRow("色相", -180, 180, 1, 0, "°")
        self.hue_saturation = SliderRow("饱和度", -100, 100, 1, 0)
        self.hue_lightness = SliderRow("明度", -100, 100, 1, 0)
        for box in (self.hue_shift, self.hue_saturation, self.hue_lightness):
            box.valueChanged.connect(self._apply_hue_shift)
        self.hue_form.addRow("颜色范围", self.hue_range)
        self.hue_form.addRow(self.hue_shift)
        self.hue_form.addRow(self.hue_saturation)
        self.hue_form.addRow(self.hue_lightness)

        self.levels_box, self.levels_form, self.levels_on, levels_remove = self._effect_block("色阶")
        levels_remove.clicked.connect(lambda: self._remove_effect("levels"))
        self.levels_black = SliderRow("黑场", 0, 254, 1, 0)
        self.levels_gamma = SliderRow("中间调", 0.01, 9.99, 0.01, 2)
        self.levels_white = SliderRow("白场", 1, 255, 1, 0)
        for box in (self.levels_black, self.levels_gamma, self.levels_white):
            box.valueChanged.connect(self._apply_effects)
            self.levels_form.addRow(box)

        self.blend_box, self.blend_form, self.blend_on, blend_remove = self._effect_block("混合模式")
        blend_remove.clicked.connect(lambda: self._remove_effect("blend"))
        self.blend_mode = QComboBox()
        for mode in BLEND_MODES:
            self.blend_mode.addItem(BLEND_LABELS[mode], mode)
        self.blend_mode.currentIndexChanged.connect(self._apply_effects)
        self.blend_opacity = SliderRow("不透明度", 0, 100, 1, 0, "%")
        self.blend_opacity.valueChanged.connect(self._apply_effects)
        self.blend_form.addRow("模式", self.blend_mode)
        self.blend_form.addRow(self.blend_opacity)

    def _section(self, title: str):
        group = QWidget()
        layout = QVBoxLayout(group)
        layout.setContentsMargins(0, 2, 0, 0)
        layout.setSpacing(4)
        heading = QPushButton(f"▾  {title.upper()}")
        heading.setObjectName("section")
        heading.setCheckable(True)
        heading.setChecked(True)
        heading.setProperty("title", title.upper())
        heading.setCursor(Qt.CursorShape.PointingHandCursor)
        layout.addWidget(heading)
        body = QWidget()
        form = QFormLayout(body)
        form.setContentsMargins(2, 0, 0, 0)
        form.setSpacing(5)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        heading.toggled.connect(
            lambda open_, button=heading, panel=body: self._collapse(button, panel, open_)
        )
        layout.addWidget(body)
        self.layout.addWidget(group)
        return group, form

    def _collapse(self, button: QPushButton, panel: QWidget, open_: bool) -> None:
        """A section's heading folds its rows away, as the Mac's inspector does."""
        panel.setVisible(open_)
        button.setText(f"{'▾' if open_ else '▸'}  {button.property('title')}")

    def _fade_rows(self, form: QFormLayout):
        """Two rows of slider, how many seconds and the fade's shape, as the Mac's fade sections have."""
        sliders: list[QSlider] = []
        pills: list[QLabel] = []
        curves: list[CurveButton] = []
        for label, spin, rising in (("淡入", self.fade_in_spin, True), ("淡出", self.fade_out_spin, False)):
            slider = QSlider(Qt.Orientation.Horizontal)
            slider.setRange(0, 1000)
            slider.setFixedHeight(18)
            slider.setMinimumWidth(36)
            slider.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            pill = QLabel("0.00s", objectName="faint")
            pill.setFixedWidth(40)
            pill.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            slider.valueChanged.connect(
                lambda value, target=spin, text=pill: self._fade_slider_moved(target, text, value)
            )
            curve = CurveButton(rising)
            curve.picked.connect(lambda picked, up=rising: self._pick_fade_curve(up, picked))
            row = QHBoxLayout()
            row.setSpacing(6)
            row.addWidget(slider, 1)
            row.addWidget(pill)
            row.addWidget(curve)
            form.addRow(label, row)
            sliders.append(slider)
            pills.append(pill)
            curves.append(curve)
        return sliders[0], pills[0], curves[0], sliders[1], pills[1], curves[1]

    def _pick_fade_curve(self, rising: bool, curve: str) -> None:
        """A fade's shape picked from its menu, an undoable edit like any other."""
        clip = self._clip()
        if clip is None:
            return

        def apply() -> None:
            if rising:
                clip.fade_in_curve = curve
            else:
                clip.fade_out_curve = curve

        self._edit(apply)

    def _fade_slider_moved(self, spin: QDoubleSpinBox, pill: QLabel, value: int) -> None:
        seconds = value / 100
        pill.setText(f"{seconds:.2f}s")
        if abs(spin.value() - seconds) > 1e-6:
            spin.setValue(seconds)

    def _sync_fade_sliders(self, clip: Clip) -> None:
        pairs = (
            (self.video_fade_in_slider, self.video_fade_in_pill, clip.fade_in),
            (self.video_fade_out_slider, self.video_fade_out_pill, clip.fade_out),
            (self.audio_fade_in_slider, self.audio_fade_in_pill, clip.fade_in),
            (self.audio_fade_out_slider, self.audio_fade_out_pill, clip.fade_out),
        )
        for slider, pill, value in pairs:
            slider.blockSignals(True)
            slider.setValue(int(round(value * 100)))
            slider.blockSignals(False)
            pill.setText(f"{value:.2f}s")
        for button, curve, value in (
            (self.video_fade_in_curve, clip.fade_in_curve, clip.fade_in),
            (self.video_fade_out_curve, clip.fade_out_curve, clip.fade_out),
            (self.audio_fade_in_curve, clip.fade_in_curve, clip.fade_in),
            (self.audio_fade_out_curve, clip.fade_out_curve, clip.fade_out),
        ):
            button.set_curve(curve, value > 1e-6)

    def _wheels(self) -> tuple[ColourWheel, ColourWheel, ColourWheel]:
        """The three grade wheels, their names underneath, as the Mac's GRADE section has."""
        wheels: list[ColourWheel] = []
        row = QHBoxLayout()
        row.setSpacing(6)
        for label in ("阴影", "中间调", "高光"):
            column = QVBoxLayout()
            column.setSpacing(2)
            wheel = ColourWheel(label)
            wheel.changed.connect(self._apply_grade)
            caption = QLabel(label, objectName="faint")
            caption.setAlignment(Qt.AlignmentFlag.AlignHCenter)
            column.addWidget(wheel, 0, Qt.AlignmentFlag.AlignHCenter)
            column.addWidget(caption)
            row.addLayout(column)
            wheels.append(wheel)
        row.addStretch(1)
        self.grade_form.addRow(row)
        return wheels[0], wheels[1], wheels[2]

    def _set_enabled(self, enabled: bool) -> None:
        for group in (
            self.timing_group,
            self.transform_group,
            self.grade_group,
            self.effects_group,
            self.audio_group,
            self.transition_group,
            self.video_fade_group,
            self.audio_fade_group,
        ):
            group.setVisible(enabled)
        self.text_group.setVisible(False)
        self.track_group.setVisible(True)

    # -- binding -----------------------------------------------------------
    def refresh(self, project: Project | None, clip_id: str | None) -> None:
        self.project = project
        self.clip_id = clip_id
        self._loading = True
        try:
            if project is None:
                self.title.setText("未选择片段")
                self.subtitle.setText("导入素材后开始编辑")
                self._set_enabled(False)
                return
            clip = project.clip(clip_id) if clip_id else None
            self._load_track_defaults(clip)
            if clip is None:
                self.title.setText("未选择片段")
                self.subtitle.setText("在时间线或素材库中选择片段")
                self._set_enabled(False)
                return
            asset = project.asset(clip.asset_id)
            self.title.setText(asset.name if asset else ("文字" if clip.kind == CLIP_TEXT else "色块"))
            self.subtitle.setText(
                f"轨道 {project.track(clip.track_id).name if project.track(clip.track_id) else '-'}"
                f" · {clip.kind}"
            )
            self._set_enabled(True)
            self.timing_group.setVisible(True)
            self.transform_group.setVisible(clip.kind != CLIP_AUDIO)
            self.grade_group.setVisible(clip.kind != CLIP_AUDIO)
            self.video_fade_group.setVisible(clip.kind != CLIP_AUDIO)
            self.audio_fade_group.setVisible(clip.kind == CLIP_AUDIO)
            self.effects_group.setVisible(clip.kind in (CLIP_VIDEO, CLIP_IMAGE, CLIP_SOLID))
            self.audio_group.setVisible(clip.kind != CLIP_TEXT)
            self.text_group.setVisible(clip.kind in (CLIP_TEXT, CLIP_SOLID))
            self._load_effects(clip)
            self.start_spin.setValue(clip.start)
            self.duration_spin.setValue(clip.duration)
            self.speed_spin.setValue(clip.speed if not clip.freeze else 1.0)
            self.speed_spin.setEnabled(not clip.freeze and clip.kind != CLIP_TEXT)
            self.fade_in_spin.setValue(clip.fade_in)
            self.fade_out_spin.setValue(clip.fade_out)
            self._sync_fade_sliders(clip)
            self.reverse_box.setChecked(clip.reversed)
            self.freeze_box.setChecked(clip.freeze)
            self.ramp_start.setValue(clip.ramp.start_speed if clip.ramp else 0.5)
            self.ramp_end.setValue(clip.ramp.end_speed if clip.ramp else 2.0)
            self.zoom_move_combo.setCurrentIndex(
                max(
                    0,
                    self.zoom_move_combo.findData(
                        clip.transform.zoom_move.mode if clip.transform.zoom_move else ""
                    ),
                )
            )
            self.pan_move_combo.setCurrentIndex(
                max(
                    0,
                    self.pan_move_combo.findData(
                        clip.transform.x_move.mode if clip.transform.x_move else ""
                    ),
                )
            )
            self.enhance_combo.setCurrentIndex(max(0, self.enhance_combo.findData(clip.enhance)))
            self.scale_spin.setValue(clip.transform.scale)
            self.zoom_spin.setValue(clip.transform.zoom)
            self.x_spin.setValue(clip.transform.x)
            self.y_spin.setValue(clip.transform.y)
            self.exposure_spin.setValue(clip.grade.exposure)
            self.contrast_spin.setValue(clip.grade.contrast)
            self.saturation_spin.setValue(clip.grade.saturation)
            self.temperature_spin.setValue(clip.grade.temperature)
            self.tint_spin.setValue(clip.grade.tint)
            self.shadows_spin.setValue(clip.grade.shadows)
            self.highlights_spin.setValue(clip.grade.highlights)
            self.shadow_wheel.setOffset(clip.grade.shadows_x, clip.grade.shadows_y)
            self.midtone_wheel.setOffset(clip.grade.midtones_x, clip.grade.midtones_y)
            self.highlight_wheel.setOffset(clip.grade.highlights_x, clip.grade.highlights_y)
            self.lut_strength.setValue(clip.grade.lut_intensity)
            self.lut_label.setText(Path(clip.grade.lut_path).name if clip.grade.lut_path else "未加载")
            self.gain_spin.setValue(clip.gain_db)
            self.clip_mute_box.setChecked(clip.muted)
            self.bass_spin.setValue(clip.eq.bass)
            self.mid_spin.setValue(clip.eq.mid)
            self.treble_spin.setValue(clip.eq.treble)
            self.highpass_spin.setValue(clip.eq.highpass)
            self.text_edit.setText(clip.text.text)
            self.text_size.setValue(clip.text.size)
            self.text_x.setValue(clip.text.x)
            self.text_y.setValue(clip.text.y)
            self.text_box.setChecked(clip.text.box)
            self.text_color_button.setText("色块颜色" if clip.kind == CLIP_SOLID else "文字颜色")
            self.transition_kind.setCurrentIndex(
                max(0, self.transition_kind.findData(clip.transition_in.kind if clip.transition_in else "none"))
            )
            self.transition_duration.setValue(clip.transition_in.duration if clip.transition_in else 0.5)
            self.transition_duration.setEnabled(clip.transition_in is not None)
        finally:
            self._loading = False

    def _load_track_defaults(self, clip: Clip | None) -> None:
        if self.project is None:
            return
        track = self.project.track(clip.track_id) if clip else None
        if track is None and self.project.tracks:
            track = self.project.tracks[0]
        if track is None:
            return
        self.hidden_box.setChecked(track.hidden)
        self.muted_box.setChecked(track.muted)
        self.solo_box.setChecked(track.solo)
        self.locked_box.setChecked(track.locked)
        self.track_gain.setValue(track.gain_db)

    # -- edits -------------------------------------------------------------
    def _clip(self) -> Clip | None:
        if self.project is None or not self.clip_id:
            return None
        return self.project.clip(self.clip_id)

    def _edit(self, apply) -> None:
        if self._loading:
            return
        self.beginEdit.emit()
        apply()
        self.changed.emit()

    def _apply_track(self) -> None:
        if self._loading or self.project is None:
            return
        clip = self._clip()
        track = self.project.track(clip.track_id) if clip else (
            self.project.tracks[0] if self.project.tracks else None
        )
        if track is None:
            return

        def apply() -> None:
            track.hidden = self.hidden_box.isChecked()
            track.muted = self.muted_box.isChecked()
            track.solo = self.solo_box.isChecked()
            track.locked = self.locked_box.isChecked()
            track.gain_db = self.track_gain.value()

        self._edit(apply)

    def _apply_timing(self) -> None:
        clip = self._clip()
        if clip is None:
            return

        def apply() -> None:
            frozen = self.freeze_box.isChecked()
            clip.freeze = frozen
            clip.reversed = self.reverse_box.isChecked()
            if not frozen:
                source_length = clip.source_length
                clip.start = max(0.0, self.start_spin.value())
                if abs(self.speed_spin.value() - clip.speed) > 1e-6:
                    clip.speed = self.speed_spin.value()
                    clip.duration = max(0.02, source_length / clip.speed)
                else:
                    clip.duration = max(0.02, self.duration_spin.value())
            else:
                clip.start = max(0.0, self.start_spin.value())
                clip.duration = max(0.04, self.duration_spin.value())
            clip.fade_in = self.fade_in_spin.value()
            clip.fade_out = self.fade_out_spin.value()
            clip.clamp_fades()

        self._edit(apply)
        self.refresh(self.project, self.clip_id)

    def _apply_transform(self) -> None:
        clip = self._clip()
        if clip is None:
            return

        def apply() -> None:
            clip.transform.scale = self.scale_spin.value()
            clip.transform.zoom = self.zoom_spin.value()
            clip.transform.x = self.x_spin.value()
            clip.transform.y = self.y_spin.value()

        self._edit(apply)

    def _reset_transform(self) -> None:
        clip = self._clip()
        if clip is None:
            return

        def apply() -> None:
            clip.transform.scale = 1.0
            clip.transform.zoom = 1.0
            clip.transform.x = 0.0
            clip.transform.y = 0.0
            clip.transform.zoom_move = None
            clip.transform.x_move = None
            clip.transform.y_move = None

        self._edit(apply)
        self.refresh(self.project, self.clip_id)

    def _apply_ramp(self) -> None:
        clip = self._clip()
        if clip is None or self.project is None:
            return
        start = self.ramp_start.value()
        end = self.ramp_end.value()
        project = self.project

        def apply() -> None:
            project.set_ramp(clip.id, start, end)

        self._edit(apply)
        self.refresh(self.project, self.clip_id)

    def _clear_ramp(self) -> None:
        clip = self._clip()
        if clip is None or self.project is None:
            return
        project = self.project

        def apply() -> None:
            project.clear_ramp(clip.id)

        self._edit(apply)
        self.refresh(self.project, self.clip_id)

    def _apply_zoom_move(self) -> None:
        if self._loading:
            return
        clip = self._clip()
        if clip is None:
            return
        mode = self.zoom_move_combo.currentData()

        def apply() -> None:
            clip.transform.zoom_move = starter_zoom(mode, clip.duration) if mode else None

        self._edit(apply)

    def _apply_pan_move(self) -> None:
        if self._loading:
            return
        clip = self._clip()
        if clip is None:
            return
        mode = self.pan_move_combo.currentData()

        def apply() -> None:
            clip.transform.x_move = starter_axis(mode, 0.0, clip.duration) if mode else None

        self._edit(apply)

    def _apply_grade(self) -> None:
        clip = self._clip()
        if clip is None:
            return

        def apply() -> None:
            grade = clip.grade
            grade.exposure = self.exposure_spin.value()
            grade.contrast = self.contrast_spin.value()
            grade.saturation = self.saturation_spin.value()
            grade.temperature = self.temperature_spin.value()
            grade.tint = self.tint_spin.value()
            grade.shadows = self.shadows_spin.value()
            grade.highlights = self.highlights_spin.value()
            grade.shadows_x, grade.shadows_y = self.shadow_wheel.offset()
            grade.midtones_x, grade.midtones_y = self.midtone_wheel.offset()
            grade.highlights_x, grade.highlights_y = self.highlight_wheel.offset()
            grade.lut_intensity = self.lut_strength.value()

        self._edit(apply)

    def _reset_grade(self) -> None:
        clip = self._clip()
        if clip is None:
            return

        def apply() -> None:
            clip.grade.exposure = 0.0
            clip.grade.contrast = 1.0
            clip.grade.saturation = 1.0
            clip.grade.temperature = 0.0
            clip.grade.tint = 0.0
            clip.grade.shadows = 0.0
            clip.grade.highlights = 0.0
            clip.grade.shadows_x = clip.grade.shadows_y = 0.0
            clip.grade.midtones_x = clip.grade.midtones_y = 0.0
            clip.grade.highlights_x = clip.grade.highlights_y = 0.0
            clip.grade.lut_path = None

        self._edit(apply)
        self.refresh(self.project, self.clip_id)

    def _choose_lut(self) -> None:
        clip = self._clip()
        if clip is None:
            return
        path, _ = QFileDialog.getOpenFileName(self, "选择 3D LUT", "", "Cube LUT (*.cube)")
        if not path:
            return

        def apply() -> None:
            clip.grade.lut_path = path

        self._edit(apply)
        self.refresh(self.project, self.clip_id)

    def _clear_lut(self) -> None:
        clip = self._clip()
        if clip is None:
            return

        def apply() -> None:
            clip.grade.lut_path = None

        self._edit(apply)
        self.refresh(self.project, self.clip_id)

    def _apply_audio(self) -> None:
        clip = self._clip()
        if clip is None:
            return

        def apply() -> None:
            clip.gain_db = self.gain_spin.value()
            clip.muted = self.clip_mute_box.isChecked()
            clip.enhance = self.enhance_combo.currentData() or "off"
            clip.eq.bass = self.bass_spin.value()
            clip.eq.mid = self.mid_spin.value()
            clip.eq.treble = self.treble_spin.value()
            clip.eq.highpass = self.highpass_spin.value()

        self._edit(apply)

    def _apply_text(self) -> None:
        clip = self._clip()
        if clip is None:
            return

        def apply() -> None:
            clip.text.text = self.text_edit.text()
            clip.text.size = self.text_size.value()
            clip.text.x = self.text_x.value()
            clip.text.y = self.text_y.value()
            clip.text.box = self.text_box.isChecked()

        self._edit(apply)

    def _choose_text_color(self) -> None:
        clip = self._clip()
        if clip is None:
            return
        solid = clip.kind == CLIP_SOLID
        color = QColorDialog.getColor(
            QColor(clip.color if solid else clip.text.color), self, "色块颜色" if solid else "文字颜色"
        )
        if not color.isValid():
            return

        def apply() -> None:
            if solid:
                clip.color = color.name()
            else:
                clip.text.color = color.name()

        self._edit(apply)

    def _apply_transition(self) -> None:
        clip = self._clip()
        if clip is None:
            return
        kind = self.transition_kind.currentData()
        duration = self.transition_duration.value()
        self.transition_duration.setEnabled(kind != "none")

        def apply() -> None:
            if kind == "none" or duration <= 0:
                clip.transition_in = None
            else:
                from .model import Transition

                clip.transition_in = Transition(kind=kind, duration=duration)

        self._edit(apply)
