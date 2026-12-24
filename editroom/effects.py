"""Clip effects, ported from Editroom/Engine/ClipEffects.swift.

What Core Image does on the Mac with GPU filters is done here with FFmpeg filter
chains, plus two small files made once and cached: a colour cube for Hue/Saturation
and Levels (`lut3d`), and the mask's shape as a greyscale PNG (rounded rectangle,
turned, softened, kept inside or outside).
"""

from __future__ import annotations

import hashlib
import math
import shutil
import subprocess
import tempfile
from pathlib import Path

from .model import (
    HUE_RANGE_CENTRES,
    HUE_RANGES,
    ChromaKey,
    FilmGrain,
    HueSaturation,
    Levels,
    Shadow,
)

CUBE_DIMENSION = 32
# Masks are worked out at most this wide and scaled up: the expression is evaluated
# once per pixel, and a soft edge hides the difference.
MASK_MAX_WIDTH = 960


class EffectError(RuntimeError):
    pass


# -- colour maths ---------------------------------------------------------
def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _hsl(rgb: tuple[float, float, float]) -> tuple[float, float, float]:
    r, g, b = rgb
    high, low = max(r, g, b), min(r, g, b)
    lightness = (high + low) / 2.0
    if high - low < 1e-9:
        return 0.0, 0.0, lightness
    delta = high - low
    saturation = delta / (2.0 - high - low) if lightness > 0.5 else delta / (high + low)
    if high == r:
        hue = (g - b) / delta + (6.0 if g < b else 0.0)
    elif high == g:
        hue = (b - r) / delta + 2.0
    else:
        hue = (r - g) / delta + 4.0
    return hue * 60.0, saturation, lightness


def _rgb(hue: float, saturation: float, lightness: float) -> tuple[float, float, float]:
    if saturation <= 1e-9:
        return lightness, lightness, lightness
    q = lightness * (1.0 + saturation) if lightness < 0.5 else lightness + saturation - lightness * saturation
    p = 2.0 * lightness - q

    def channel(t: float) -> float:
        if t < 0.0:
            t += 1.0
        if t > 1.0:
            t -= 1.0
        if t < 1.0 / 6.0:
            return p + (q - p) * 6.0 * t
        if t < 0.5:
            return q
        if t < 2.0 / 3.0:
            return p + (q - p) * (2.0 / 3.0 - t) * 6.0
        return p

    h = hue / 360.0
    return channel(h + 1.0 / 3.0), channel(h), channel(h - 1.0 / 3.0)


def adjust(rgb: tuple[float, float, float], hue_saturation: HueSaturation) -> tuple[float, float, float]:
    """Port of ClipEffects.adjust: Master for every colour plus each range near its hue.

    Neighbouring ranges overlap (fully within 15 degrees, fading out by 45) so their
    shares add up to the whole and are applied once.
    """
    hue, saturation, lightness = _hsl(rgb)
    shift_hue = shift_saturation = shift_lightness = 0.0
    for name in HUE_RANGES:
        shift = hue_saturation.shift(name)
        if shift.is_zero:
            continue
        weight = 1.0
        centre = HUE_RANGE_CENTRES[name]
        if centre is not None:
            distance = abs(((hue - centre + 540.0) % 360.0) - 180.0)
            if distance <= 15.0:
                weight = 1.0
            elif distance >= 45.0:
                continue
            else:
                weight = 1.0 - (distance - 15.0) / 30.0
            if weight <= 0.0:
                continue
        shift_hue += shift.hue * weight
        shift_saturation += shift.saturation / 100.0 * weight
        shift_lightness += shift.lightness / 100.0 * weight
    shift_saturation = _clamp(shift_saturation, -1.0, 1.0)
    shift_lightness = _clamp(shift_lightness, -1.0, 1.0)
    hue = (hue + shift_hue + 720.0) % 360.0
    if shift_saturation < 0:
        saturation *= 1.0 + shift_saturation
    else:
        saturation += (1.0 - saturation) * shift_saturation
    if shift_lightness < 0:
        lightness *= 1.0 + shift_lightness
    else:
        lightness += (1.0 - lightness) * shift_lightness
    return _rgb(hue, _clamp(saturation, 0.0, 1.0), _clamp(lightness, 0.0, 1.0))


def apply_levels(rgb: tuple[float, float, float], levels: Levels) -> tuple[float, float, float]:
    """Port of ClipEffects' Levels step: black/white spread out, then Photoshop's gamma."""
    low = levels.black / 255.0
    high = max(low + 1.0 / 255.0, levels.white / 255.0)
    power = 1.0 / levels.gamma

    def level(value: float) -> float:
        return min(1.0, max(0.0, (value - low) / (high - low))) ** power

    return level(rgb[0]), level(rgb[1]), level(rgb[2])


def adjust_cube(hue_saturation: HueSaturation | None, levels: Levels | None):
    """The colour table for a clip's Hue/Saturation then Levels, or None when neither changes anything."""
    if hue_saturation is None and levels is None:
        return None
    n = CUBE_DIMENSION
    values: list[float] = []
    for b in range(n):
        for g in range(n):
            for r in range(n):
                colour = (r / (n - 1), g / (n - 1), b / (n - 1))
                if hue_saturation is not None:
                    colour = adjust(colour, hue_saturation)
                if levels is not None:
                    colour = apply_levels(colour, levels)
                values.extend((colour[0], colour[1], colour[2]))
    return values


def _cache_dir(name: str) -> Path:
    folder = Path(tempfile.gettempdir()) / name
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _key(*parts) -> str:
    return hashlib.sha1(repr(parts).encode("utf-8")).hexdigest()[:20]


def cube_path(hue_saturation: HueSaturation | None, levels: Levels | None) -> str | None:
    """Writes (once) and returns a .cube file for the clip's adjustment; None when it's neutral."""
    if hue_saturation is not None and hue_saturation.is_neutral:
        hue_saturation = None
    if levels is not None and levels.is_neutral:
        levels = None
    values = adjust_cube(hue_saturation, levels)
    if values is None:
        return None
    key = _key(
        "adjust",
        CUBE_DIMENSION,
        [(name, hue_saturation.shift(name).hue, hue_saturation.shift(name).saturation,
          hue_saturation.shift(name).lightness) for name in HUE_RANGES] if hue_saturation else None,
        (levels.black, levels.white, levels.gamma) if levels else None,
    )
    path = _cache_dir("editroom-luts") / f"{key}.cube"
    if path.is_file():
        return str(path)
    n = CUBE_DIMENSION
    lines = ["# Editroom Hue/Saturation + Levels", f"LUT_3D_SIZE {n}"]
    for index in range(n * n * n):
        base = index * 3
        lines.append(
            f"{values[base]:.6f} {values[base + 1]:.6f} {values[base + 2]:.6f}"
        )
    temporary = path.with_suffix(".tmp")
    temporary.write_text("\n".join(lines) + "\n", encoding="utf-8")
    temporary.replace(path)
    return str(path)


# -- mask -----------------------------------------------------------------
def _ffmpeg() -> str:
    bundled = Path(__file__).resolve().parent.parent / "bin" / "ffmpeg.exe"
    if bundled.is_file():
        return str(bundled)
    found = shutil.which("ffmpeg")
    if found is None:
        raise EffectError("未找到 ffmpeg，无法生成蒙版。")
    return found


def mask_size(width: int, height: int) -> tuple[int, int]:
    """The size the mask is worked out at (never wider than MASK_MAX_WIDTH)."""
    if width <= MASK_MAX_WIDTH:
        return width, height
    scale = MASK_MAX_WIDTH / float(width)
    return MASK_MAX_WIDTH, max(2, int(round(height * scale)))


def _smooth(value: float) -> str:
    return f"{value:.4f}"


def mask_expression_for(mask, width: int, height: int) -> str:
    """A geq `lum` expression giving the mask's coverage (0-255) at `width` x `height`.

    Distance to the rounded rectangle, so one expression covers the corners, the
    rotation and the soft edge (which fades inward, as the Mac's does).
    """
    centre_x, centre_y = mask.x * width, mask.y * height
    half_w = max(1.0, mask.width * width) / 2.0
    half_h = max(1.0, mask.height * height) / 2.0
    radius = min(half_w, half_h) * _clamp(mask.corners / 100.0, 0.0, 1.0)
    soft = mask.feather * height / 1080.0
    angle = math.radians(mask.rotation)
    cos_a, sin_a = math.cos(angle), math.sin(angle)
    dx = f"({cos_a:.8f}*(X-{centre_x:.4f})+{sin_a:.8f}*(Y-{centre_y:.4f}))"
    dy = f"({-sin_a:.8f}*(X-{centre_x:.4f})+{cos_a:.8f}*(Y-{centre_y:.4f}))"
    distance = (
        f"hypot(max(abs({dx})-{_smooth(half_w - radius)},0),"
        f"max(abs({dy})-{_smooth(half_h - radius)},0))-{_smooth(radius)}"
    )
    if soft > 0.5:
        coverage = f"255*clip(0.5-({distance})/{_smooth(soft)},0,1)"
    else:
        coverage = f"255*lte({distance},0)"
    if mask.keep_outside:
        coverage = f"(255-({coverage}))"
    return coverage


def mask_image(mask, width: int, height: int) -> str:
    """Writes (once) and returns a greyscale PNG of the mask for this frame size."""
    out_w, out_h = mask_size(width, height)
    key = _key(
        "mask-v2",
        out_w,
        out_h,
        mask.x,
        mask.y,
        mask.width,
        mask.height,
        mask.rotation,
        mask.feather,
        mask.corners,
        mask.keep_outside,
    )
    path = _cache_dir("editroom-masks") / f"{key}.png"
    if path.is_file():
        return str(path)
    expression = mask_expression_for(mask, out_w, out_h)
    command = [
        _ffmpeg(),
        "-hide_banner",
        "-loglevel",
        "error",
        "-nostdin",
        "-y",
        "-f",
        "lavfi",
        "-i",
        f"color=c=black:s={out_w}x{out_h}:d=1",
        "-vf",
        f"format=gray,geq=lum='{expression}'",
        "-frames:v",
        "1",
        str(path),
    ]
    result = subprocess.run(command, capture_output=True)
    if result.returncode != 0 or not path.is_file():
        message = result.stderr.decode("utf-8", "replace").strip()
        raise EffectError(f"生成蒙版失败：{message[:200]}")
    return str(path)


# -- green screen ---------------------------------------------------------
def chroma_key_filter(key: ChromaKey) -> str:
    """Port of ClipEffects.key: the screen colour taken out, spilled colour toned down."""
    # More threshold takes out more: colours less strongly the screen's go too.
    similarity = 0.32 * (1.0 - _clamp(key.threshold / 100.0, 0.0, 1.0)) + 0.02
    blend = 0.01 + _clamp(key.feather / 100.0, 0.0, 1.0) * 0.3
    colour = "0x0000FF" if key.blue else "0x00FF00"
    return f"chromakey=color={colour}:similarity={similarity:.4f}:blend={blend:.4f}"


# -- film grain -----------------------------------------------------------
def grain_arguments(grain: FilmGrain) -> str:
    """FFmpeg `noise` arguments approximating the Mac's grain.

    Bigger sizes and rougher grain can't be had per-pixel in FFmpeg, so Size and
    Roughness soften the strength instead of changing the clump size.
    """
    amount = _clamp(grain.amount / 100.0, 0.0, 1.0)
    size = _clamp(grain.size / 100.0, 0.0, 1.0)
    rough = _clamp(grain.roughness / 100.0, 0.0, 1.0)
    strength = max(1, min(100, int(round(amount * 26.0 * (1.0 - 0.35 * size) * (1.0 + 0.5 * rough)))))
    chroma = int(round(_clamp(grain.colour / 100.0, 0.0, 1.0) * amount * 12.0))
    parts = [f"c0s={strength}", f"allf=t+u"]
    if chroma > 0:
        parts = [f"c0s={strength}", f"c1s={chroma}", f"c2s={chroma}", "allf=t+u"]
    return ":".join(parts)


# -- blend ---------------------------------------------------------------
# Photoshop's separable modes have FFmpeg equivalents; the four that mix channels
# (Hue, Saturation, Color, Luminosity) can't be expressed in blend's per-component
# maths, so they fall back to Normal.
BLEND_ARGUMENTS = {
    "darken": "darken",
    "multiply": "multiply",
    "colorBurn": "burn",
    "linearBurn": None,
    "lighten": "lighten",
    "screen": "screen",
    "colorDodge": "dodge",
    "add": "addition",
    "overlay": "overlay",
    "softLight": "softlight",
    "hardLight": "hardlight",
    "difference": "difference",
    "exclusion": "exclusion",
    "hue": None,
    "saturation": None,
    "color": None,
    "luminosity": None,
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


def blend_filter(mode: str, opacity: float) -> str | None:
    """The `blend` filter for a mode; None for Normal at full opacity (plain compositing).

    Linear Burn is the one separable mode FFmpeg lacks, so it's its own expression.
    """
    if mode == "normal" and opacity >= 100.0:
        return None
    amount = _clamp(opacity / 100.0, 0.0, 1.0)
    if mode == "linearBurn":
        arguments = "all_expr='clip(A+B-1,0,1)'"
    else:
        name = BLEND_ARGUMENTS.get(mode) or "normal"
        arguments = f"all_mode={name}"
    if amount < 1.0:
        arguments += f":all_opacity={amount:.4f}"
    return f"blend={arguments}"


# -- drop shadow ----------------------------------------------------------
def shadow_geometry(shadow: Shadow, height: int) -> tuple[float, float, float]:
    """(sigma, offset x, offset y) in canvas pixels for a shadow on a frame `height` tall."""
    scale = height / 1080.0
    sigma = shadow.blur * scale / 2.0
    offset_x, offset_y = shadow.offset(scale)
    return max(0.0, sigma), offset_x, offset_y
