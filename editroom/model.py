"""Core editing model, ported from Editroom/Model/Project.swift.

Keeps the original concepts: Project > Track > Clip, timeline seconds,
source-relative trims, ripple edits, speed/retime, transitions, grading.
"""

from __future__ import annotations

import copy
import math
from dataclasses import dataclass, field, replace
from pathlib import Path
from uuid import uuid4

EPSILON = 1e-6
MIN_SPEED = 0.05
MAX_SPEED = 10.0
MIN_GRADE_CONTRAST = 0.0
MAX_GRADE_CONTRAST = 2.0

TRACK_VIDEO = "video"
TRACK_AUDIO = "audio"

CLIP_VIDEO = "video"
CLIP_AUDIO = "audio"
CLIP_IMAGE = "image"
CLIP_TEXT = "text"
CLIP_SOLID = "solid"

# Transfer functions that carry high dynamic range footage.
HDR_TRANSFERS = ("smpte2084", "arib-std-b67")

# The shapes a fade can take (port of the Mac's FadeCurve).
FADE_CURVES = ("linear", "ease_in", "ease_out", "smooth")
FADE_CURVE_LABELS = {
    "linear": "线性",
    "ease_in": "指数",
    "ease_out": "对数",
    "smooth": "S 曲线",
}


def fade_curve(curve: str, progress: float) -> float:
    """Maps fade progress (0 = silent/transparent, 1 = full) through the curve."""
    x = min(1.0, max(0.0, float(progress)))
    if curve == "ease_in":
        return x * x * x
    if curve == "ease_out":
        return 1 - (1 - x) ** 3
    if curve == "smooth":
        return x * x * (3 - 2 * x)
    return x

# Hue/Saturation's ranges, in the order Photoshop lists them (Master is every colour).
HUE_RANGES = ("master", "reds", "yellows", "greens", "cyans", "blues", "magentas")
HUE_RANGE_CENTRES = {
    "master": None,
    "reds": 0.0,
    "yellows": 60.0,
    "greens": 120.0,
    "cyans": 180.0,
    "blues": 240.0,
    "magentas": 300.0,
}

# Blend modes, as Photoshop and Premiere list them.
BLEND_MODES = (
    "normal",
    "darken",
    "multiply",
    "colorBurn",
    "linearBurn",
    "lighten",
    "screen",
    "colorDodge",
    "add",
    "overlay",
    "softLight",
    "hardLight",
    "difference",
    "exclusion",
    "hue",
    "saturation",
    "color",
    "luminosity",
)


def new_id() -> str:
    return str(uuid4())


def clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


@dataclass
class Track:
    """Port of the Swift Track model: kind, mute/solo/lock and track gain."""

    kind: str = TRACK_VIDEO
    name: str = ""
    hidden: bool = False
    muted: bool = False
    gain_db: float = 0.0
    solo: bool = False
    locked: bool = False
    id: str = field(default_factory=new_id)

    @property
    def is_video(self) -> bool:
        return self.kind == TRACK_VIDEO


@dataclass
class Transform:
    """ClipTransform: scale 1.0 fits the frame; x/y are canvas fractions."""

    scale: float = 1.0
    x: float = 0.0
    y: float = 0.0
    zoom: float = 1.0
    zoom_move: ZoomMove | None = None
    x_move: AxisMove | None = None
    y_move: AxisMove | None = None

    def clamped(self) -> Transform:
        clone = copy.deepcopy(self)
        clone.scale = clamp(clone.scale, 0.05, 10.0)
        clone.x = clamp(clone.x, -1.0, 1.0)
        clone.y = clamp(clone.y, -1.0, 1.0)
        clone.zoom = clamp(clone.zoom, 0.05, 10.0)
        return clone

    @property
    def is_identity(self) -> bool:
        return (
            abs(self.scale - 1.0) < EPSILON
            and abs(self.x) < EPSILON
            and abs(self.y) < EPSILON
            and abs(self.zoom - 1.0) < EPSILON
        )

    @property
    def animated(self) -> bool:
        return (
            self.zoom_move is not None
            or self.x_move is not None
            or self.y_move is not None
        )

    def at(self, u: float) -> Transform:
        """Framing `u` seconds into the clip, with zoom and pans applied (port of ClipTransform.at)."""
        if not self.animated:
            return self
        zoomed = self.scale * self.zoom
        move = self.zoom_move
        start = move.from_scale if move is not None else 1.0
        kz = move.amount(u) if move is not None else 1.0
        scale = start + (zoomed - start) * kz if move is not None else zoomed
        target_x, target_y = self.x, self.y
        if move is not None:
            if start > 1.001 and zoomed > 1.001:
                factor = (scale - 1.0) / (zoomed - 1.0)
            else:
                factor = kz
        else:
            factor = 1.0
        if self.x_move is not None:
            raw_x = self.x_move.from_value + (target_x - self.x_move.from_value) * self.x_move.amount(u)
        else:
            raw_x = target_x * factor
        if self.y_move is not None:
            raw_y = self.y_move.from_value + (target_y - self.y_move.from_value) * self.y_move.amount(u)
        else:
            raw_y = target_y * factor
        if scale > 1.001:
            limit = (scale - 1.0) / 2.0
            raw_x = clamp(raw_x, -limit, limit)
            raw_y = clamp(raw_y, -limit, limit)
        return Transform(scale=max(0.05, scale), x=raw_x, y=raw_y, zoom=1.0)


@dataclass
class Grade:
    """Port of ColorGrade: exposure/contrast/saturation/temperature/levels/LUT."""

    exposure: float = 0.0
    contrast: float = 1.0
    saturation: float = 1.0
    temperature: float = 0.0
    tint: float = 0.0
    shadows: float = 0.0
    midtones: float = 0.0
    highlights: float = 0.0
    # The three colour wheels: x is red/cyan, y is green/magenta, each -1…1.
    shadows_x: float = 0.0
    shadows_y: float = 0.0
    midtones_x: float = 0.0
    midtones_y: float = 0.0
    highlights_x: float = 0.0
    highlights_y: float = 0.0
    lut_path: str | None = None
    lut_intensity: float = 1.0

    def clamped(self) -> Grade:
        return Grade(
            exposure=clamp(self.exposure, -2.0, 2.0),
            contrast=clamp(self.contrast, MIN_GRADE_CONTRAST, MAX_GRADE_CONTRAST),
            saturation=clamp(self.saturation, 0.0, 3.0),
            temperature=clamp(self.temperature, -1.0, 1.0),
            tint=clamp(self.tint, -1.0, 1.0),
            shadows=clamp(self.shadows, -1.0, 1.0),
            midtones=clamp(self.midtones, -1.0, 1.0),
            highlights=clamp(self.highlights, -1.0, 1.0),
            shadows_x=clamp(self.shadows_x, -1.0, 1.0),
            shadows_y=clamp(self.shadows_y, -1.0, 1.0),
            midtones_x=clamp(self.midtones_x, -1.0, 1.0),
            midtones_y=clamp(self.midtones_y, -1.0, 1.0),
            highlights_x=clamp(self.highlights_x, -1.0, 1.0),
            highlights_y=clamp(self.highlights_y, -1.0, 1.0),
            lut_path=self.lut_path,
            lut_intensity=clamp(self.lut_intensity, 0.0, 1.0),
        )

    @property
    def is_neutral(self) -> bool:
        if self.lut_path:
            return False
        return (
            abs(self.exposure) < EPSILON
            and abs(self.contrast - 1.0) < EPSILON
            and abs(self.saturation - 1.0) < EPSILON
            and abs(self.temperature) < EPSILON
            and abs(self.tint) < EPSILON
            and abs(self.shadows) < EPSILON
            and abs(self.midtones) < EPSILON
            and abs(self.highlights) < EPSILON
            and abs(self.shadows_x) < EPSILON
            and abs(self.shadows_y) < EPSILON
            and abs(self.midtones_x) < EPSILON
            and abs(self.midtones_y) < EPSILON
            and abs(self.highlights_x) < EPSILON
            and abs(self.highlights_y) < EPSILON
        )


@dataclass
class Equalizer:
    """Port of the clip equalizer: bass/mid/treble plus rumble high-pass."""

    bass: float = 0.0
    mid: float = 0.0
    treble: float = 0.0
    highpass: float = 0.0

    def clamped(self) -> Equalizer:
        return Equalizer(
            bass=clamp(self.bass, -12.0, 12.0),
            mid=clamp(self.mid, -12.0, 12.0),
            treble=clamp(self.treble, -12.0, 12.0),
            highpass=clamp(self.highpass, 0.0, 400.0),
        )

    @property
    def is_active(self) -> bool:
        return any(
            abs(value) > EPSILON for value in (self.bass, self.mid, self.treble, self.highpass)
        )


@dataclass
class Shadow:
    """Port of TextShadow: a soft shadow under what's showing of a clip.

    `distance` and `blur` are in points of a 1080-pixel-tall frame; `angle` is degrees
    clockwise from straight up (90 is right), None meaning straight down.
    """

    on: bool = True
    color: str = "#000000"
    opacity: float = 0.6
    blur: float = 14.0
    distance: float = 5.0
    angle: float | None = None

    def clamped(self) -> Shadow:
        return Shadow(
            on=self.on,
            color=self.color,
            opacity=clamp(self.opacity, 0.0, 1.0),
            blur=clamp(self.blur, 0.0, 120.0),
            distance=clamp(self.distance, 0.0, 120.0),
            angle=None if self.angle is None else self.angle % 360,
        )

    def offset(self, scale: float) -> tuple[float, float]:
        """The shadow's offset in pixels (x right, y down) at `scale` pixels per point."""
        if self.angle is None:
            return 0.0, self.distance * scale
        radians = math.radians(self.angle)
        return math.sin(radians) * self.distance * scale, math.cos(radians) * self.distance * scale

    @property
    def is_neutral(self) -> bool:
        return not self.on or self.opacity <= EPSILON or self.blur + self.distance <= EPSILON


@dataclass
class ClipMask:
    """Port of ClipMask: a rounded rectangle on the clip's picture, keeping inside or outside.

    Position and size are fractions of the frame (centre x, y from the top left);
    `feather` is in points of a 1080-pixel-tall frame; `corners` is 0-100 (a circle
    when square and 100); `shadow` is the soft shadow it casts, 0-100.
    """

    on: bool = True
    x: float = 0.5
    y: float = 0.5
    width: float = 0.6
    height: float = 0.6
    rotation: float = 0.0
    feather: float = 0.0
    corners: float = 0.0
    keep_outside: bool = False
    shadow: float | None = None

    def clamped(self) -> ClipMask:
        return ClipMask(
            on=self.on,
            x=clamp(self.x, -1.0, 2.0),
            y=clamp(self.y, -1.0, 2.0),
            width=clamp(self.width, 0.01, 2.0),
            height=clamp(self.height, 0.01, 2.0),
            rotation=self.rotation % 360,
            feather=clamp(self.feather, 0.0, 200.0),
            corners=clamp(self.corners, 0.0, 100.0),
            keep_outside=self.keep_outside,
            shadow=None if self.shadow is None else clamp(self.shadow, 0.0, 100.0),
        )

    def shadow_spec(self) -> Shadow | None:
        """The shadow it casts, if any, in the drop shadow's own terms (port of dropShadow)."""
        if self.shadow is None or self.shadow <= 0:
            return None
        k = min(100.0, self.shadow) / 100.0
        return Shadow(
            opacity=0.8 * k,
            blur=12.0 + 48.0 * k,
            distance=4.0 + 14.0 * k,
            angle=None,
        )


@dataclass
class ChromaKey:
    """Port of ChromaKey: the screen's colour (green or blue) taken out of the picture."""

    on: bool = True
    blue: bool = False
    threshold: float = 40.0
    feather: float = 10.0

    def clamped(self) -> ChromaKey:
        return ChromaKey(
            on=self.on,
            blue=self.blue,
            threshold=clamp(self.threshold, 0.0, 100.0),
            feather=clamp(self.feather, 0.0, 100.0),
        )


@dataclass
class FilmGrain:
    """Port of FilmGrain: how strong, how big, how uneven, and how much colour."""

    on: bool = True
    amount: float = 45.0
    size: float = 30.0
    roughness: float = 10.0
    chroma: float | None = 10.0

    @property
    def colour(self) -> float:
        return 10.0 if self.chroma is None else self.chroma

    def clamped(self) -> FilmGrain:
        return FilmGrain(
            on=self.on,
            amount=clamp(self.amount, 0.0, 100.0),
            size=clamp(self.size, 0.0, 100.0),
            roughness=clamp(self.roughness, 0.0, 100.0),
            chroma=clamp(self.colour, 0.0, 100.0),
        )


@dataclass
class HueShift:
    """One Hue/Saturation range's shift: hue in degrees, saturation and lightness 0-100."""

    hue: float = 0.0
    saturation: float = 0.0
    lightness: float = 0.0

    @property
    def is_zero(self) -> bool:
        return (
            abs(self.hue) < EPSILON
            and abs(self.saturation) < EPSILON
            and abs(self.lightness) < EPSILON
        )

    def clamped(self) -> HueShift:
        return HueShift(
            hue=clamp(self.hue, -180.0, 180.0),
            saturation=clamp(self.saturation, -100.0, 100.0),
            lightness=clamp(self.lightness, -100.0, 100.0),
        )


@dataclass
class HueSaturation:
    """Port of HueSaturation: a shift for every colour (master) and for each range of them."""

    on: bool = True
    shifts: dict[str, HueShift] = field(default_factory=dict)

    def shift(self, name: str) -> HueShift:
        return self.shifts.get(name) or HueShift()

    def set_shift(self, name: str, shift: HueShift) -> None:
        if shift.is_zero:
            self.shifts.pop(name, None)
        else:
            self.shifts[name] = shift

    @property
    def is_neutral(self) -> bool:
        return all(shift.is_zero for shift in self.shifts.values())

    def clamped(self) -> HueSaturation:
        return HueSaturation(
            on=self.on,
            shifts={
                name: value.clamped()
                for name, value in self.shifts.items()
                if name in HUE_RANGES and not value.is_zero
            },
        )


@dataclass
class Levels:
    """Port of LevelsAdjust: Photoshop's input sliders, black/white/midtones over 0-255."""

    on: bool = True
    black: float = 0.0
    white: float = 255.0
    midtones: float | None = None

    @property
    def gamma(self) -> float:
        return clamp(1.0 if self.midtones is None else self.midtones, 0.01, 9.99)

    @property
    def mid_point(self) -> float:
        span = self.white - self.black
        return self.black + span * (0.5 ** self.gamma)

    @property
    def is_neutral(self) -> bool:
        return (
            self.black <= 0.0 and self.white >= 255.0 and abs(self.gamma - 1.0) < 0.005
        )

    def midtones_at(self, x: float) -> float | None:
        """The gamma that puts the middle line at `x` (0-255), or None for the middle."""
        span = max(self.white - self.black, 1e-6)
        gap = min(2.0, span / 4.0)
        point = clamp(x, self.black + gap, max(self.black + gap, self.white - gap))
        if abs(point - (self.black + self.white) / 2.0) <= 0.5:
            return None
        share = (point - self.black) / span
        if share <= 0.0:
            return 0.01
        return clamp(math.log(share) / math.log(0.5), 0.01, 9.99)

    def clamped(self) -> Levels:
        black = clamp(self.black, 0.0, 254.0)
        white = clamp(self.white, 1.0, 255.0)
        if white <= black:
            white = min(255.0, black + 1.0)
        midtones = None if self.midtones is None else clamp(self.midtones, 0.01, 9.99)
        return Levels(on=self.on, black=black, white=white, midtones=midtones)


@dataclass
class ClipBlend:
    """Port of ClipBlend: how the picture combines with what's under it."""

    on: bool = True
    mode: str = "screen"
    opacity: float = 100.0

    @property
    def is_neutral(self) -> bool:
        return self.mode == "normal" and self.opacity >= 100.0

    def clamped(self) -> ClipBlend:
        return ClipBlend(
            on=self.on,
            mode=self.mode if self.mode in BLEND_MODES else "normal",
            opacity=clamp(self.opacity, 0.0, 100.0),
        )


@dataclass
class MoveCurve:
    """Port of ZoomMove/AxisMove: amount 0..1 at `u` seconds into a clip.

    `in` runs p1→p2, `out` runs p3→p4, `inOut` runs both.
    """

    mode: str = "in"  # in | out | inOut
    p1: float = 0.0
    p2: float = 0.0
    p3: float = 0.0
    p4: float = 0.0
    smooth: bool = True

    def _ramp(self, u: float, a: float, b: float) -> float:
        if b - a <= EPSILON:
            return 1.0 if u >= a else 0.0
        k = clamp((u - a) / (b - a), 0.0, 1.0)
        return k * k * (3.0 - 2.0 * k) if self.smooth else k

    def amount(self, u: float) -> float:
        if self.mode == "out":
            return 1.0 - self._ramp(u, self.p3, self.p4)
        if self.mode == "inOut":
            return (
                self._ramp(u, self.p1, self.p2)
                if u < self.p3
                else 1.0 - self._ramp(u, self.p3, self.p4)
            )
        return self._ramp(u, self.p1, self.p2)

    def fit(self, length: float) -> None:
        limit = max(0.0, length)
        self.p1 = clamp(self.p1, 0.0, limit)
        self.p2 = clamp(max(self.p1, self.p2), 0.0, limit)
        self.p3 = clamp(max(self.p2, self.p3), 0.0, limit)
        self.p4 = clamp(max(self.p3, self.p4), 0.0, limit)

    def shift(self, delta: float, length: float) -> None:
        self.p1 -= delta
        self.p2 -= delta
        self.p3 -= delta
        self.p4 -= delta
        self.fit(length)


@dataclass
class ZoomMove(MoveCurve):
    """A zoom from the full frame to the clip's Scale (and position)."""

    from_scale: float = 1.0


@dataclass
class AxisMove(MoveCurve):
    """A pan from `from_value` to the clip's x/y (normalised frame fractions)."""

    from_value: float = 0.0


def starter_curve(mode: str, length: float) -> MoveCurve:
    """Port of ZoomMove.starter: each move a quarter of the clip, 0.5–2 s."""
    span = min(max(length * 0.25, 0.5), 2.0, max(0.0, length / 2))
    if mode == "out":
        return MoveCurve(mode=mode, p1=0.0, p2=0.0, p3=length - span, p4=length)
    if mode == "inOut":
        return MoveCurve(mode=mode, p1=0.0, p2=span, p3=length - span, p4=length)
    return MoveCurve(mode=mode, p1=0.0, p2=span, p3=length, p4=length)


def starter_zoom(mode: str, length: float) -> ZoomMove:
    base = starter_curve(mode, length)
    return ZoomMove(
        mode=base.mode,
        p1=base.p1,
        p2=base.p2,
        p3=base.p3,
        p4=base.p4,
        smooth=base.smooth,
        from_scale=1.0,
    )


def starter_axis(mode: str, from_value: float, length: float) -> AxisMove:
    base = starter_curve(mode, length)
    return AxisMove(
        mode=base.mode,
        p1=base.p1,
        p2=base.p2,
        p3=base.p3,
        p4=base.p4,
        smooth=base.smooth,
        from_value=from_value,
    )


@dataclass
class SpeedRamp:
    """Port of SpeedRamp: speed easing in/out over the clip's own footage."""

    in_from: float = 0.0
    in_to: float = 0.0
    out_from: float = 0.0
    out_to: float = 0.0
    start_speed: float = 1.0
    end_speed: float = 1.0

    def speed(self, s: float, mid: float) -> float:
        if s < self.in_to:
            if s <= self.in_from:
                return self.start_speed
            return self._blend(self.start_speed, mid, (s - self.in_from) / (self.in_to - self.in_from))
        if s > self.out_from:
            if s >= self.out_to:
                return self.end_speed
            return self._blend(mid, self.end_speed, (s - self.out_from) / (self.out_to - self.out_from))
        return mid

    @staticmethod
    def _blend(a: float, b: float, u: float) -> float:
        eased = u * u * (3.0 - 2.0 * u)
        a = max(a, MIN_SPEED)
        b = max(b, MIN_SPEED)
        return math.exp(math.log(a) + (math.log(b) - math.log(a)) * eased)

    @property
    def marks(self) -> list[float]:
        return [self.in_from, self.in_to, self.out_from, self.out_to]

    def span(self, s0: float, s1: float, mid: float) -> float:
        """Timeline seconds needed to play footage s0..s1."""
        if s1 < s0:
            return -self.span(s1, s0, mid)
        total = 0.0
        cursor = s0
        for mark in self.marks + [s1]:
            if mark <= cursor:
                continue
            end = min(mark, s1)
            total += self._piece(cursor, end, mid)
            cursor = end
            if cursor >= s1:
                break
        return total

    def _piece(self, a: float, b: float, mid: float) -> float:
        if b <= a:
            return 0.0
        va = self.speed(a, mid)
        vb = self.speed(b, mid)
        vm = self.speed((a + b) / 2, mid)
        if abs(va - vb) < 1e-12 and abs(va - vm) < 1e-12:
            return (b - a) / max(va, MIN_SPEED)
        steps = 24
        step = (b - a) / steps
        total = 1.0 / max(va, MIN_SPEED) + 1.0 / max(vb, MIN_SPEED)
        for i in range(1, steps):
            weight = 2 if i % 2 == 0 else 4
            total += weight / max(self.speed(a + i * step, mid), MIN_SPEED)
        return total * step / 3.0

    def source(self, s0: float, after: float, mid: float) -> float:
        """Footage reached after playing `after` timeline seconds from s0."""
        if abs(after) < 1e-12:
            return s0
        forward = after > 0
        left = abs(after)
        cursor = s0
        stops = sorted(m for m in self.marks if m > s0) if forward else sorted(
            (m for m in self.marks if m < s0), reverse=True
        )
        for mark in stops:
            spent = abs(self.span(cursor, mark, mid))
            if spent >= left:
                return self._solve(cursor, mark, left, mid)
            left -= spent
            cursor = mark
        speed = max(self.speed(cursor + (1e-9 if forward else -1e-9), mid), MIN_SPEED)
        return cursor + (1.0 if forward else -1.0) * left * speed

    def _solve(self, a: float, b: float, seconds: float, mid: float) -> float:
        lo, hi = 0.0, 1.0
        for _ in range(40):
            middle = (lo + hi) / 2
            if abs(self.span(a, a + (b - a) * middle, mid)) < seconds:
                lo = middle
            else:
                hi = middle
        return a + (b - a) * (lo + hi) / 2

    def extremes(self, mid: float) -> tuple[float, float]:
        values = (self.start_speed, mid, self.end_speed)
        return min(values), max(values)


@dataclass
class CaptionStyle:
    """Port of CaptionStyle: one look for the whole caption track."""

    size: float = 0.058
    y: float = 0.78
    x: float = 0.5
    align: str = "center"
    color: str = "#FFFFFF"
    outline: bool = True
    outline_color: str = "#000000"
    highlight_color: str = "#FFD640"
    highlight_words: list[str] = field(default_factory=list)  # 除了数字，还要标黄的关键词
    bold: bool = True
    shadow: bool = False
    font: str = "Microsoft YaHei"  # 字幕字体（整片一款，按片子调性定）


@dataclass
class CaptionBlock:
    """One caption on the timeline: a phrase shown for `start`..`end`."""

    start: float = 0.0
    end: float = 0.0
    text: str = ""

    @property
    def duration(self) -> float:
        return max(0.0, self.end - self.start)


@dataclass
class TextSpec:
    """Text/solid clip appearance. size is a fraction of canvas height."""

    text: str = "文字"
    size: float = 0.07
    color: str = "#FFFFFF"
    x: float = 0.5
    y: float = 0.5
    bold: bool = False
    box: bool = False
    box_color: str = "#000000"
    box_alpha: float = 0.5
    align: str = "center"  # center：x 是中心；left：x 是左边缘（水印用）
    outline: bool = False
    outline_color: str = "#000000"


@dataclass
class Transition:
    """Port of TransitionKind: dissolve / dipToBlack / wipe, measured in seconds."""

    kind: str = "dissolve"
    duration: float = 0.5

    def clamped(self, limit: float) -> Transition:
        return Transition(kind=self.kind, duration=clamp(self.duration, 0.0, max(0.0, limit)))


TRANSITION_KINDS = ("dissolve", "dipToBlack", "wipe")


@dataclass
class MediaAsset:
    path: str
    name: str
    duration: float
    width: int
    height: int
    fps: float
    has_audio: bool
    kind: str = CLIP_VIDEO
    relative_path: str | None = None
    id: str = field(default_factory=new_id)
    # Colour tags as the file carries them (MediaAnalyzer's sourceColor on the Mac).
    transfer: str = "bt709"
    primaries: str = "bt709"
    bit_depth: int = 8

    @property
    def is_hdr(self) -> bool:
        return self.transfer in HDR_TRANSFERS

    @property
    def url(self) -> Path:
        return Path(self.path)


@dataclass
class Clip:
    asset_id: str = ""
    start: float = 0.0
    duration: float = 0.0
    source_start: float = 0.0
    speed: float = 1.0
    fade_in: float = 0.0
    fade_out: float = 0.0
    fade_in_curve: str = "linear"
    fade_out_curve: str = "linear"
    gain_db: float = 0.0
    muted: bool = False
    kind: str = CLIP_VIDEO
    track_id: str = ""
    reversed: bool = False
    freeze: bool = False
    ramp: SpeedRamp | None = None
    enhance: str = "off"  # off | denoise | voice
    transform: Transform = field(default_factory=Transform)
    grade: Grade = field(default_factory=Grade)
    eq: Equalizer = field(default_factory=Equalizer)
    text: TextSpec = field(default_factory=TextSpec)
    color: str = "#000000"  # 色块自身的颜色（Port of Clip.color）
    transition_in: Transition | None = None
    link_id: str | None = None
    # Effects added in the Inspector; None until added (port of the Swift clip's effects).
    mask: ClipMask | None = None
    green_screen: ChromaKey | None = None
    drop_shadow: Shadow | None = None
    hue_saturation: HueSaturation | None = None
    levels: Levels | None = None
    grain: FilmGrain | None = None
    blend: ClipBlend | None = None
    id: str = field(default_factory=new_id)

    @property
    def end(self) -> float:
        return self.start + self.duration

    @property
    def source_length(self) -> float:
        if self.freeze:
            return 0.0
        if self.ramp is not None:
            return max(0.0, self.ramp.source(self.source_start, self.duration, self.speed) - self.source_start)
        return self.duration * self.speed

    @property
    def source_end(self) -> float:
        return self.source_start + self.source_length

    def source_time(self, at: float) -> float:
        """Map a timeline time inside this clip to source media time."""
        if self.freeze:
            return self.source_start
        if self.ramp is not None:
            return self.ramp.source(self.source_start, at - self.start, self.speed)
        return self.source_start + (at - self.start) * self.speed

    def speed_at_source(self, source: float) -> float:
        """Playback speed at a point in the footage."""
        if self.ramp is None:
            return self.speed
        return self.ramp.speed(source, self.speed)

    @property
    def is_ramped(self) -> bool:
        return self.ramp is not None and not self.freeze

    # -- effects that are switched on (port of RenderLayer's filtering) ------
    @property
    def takes_layer_effects(self) -> bool:
        """Video, photo and solid clips carry masks, keys, grain, blend and shadows."""
        return self.kind in (CLIP_VIDEO, CLIP_IMAGE, CLIP_SOLID)

    @property
    def takes_colour_adjust(self) -> bool:
        """Hue/Saturation and Levels work on footage."""
        return self.kind in (CLIP_VIDEO, CLIP_IMAGE)

    @property
    def active_mask(self) -> ClipMask | None:
        if not self.takes_layer_effects or self.mask is None or not self.mask.on:
            return None
        return self.mask

    @property
    def active_key(self) -> ChromaKey | None:
        if not self.takes_layer_effects or self.green_screen is None:
            return None
        return self.green_screen if self.green_screen.on else None

    @property
    def active_grain(self) -> FilmGrain | None:
        if not self.takes_layer_effects or self.grain is None:
            return None
        grain = self.grain
        return grain if grain.on and grain.amount > EPSILON else None

    @property
    def active_blend(self) -> ClipBlend | None:
        if not self.takes_layer_effects or self.blend is None:
            return None
        blend = self.blend
        return blend if blend.on and not blend.is_neutral else None

    @property
    def active_shadow(self) -> Shadow | None:
        """Its own Drop Shadow, or the one a mask casts."""
        if not self.takes_layer_effects:
            return None
        mask = self.active_mask
        if mask is not None:
            spec = mask.shadow_spec()
            if spec is not None:
                return spec
        if self.drop_shadow is not None and self.drop_shadow.on:
            return self.drop_shadow
        return None

    @property
    def active_hue_saturation(self) -> HueSaturation | None:
        if not self.takes_colour_adjust or self.hue_saturation is None:
            return None
        hs = self.hue_saturation
        return hs if hs.on and not hs.is_neutral else None

    @property
    def active_levels(self) -> Levels | None:
        if not self.takes_colour_adjust or self.levels is None:
            return None
        levels = self.levels
        return levels if levels.on and not levels.is_neutral else None

    def trim_head(self, to: float) -> None:
        """Port of Clip.trimHead, including fade clamping."""
        delta = to - self.start
        new_source = self.source_time(to)
        self.start = to
        self.duration = max(0.0, self.duration - delta)
        if not self.freeze:
            self.source_start = max(0.0, new_source)
        self.clamp_fades()

    def trim_tail(self, to: float) -> None:
        """Port of Clip.trimTail."""
        self.duration = max(0.0, to - self.start)
        self.clamp_fades()

    def clamp_fades(self) -> None:
        self.fade_in = clamp(self.fade_in, 0.0, self.duration)
        self.fade_out = clamp(self.fade_out, 0.0, self.duration - self.fade_in)

    def sanitize(self) -> None:
        self.start = max(0.0, self.start)
        self.duration = max(0.0, self.duration)
        self.source_start = max(0.0, self.source_start)
        self.speed = clamp(self.speed, MIN_SPEED, MAX_SPEED)
        self.transform = self.transform.clamped()
        self.grade = self.grade.clamped()
        self.eq = self.eq.clamped()
        if self.enhance not in ("off", "denoise", "voice"):
            self.enhance = "off"
        if self.fade_in_curve not in FADE_CURVES:
            self.fade_in_curve = "linear"
        if self.fade_out_curve not in FADE_CURVES:
            self.fade_out_curve = "linear"
        if self.ramp is not None:
            self.ramp.start_speed = clamp(self.ramp.start_speed, MIN_SPEED, MAX_SPEED)
            self.ramp.end_speed = clamp(self.ramp.end_speed, MIN_SPEED, MAX_SPEED)
            self.ramp.in_from = max(0.0, self.ramp.in_from)
            self.ramp.in_to = max(self.ramp.in_from, self.ramp.in_to)
            self.ramp.out_from = max(self.ramp.in_to, self.ramp.out_from)
            self.ramp.out_to = max(self.ramp.out_from, self.ramp.out_to)
        if self.transition_in is not None:
            self.transition_in = self.transition_in.clamped(self.duration)
        if self.mask is not None:
            self.mask = self.mask.clamped()
        if self.green_screen is not None:
            self.green_screen = self.green_screen.clamped()
        if self.drop_shadow is not None:
            self.drop_shadow = self.drop_shadow.clamped()
        if self.hue_saturation is not None:
            self.hue_saturation = self.hue_saturation.clamped()
        if self.levels is not None:
            self.levels = self.levels.clamped()
        if self.grain is not None:
            self.grain = self.grain.clamped()
        if self.blend is not None:
            self.blend = self.blend.clamped()
        self.clamp_fades()

    def deep_copy(self) -> Clip:
        clone = copy.deepcopy(self)
        clone.id = new_id()
        return clone


@dataclass
class Project:
    """Port of the Swift Project: canvas, tracks, clips, assets, markers."""

    width: int = 1920
    height: int = 1080
    fps: float = 30.0
    hdr: bool = False
    tracks: list[Track] = field(default_factory=list)
    clips: list[Clip] = field(default_factory=list)
    assets: list[MediaAsset] = field(default_factory=list)
    markers: list[float] = field(default_factory=list)
    in_point: float | None = None
    out_point: float | None = None
    name: str = "未命名项目"
    captions: list[CaptionBlock] = field(default_factory=list)
    caption_style: CaptionStyle = field(default_factory=CaptionStyle)
    captions_hidden: bool = False
    media_folders: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not self.tracks:
            self.tracks.append(Track(kind=TRACK_VIDEO, name="V1"))
        for clip in self.clips:
            if not clip.track_id:
                clip.track_id = self.tracks[0].id

    @classmethod
    def from_asset(cls, asset: MediaAsset) -> Project:
        project = cls(
            width=asset.width,
            height=asset.height,
            fps=asset.fps if asset.fps > 1 else 30.0,
            assets=[asset],
        )
        project.clips.append(
            Clip(asset_id=asset.id, start=0.0, duration=asset.duration, track_id=project.tracks[0].id)
        )
        return project

    # ---- lookups -----------------------------------------------------------
    @property
    def duration(self) -> float:
        video_ids = {track.id for track in self.tracks if track.is_video and not track.hidden}
        scoped = [clip for clip in self.clips if clip.track_id in video_ids] if video_ids else self.clips
        return max((clip.end for clip in scoped), default=0.0)

    def track(self, track_id: str) -> Track | None:
        return next((track for track in self.tracks if track.id == track_id), None)

    def video_tracks(self) -> list[Track]:
        return [track for track in self.tracks if track.is_video]

    def audio_tracks(self) -> list[Track]:
        return [track for track in self.tracks if not track.is_video]

    def asset(self, asset_id: str) -> MediaAsset | None:
        return next((asset for asset in self.assets if asset.id == asset_id), None)

    def clip(self, clip_id: str) -> Clip | None:
        return next((clip for clip in self.clips if clip.id == clip_id), None)

    def clips_on(self, track_id: str) -> list[Clip]:
        return sorted(
            (clip for clip in self.clips if clip.track_id == track_id), key=lambda c: c.start
        )

    def ordered_clips(self, track_id: str | None = None) -> list[Clip]:
        if track_id is not None:
            return self.clips_on(track_id)
        return sorted(self.clips, key=lambda clip: (clip.start, clip.end))

    def clip_at(self, time: float, track_id: str | None = None) -> Clip | None:
        pool = self.clips_on(track_id) if track_id else self.ordered_clips()
        for clip in pool:
            if clip.start - EPSILON <= time < clip.end - EPSILON:
                return clip
        return None

    def next_clip(self, clip_id: str) -> Clip | None:
        current = self.clip(clip_id)
        if current is None:
            return None
        return next(
            (
                clip
                for clip in self.clips_on(current.track_id)
                if clip.start >= current.end - EPSILON
            ),
            None,
        )

    def previous_clip(self, clip_id: str) -> Clip | None:
        current = self.clip(clip_id)
        if current is None:
            return None
        candidates = [
            clip for clip in self.clips_on(current.track_id) if clip.end <= current.start + EPSILON
        ]
        return candidates[-1] if candidates else None

    # ---- editing -----------------------------------------------------------
    def split(self, ids: set[str], at: float) -> set[str]:
        """Port of Project.split: half-frame minimum, fades reset on the cut."""
        min_duration = 0.5 / max(self.fps, 1.0)
        created: set[str] = set()
        for clip_id in list(ids):
            clip = self.clip(clip_id)
            if clip is None:
                continue
            if not (clip.start + min_duration < at < clip.end - min_duration):
                continue
            right = clip.deep_copy()
            right.fade_in = 0.0
            right.transition_in = None
            right.trim_head(at)
            clip.fade_out = 0.0
            clip.trim_tail(at)
            self.clips.append(right)
            created.add(right.id)
        return created

    def remove(self, ids: set[str], ripple: bool = True) -> None:
        """Port of Project.remove: ripple-delete closes gaps on the same track."""
        removed = sorted(
            (clip for clip in self.clips if clip.id in ids),
            key=lambda clip: clip.start,
            reverse=True,
        )
        self.clips = [clip for clip in self.clips if clip.id not in ids]
        if not ripple:
            return
        for gone in removed:
            for clip in self.clips:
                if clip.track_id == gone.track_id and clip.start >= gone.end - EPSILON:
                    clip.start = max(0.0, clip.start - gone.duration)

    def remove_range(self, start: float, end: float, track_ids: set[str] | None = None) -> None:
        """Port of Project.removeRange: cut `start`…`end` out and close the gap on every track.

        Clips crossing either edge are cut there; locked tracks are left alone.
        """
        if end <= start:
            raise ValueError("end 必须大于 start")
        span = end - start
        allowed = {track.id for track in self.tracks if not track.locked}
        for clip in list(self.clips):
            if clip.track_id not in allowed:
                continue
            if track_ids is not None and clip.track_id not in track_ids:
                continue
            if clip.end <= start + EPSILON or clip.start >= end - EPSILON:
                if clip.start >= end - EPSILON:
                    clip.start = max(0.0, clip.start - span)
                continue
            if clip.start < start and clip.end > end:
                tail = clip.deep_copy()
                tail.trim_head(end)
                tail.start = max(0.0, tail.start - span)
                clip.trim_tail(start)
                self.clips.append(tail)
            elif clip.start < start:
                clip.trim_tail(start)
            else:
                clip.trim_head(end)
                clip.start = max(0.0, clip.start - span)
        self.clips = [clip for clip in self.clips if clip.duration > 0.0001]

    def move(self, clip_id: str, new_start: float, track_id: str | None = None) -> None:
        clip = self.clip(clip_id)
        if clip is None:
            return
        clip.start = max(0.0, new_start)
        if track_id:
            target = self.track(track_id)
            if target is not None and target.is_video == (clip.kind != CLIP_AUDIO):
                clip.track_id = track_id

    def set_speed(self, clip_id: str, speed: float) -> None:
        """Port of Clip.retime: source range is preserved, duration retimes."""
        clip = self.clip(clip_id)
        if clip is None or clip.freeze:
            return
        speed = clamp(speed, MIN_SPEED, MAX_SPEED)
        source_length = clip.source_length
        clip.speed = speed
        if clip.ramp is not None:
            clip.duration = clip.ramp.span(clip.source_start, clip.source_start + source_length, speed)
        else:
            clip.duration = source_length / speed
        clip.clamp_fades()

    def set_ramp(self, clip_id: str, start_speed: float, end_speed: float) -> None:
        """Port of the inspector's speed graph: ease from start to mid, then mid to end."""
        clip = self.clip(clip_id)
        if clip is None or clip.freeze:
            return
        s0, s1 = clip.source_start, clip.source_end
        if s1 - s0 <= EPSILON:
            return
        length = s1 - s0
        span = min(max(length * 0.25, 0.5), 2.0, length / 2)
        clip.ramp = SpeedRamp(
            in_from=s0,
            in_to=s0 + span,
            out_from=s1 - span,
            out_to=s1,
            start_speed=clamp(start_speed, MIN_SPEED, MAX_SPEED),
            end_speed=clamp(end_speed, MIN_SPEED, MAX_SPEED),
        )
        clip.duration = clip.ramp.span(s0, s1, clip.speed)
        clip.clamp_fades()

    def clear_ramp(self, clip_id: str, keep_duration: bool = True) -> None:
        clip = self.clip(clip_id)
        if clip is None:
            return
        footage = clip.source_length
        clip.ramp = None
        if keep_duration:
            clip.duration = footage / max(clip.speed, MIN_SPEED)
        clip.clamp_fades()

    # ---- captions ----------------------------------------------------------
    def set_captions(self, blocks: list[CaptionBlock]) -> None:
        cleaned = [
            CaptionBlock(start=max(0.0, b.start), end=max(b.start + 0.05, b.end), text=b.text.strip())
            for b in blocks
            if b.text.strip()
        ]
        cleaned.sort(key=lambda block: block.start)
        self.captions = cleaned
        self.captions_hidden = False

    def caption_at(self, time: float) -> CaptionBlock | None:
        for block in self.captions:
            if block.start - EPSILON <= time < block.end - EPSILON:
                return block
        return None

    def set_transition(self, clip_id: str, kind: str, duration: float) -> None:
        clip = self.clip(clip_id)
        if clip is None:
            return
        if kind not in TRANSITION_KINDS or duration <= EPSILON:
            clip.transition_in = None
            return
        clip.transition_in = Transition(kind=kind, duration=duration).clamped(clip.duration)

    # ---- timeline helpers --------------------------------------------------
    def snap_targets(self) -> list[float]:
        """Port of snapTargets: clip edges, markers, timeline start and end."""
        targets = {0.0, self.duration}
        targets.update(clip.start for clip in self.clips)
        targets.update(clip.end for clip in self.clips)
        targets.update(self.markers)
        if self.in_point is not None:
            targets.add(self.in_point)
        if self.out_point is not None:
            targets.add(self.out_point)
        return sorted(targets)

    def snap(self, time: float, threshold: float) -> float:
        best = time
        best_distance = float("inf")
        for target in self.snap_targets():
            distance = abs(target - time)
            if distance <= threshold and distance < best_distance:
                best = target
                best_distance = distance
        return best

    def trim_limit(self, clip_id: str, edge: str) -> tuple[float, float]:
        """Port of trimLimits: how far head/tail can move without eating the source."""
        clip = self.clip(clip_id)
        if clip is None:
            return (0.0, 0.0)
        if clip.kind in (CLIP_TEXT, CLIP_SOLID) or clip.freeze:
            return (-math.inf, math.inf)
        asset = self.asset(clip.asset_id)
        if asset is None:
            return (0.0, clip.duration)
        min_duration = 0.5 / max(self.fps, 1.0)
        if edge == "head":
            head_room = clip.source_start / max(clip.speed, EPSILON)
            return (clip.start - head_room, clip.end - min_duration)
        tail_room = (asset.duration - clip.source_end) / max(clip.speed, EPSILON)
        return (clip.start + min_duration, clip.end + max(0.0, tail_room))

    def audio_clip_for(self, clip: Clip) -> Clip | None:
        if not clip.link_id:
            return None
        return next(
            (
                other
                for other in self.clips
                if other.link_id == clip.link_id
                and other.id != clip.id
                and other.kind == CLIP_AUDIO
            ),
            None,
        )

    # ---- integrity ---------------------------------------------------------
    def validate(self) -> None:
        for clip in self.clips:
            if clip.duration <= 0:
                raise ValueError("时间线包含无效片段。")
            if clip.source_start < 0:
                raise ValueError("时间线包含无效片段。")
            if clip.kind not in (CLIP_TEXT, CLIP_SOLID) and self.asset(clip.asset_id) is None:
                raise ValueError("片段引用的素材不存在。")

    def sanitize(self) -> None:
        """Port of Project.sanitize: drop bad clips and clamp every parameter."""
        valid_tracks = {track.id for track in self.tracks}
        kept: list[Clip] = []
        for clip in self.clips:
            if clip.duration <= EPSILON:
                continue
            if clip.track_id not in valid_tracks:
                clip.track_id = self.tracks[0].id
            if clip.kind not in (CLIP_TEXT, CLIP_SOLID) and self.asset(clip.asset_id) is None:
                continue
            clip.sanitize()
            kept.append(clip)
        self.clips = kept
        self.width = max(2, int(self.width))
        self.height = max(2, int(self.height))
        self.fps = max(1.0, self.fps)
        self.markers = sorted({max(0.0, time) for time in self.markers})
        self.captions = sorted(
            (
                CaptionBlock(
                    start=max(0.0, block.start),
                    end=max(block.start + 0.05, block.end),
                    text=block.text.strip(),
                )
                for block in self.captions
                if block.text.strip()
            ),
            key=lambda block: block.start,
        )

    def add_track(self, kind: str = TRACK_VIDEO) -> Track:
        existing = len(self.video_tracks()) if kind == TRACK_VIDEO else len(self.audio_tracks())
        label = f"{'V' if kind == TRACK_VIDEO else 'A'}{existing + 1}"
        track = Track(kind=kind, name=label)
        if kind == TRACK_VIDEO:
            video = self.video_tracks()
            index = self.tracks.index(video[0]) if video else 0
            self.tracks.insert(index, track)
        else:
            self.tracks.append(track)
        return track

    def link_audio(self, video_clip: Clip) -> Clip:
        """Detach audio as a linked clip on the first audio track (⌘L equivalent)."""
        audio_tracks = self.audio_tracks()
        track = audio_tracks[0] if audio_tracks else self.add_track(TRACK_AUDIO)
        linked = copy.deepcopy(video_clip)
        linked.id = new_id()
        linked.kind = CLIP_AUDIO
        linked.track_id = track.id
        linked.link_id = video_clip.link_id or new_id()
        video_clip.link_id = linked.link_id
        self.clips.append(linked)
        return linked
