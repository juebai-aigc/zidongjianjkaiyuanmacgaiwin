"""FFmpeg render engine: multi-track composition, transitions, grading, mixdown.

Mirrors Editroom/Engine/CompositionBuilder.swift + Exporter.swift with FFmpeg
filter graphs instead of AVFoundation.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from . import effects
from .model import (
    CLIP_AUDIO,
    CLIP_IMAGE,
    CLIP_SOLID,
    CLIP_TEXT,
    CLIP_VIDEO,
    EPSILON,
    Clip,
    Project,
    Track,
)

FONT_CANDIDATES = (
    "C:/Windows/Fonts/msyh.ttc",
    "C:/Windows/Fonts/msyhbd.ttc",
    "C:/Windows/Fonts/arial.ttf",
)


class RenderError(RuntimeError):
    pass


# FadeCurve -> afade's built-in shapes (FFmpeg names its own set).
AFADE_CURVES = {"linear": "tri", "ease_in": "cub", "ease_out": "log", "smooth": "hsin"}


def alpha_expression(curve: str, progress: str) -> str:
    """A FadeCurve over geq's `progress` (0…1), as a geq expression."""
    p = f"({progress})"
    if curve == "ease_in":
        return f"{p}*{p}*{p}"
    if curve == "ease_out":
        return f"1-(1-{p})*(1-{p})*(1-{p})"
    if curve == "smooth":
        return f"{p}*{p}*(3-2*{p})"
    return p


def find_binary(name: str) -> str | None:
    if os.name == "nt":
        bundled = Path(__file__).resolve().parent.parent / "bin" / f"{name}.exe"
        if bundled.is_file():
            return str(bundled)
    return shutil.which(name)


def require_binary(name: str) -> str:
    binary = find_binary(name)
    if binary is None:
        raise RenderError(f"未找到 {name}。请安装 FFmpeg，并确认 {name} 已加入 PATH。")
    return binary


def ffmpeg_escape_path(path: str) -> str:
    return str(path).replace("\\", "/").replace(":", "\\:")


def drawtext_escape(text: str) -> str:
    out = text.replace("\\", r"\\")
    for char in (":", "'", ",", "[", "]", ";", "%"):
        out = out.replace(char, "\\" + char)
    return out.replace("\n", r"\n")


def font_file() -> str | None:
    for candidate in FONT_CANDIDATES:
        if Path(candidate).is_file():
            return candidate
    return None


def solid_colour(value: str) -> str:
    """A hex colour as FFmpeg's colour syntax (`0xRRGGBB`), black when unreadable."""
    text = (value or "").strip().lstrip("#")
    if len(text) == 3:
        text = "".join(char * 2 for char in text)
    if len(text) == 6 and all(char in "0123456789abcdefABCDEF" for char in text):
        return f"0x{text.upper()}"
    return "0x000000"


@dataclass
class Segment:
    """One rendered stretch of a track: either a clip or a transparent gap."""

    clip: Clip | None
    start: float
    duration: float
    transition: float = 0.0
    transition_kind: str = "dissolve"

    @property
    def end(self) -> float:
        return self.start + self.duration


@dataclass
class TrackLayout:
    track: Track
    segments: list[Segment] = field(default_factory=list)

    @property
    def end(self) -> float:
        return max((segment.end for segment in self.segments), default=0.0)


def resolve_track(project: Project, track: Track) -> TrackLayout:
    """Lay clips out with transitions: each incoming transition pulls later clips left."""
    layout = TrackLayout(track=track)
    shift = 0.0
    previous: Clip | None = None
    cursor = 0.0
    for clip in project.clips_on(track.id):
        transition = 0.0
        kind = "dissolve"
        if clip.transition_in is not None and previous is not None:
            contiguous = abs(clip.start - previous.end) < 0.01
            if contiguous:
                requested = clip.transition_in.duration
                transition = min(requested, previous.duration, clip.duration)
                kind = clip.transition_in.kind
        if transition > EPSILON:
            shift += transition
        start = max(0.0, clip.start - shift)
        if start > cursor + 0.001:
            layout.segments.append(Segment(clip=None, start=cursor, duration=start - cursor))
        layout.segments.append(
            Segment(
                clip=clip,
                start=start,
                duration=clip.duration,
                transition=transition,
                transition_kind=kind,
            )
        )
        cursor = start + clip.duration
        previous = clip
    return layout


def audible_tracks(project: Project) -> list[Track]:
    tracks = [track for track in project.tracks if not track.is_video]
    if any(track.solo for track in tracks):
        tracks = [track for track in tracks if track.solo]
    return [track for track in tracks if not track.muted]


def clip_contributes_audio(project: Project, clip: Clip) -> bool:
    if clip.muted:
        return False
    asset = project.asset(clip.asset_id)
    if asset is None or not asset.has_audio:
        return False
    if clip.kind == CLIP_AUDIO:
        return True
    if clip.link_id:
        linked = project.audio_clip_for(clip)
        if linked is not None:
            return False
    return clip.kind in (CLIP_VIDEO, CLIP_IMAGE)


def _layout_is_music(project: Project, layout: "TrackLayout") -> bool:
    """整条轨都是纯音频素材：当成背景音乐（导出时会被旁白压下去）。"""
    clips = [
        segment.clip
        for segment in layout.segments
        if segment.clip is not None and clip_contributes_audio(project, segment.clip)
    ]
    if not clips:
        return False
    for clip in clips:
        asset = project.asset(clip.asset_id)
        if asset is None or asset.kind != CLIP_AUDIO:
            return False
    return True


def _mix_streams(graph: "_Graph", streams: list[str], name: str = "mix") -> str | None:
    """把若干路音频混成一路；只有一路时原样返回。"""
    if not streams:
        return None
    if len(streams) == 1:
        return streams[0]
    inputs = "".join(f"[{stream}]" for stream in streams)
    return graph.add_filter(
        f"{inputs}amix=inputs={len(streams)}:normalize=0"
        ":dropout_transition=0:duration=longest",
        name,
    )


def rendered_duration(project: Project) -> float:
    """Timeline duration after transitions compact the layout."""
    longest = 0.0
    for track in project.video_tracks():
        if track.hidden:
            continue
        longest = max(longest, resolve_track(project, track).end)
    if longest <= EPSILON:
        longest = project.duration
    return longest


class _Graph:
    def __init__(self, project: Project, width: int, height: int, fps: float) -> None:
        self.project = project
        self.width = width
        self.height = height
        self.fps = fps
        self.inputs: list[list[str]] = []
        self.filters: list[str] = []
        self.clip_inputs: dict[tuple, int] = {}
        self.counter = 0
        # An HDR sequence (HLG) exports 10-bit; SDR footage inside it sits at standard white.
        self.hdr_output = bool(getattr(project, "hdr", False))

    def label(self, prefix: str) -> str:
        self.counter += 1
        return f"{prefix}{self.counter}"

    def add_input(self, args: list[str]) -> int:
        self.inputs.append(args)
        return len(self.inputs) - 1

    def add_filter(self, text: str, prefix: str = "s") -> str:
        name = self.label(prefix)
        self.filters.append(f"{text}[{name}]")
        return name

    def add_many(self, text: str) -> None:
        """Append a filter whose outputs are already named (split & friends)."""
        self.filters.append(text)

    def source_span(self, clip: Clip) -> float:
        """Seconds of source media to demux for a clip."""
        floor = 1.0 / max(self.fps, 1.0)
        if clip.kind == CLIP_IMAGE:
            asset = self.project.asset(clip.asset_id)
            return max(asset.duration, 0.04) if asset is not None else floor
        if clip.freeze:
            return floor
        return max(clip.source_length, floor)

    def clip_input(self, clip: Clip) -> int:
        """One demuxed input per distinct clip range: video and audio share it."""
        asset = self.project.asset(clip.asset_id)
        if asset is None:
            raise RenderError("片段引用的素材不存在。")
        span = self.source_span(clip)
        key = (asset.path, round(clip.source_start, 4), round(span, 4))
        cached = self.clip_inputs.get(key)
        if cached is not None:
            return cached
        index = self.add_input(
            ["-ss", f"{clip.source_start:.6f}", "-t", f"{span:.6f}", "-i", asset.path]
        )
        self.clip_inputs[key] = index
        return index

    # -- per clip -----------------------------------------------------------
    def video_stream(self, clip: Clip, duration: float, fill: bool = False) -> str:
        """Canvas-sized RGBA stream of exactly `duration` seconds, fully framed."""
        source = self.source_stream(clip, duration)
        # The picture fitted to the frame: effects sit on it, then Transform moves it (as on the Mac).
        asset = self.project.asset(clip.asset_id)
        upscale = bool(asset and asset.width and (self.width > asset.width or self.height > asset.height))
        picture = self.add_filter(f"[{source}]{self.fit_steps(upscale, fill)}", "fit")
        if clip.takes_layer_effects:
            picture = self.key_stream(picture, clip)
            picture = self.mask_stream(picture, clip)
        if clip.transform.animated:
            picture = self.animated_picture(picture, clip, duration)
        else:
            picture = self.move_stream(picture, clip.transform)

        grain = clip.active_grain
        if grain is not None:
            picture = self.grain_stream(picture, grain)
        steps = self.grade_steps(clip.grade)
        if steps:
            picture = self.add_filter(f"[{picture}]{','.join(steps)}", "fx")
        lut = self.grade_lut(clip.grade)
        if lut is not None:
            picture = self.alpha_safe(picture, f"lut3d=file='{lut}':interp=trilinear")
        cube = effects.cube_path(clip.active_hue_saturation, clip.active_levels)
        if cube is not None:
            picture = self.adjust_stream(picture, cube)
        shadow = clip.active_shadow
        if shadow is not None:
            picture = self.shadow_stream(picture, shadow, duration)

        picture = self.fade_stream(picture, clip, duration)
        if clip.kind == CLIP_TEXT:
            text = self.text_steps(clip.text)
            if text:
                return self.add_filter(f"[{picture}]{','.join(text)}", "tx")
        return picture

    def fade_stream(self, picture: str, clip: Clip, duration: float) -> str:
        """The clip's own fades, in the curve it asks for.

        FFmpeg's fade only ramps alpha in a straight line, so a curved fade is drawn as an alpha
        expression (geq) over just the fade's own stretch, trimmed, curved and joined back.
        """
        fade_in = min(clip.fade_in, duration)
        fade_out = min(clip.fade_out, duration - fade_in)
        if fade_in <= EPSILON and fade_out <= EPSILON:
            return picture
        in_curve = clip.fade_in_curve
        out_curve = clip.fade_out_curve
        if in_curve == "linear" and out_curve == "linear":
            steps = []
            if fade_in > EPSILON:
                steps.append(f"fade=t=in:st=0:d={fade_in:.6f}:alpha=1")
            if fade_out > EPSILON:
                start = max(0.0, duration - fade_out)
                steps.append(f"fade=t=out:st={start:.6f}:d={fade_out:.6f}:alpha=1")
            return self.add_filter(f"[{picture}]{','.join(steps)}", "fa")

        out_start = duration - fade_out
        cuts = {0.0, duration}
        if fade_in > EPSILON:
            cuts.add(fade_in)
        if fade_out > EPSILON:
            cuts.add(out_start)
        edges = sorted(cuts)
        parts = [
            (begin, end)
            for begin, end in zip(edges, edges[1:])
            if end - begin > EPSILON
        ]
        if len(parts) == 1:
            source = picture
        else:
            outputs = "".join(f"[fs{index}]" for index in range(len(parts)))
            self.add_many(f"[{picture}]split={len(parts)}{outputs}")
        pieces: list[str] = []
        for index, (begin, end) in enumerate(parts):
            steps = [f"trim=start={begin:.6f}:end={end:.6f}", "setpts=PTS-STARTPTS"]
            alphas: list[str] = []
            if fade_in > EPSILON and begin < fade_in - EPSILON:
                alphas.append(alpha_expression(in_curve, f"clip(T/{fade_in:.6f},0,1)"))
            if fade_out > EPSILON and end > out_start + EPSILON:
                alphas.append(
                    alpha_expression(
                        out_curve, f"clip(({duration:.6f}-T-{begin:.6f})/{fade_out:.6f},0,1)"
                    )
                )
            if alphas:
                alpha = alphas[0] if len(alphas) == 1 else f"min({alphas[0]},{alphas[1]})"
                steps.append(
                    "format=rgba,"
                    f"geq=r='r(X,Y)':g='g(X,Y)':b='b(X,Y)':a='p(X,Y)*({alpha})'"
                )
            label = picture if len(parts) == 1 else f"fs{index}"
            pieces.append(self.add_filter(f"[{label}]{','.join(steps)}", f"fc{index + 1}"))
        if len(pieces) == 1:
            return pieces[0]
        joined = "".join(f"[{piece}]" for piece in pieces)
        return self.add_filter(f"{joined}concat=n={len(pieces)}:v=1:a=0", "fc")

    def source_stream(self, clip: Clip, duration: float) -> str:
        """The clip's own picture at its own pace, exactly `duration` seconds long."""
        fps = self.fps
        steps: list[str] = []
        if clip.kind not in (CLIP_TEXT, CLIP_SOLID) and not self.hdr_output:
            asset = self.project.asset(clip.asset_id)
            if asset is not None and asset.is_hdr:
                # HDR footage in an SDR sequence: roll the highlights down to Rec. 709.
                steps.extend(self.tonemap_steps())
        steps.append("format=rgba")
        if clip.kind == CLIP_TEXT:
            # lavfi 的 black@0.0 出来是 yuv420p，转成 rgba 后 alpha 是不透明的黑；
            # 这里把底子压成全透明，只留 drawtext 画出来的字。
            steps.append("colorchannelmixer=aa=0.0")
        if clip.kind in (CLIP_TEXT, CLIP_SOLID):
            base = solid_colour(clip.color) if clip.kind == CLIP_SOLID else "black@0.0"
            index = self.add_input(
                [
                    "-f",
                    "lavfi",
                    "-i",
                    f"color=c={base}:s={self.width}x{self.height}:r={fps:.6f}:d={duration:.6f}",
                ]
            )
            source = f"[{index}:v:0]"
        else:
            index = self.clip_input(clip)
            source = f"[{index}:v:0]"
            if clip.kind == CLIP_IMAGE:
                steps.append(f"loop=loop=-1:size=1:start=0,trim=duration={duration:.6f}")
            if clip.is_ramped:
                return self.ramped_stream(clip, duration)
            if clip.freeze:
                steps.append(f"trim=start=0:duration={1.0 / max(fps, 1.0):.6f}")
                steps.append("setpts=PTS-STARTPTS")
                steps.append(f"tpad=stop_mode=clone:stop_duration={duration:.6f}")
            elif clip.reversed:
                steps.append("reverse")
                steps.append(f"setpts=PTS/{clip.speed:.6f}")
            elif abs(clip.speed - 1.0) > EPSILON:
                steps.append(f"setpts=PTS/{clip.speed:.6f}")

        # Exact duration (tpad/clone keeps the last frame when the source is short).
        steps.append("setpts=PTS-STARTPTS")
        steps.append(f"tpad=stop_mode=clone:stop_duration={duration:.6f}")
        steps.append(f"trim=duration={duration:.6f}")
        # fps + a shared timebase keep xfade/concat inputs compatible.
        steps.append(f"fps={fps:.6f}")
        steps.append("settb=AVTB")
        return self.add_filter(f"{source}{','.join(steps)}", "src")

    def tonemap_steps(self) -> list[str]:
        """HDR (PQ or HLG) to SDR (Rec. 709), the same roll-off ffmpeg is built for."""
        return [
            "zscale=t=linear:npl=100",
            "format=gbrpf32le",
            "zscale=p=bt709",
            "tonemap=tonemap=hable:desat=0",
            "zscale=t=bt709:m=bt709:r=tv",
        ]

    def ramp_pieces(self, clip: Clip, duration: float) -> list[tuple[float, float, float, float]]:
        """Split a ramped clip into constant-speed pieces.

        Each entry is (timeline start, timeline length, source offset, source span),
        where the source offset is measured from the clip's source start.
        """
        count = min(max(int(round(duration * 8)), 4), 32)
        pieces: list[tuple[float, float, float, float]] = []
        for index in range(count):
            timeline_start = duration * index / count
            timeline_end = duration * (index + 1) / count
            source_start = clip.source_time(clip.start + timeline_start) - clip.source_start
            source_end = clip.source_time(clip.start + timeline_end) - clip.source_start
            pieces.append(
                (
                    timeline_start,
                    max(timeline_end - timeline_start, 1e-4),
                    max(source_start, 0.0),
                    max(source_end - source_start, 1e-4),
                )
            )
        return pieces

    def ramped_stream(self, clip: Clip, duration: float) -> str:
        """Speed ramp: play each piece at its own constant rate, then join them."""
        pieces = self.ramp_pieces(clip, duration)
        index = self.clip_input(clip)
        outputs = "".join(f"[vr{position}]" for position in range(len(pieces)))
        self.add_many(f"[{index}:v:0]split={len(pieces)}{outputs}")
        labels: list[str] = []
        for position, (_, timeline_span, offset, source_span) in enumerate(pieces):
            ratio = timeline_span / source_span
            labels.append(
                self.add_filter(
                    f"[vr{position}]trim=start={offset:.6f}:duration={source_span:.6f},"
                    f"setpts=(PTS-STARTPTS)*{ratio:.6f},format=rgba,"
                    f"fps={self.fps:.6f},settb=AVTB",
                    "rp",
                )
            )
        merged = self.add_filter(
            "".join(f"[{label}]" for label in labels) + f"concat=n={len(labels)}:v=1:a=0",
            "rc",
        )
        if clip.reversed:
            merged = self.add_filter(f"[{merged}]reverse", "rr")
        return self.add_filter(f"[{merged}]setpts=PTS-STARTPTS,settb=AVTB", "rs")

    def animated_picture(self, source: str, clip: Clip, duration: float) -> str:
        """Zoom/pan over the clip: the framing is sampled every frame-ish and joined."""
        frames = max(1, round(duration * self.fps))
        count = min(max(int(round(duration * 12)), 2), 24, frames)
        outputs = "".join(f"[tr{position}]" for position in range(count))
        self.add_many(f"[{source}]split={count}{outputs}")
        labels: list[str] = []
        for position in range(count):
            # 相邻动效片段共享同一个整数帧边界，避免按秒取整重复帧、后续贴纸累积延迟。
            first = round(frames * position / count)
            stop = round(frames * (position + 1) / count)
            frame = clip.transform.at((first + stop) / (2 * self.fps))
            piece = self.add_filter(
                f"[tr{position}]trim=start_frame={first}:end_frame={stop},"
                f"setpts=PTS-STARTPTS",
                "tp",
            )
            labels.append(self.move_stream(piece, frame))
        return self.add_filter(
            "".join(f"[{label}]" for label in labels)
            + f"concat=n={count}:v=1:a=0,settb=AVTB,setpts=N/({self.fps:.6f}*TB),fps={self.fps:.6f},trim=end_frame={frames}",
            "tc",
        )

    def fit_steps(self, upscale: bool = False, fill: bool = False) -> str:
        """Fit the picture inside the frame, centred, with transparent bars around it.

        Lanczos keeps enlargement crisp, and a light unsharp stands in for the Mac's
        MetalFX upscale when the source is smaller than the frame.
        """
        w, h = self.width, self.height
        if fill and getattr(self.project, "fill_canvas", False):
            # 交付成片的底层画面要满屏：放大到铺满画布，再居中裁掉多出来的边。
            # 只有底层（base）走这条，上层贴纸/花字仍然按原比例摆。
            steps = f"scale={w}:{h}:force_original_aspect_ratio=increase:flags=lanczos"
            if upscale:
                steps += ",unsharp=5:5:0.35:5:5:0.0"
            return f"{steps},crop={w}:{h},setsar=1"
        steps = f"scale={w}:{h}:force_original_aspect_ratio=decrease:flags=lanczos"
        if upscale:
            steps += ",unsharp=5:5:0.35:5:5:0.0"
        return f"{steps},pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color=black@0.0,setsar=1"

    def move_stream(self, picture: str, transform) -> str:
        """Scale and offset a canvas-sized picture, as Transform does (port of ClipTransform.at)."""
        scale = transform.scale * transform.zoom
        if (
            abs(scale - 1.0) < EPSILON
            and abs(transform.x) < EPSILON
            and abs(transform.y) < EPSILON
        ):
            return picture
        w, h = self.width, self.height
        target_w = max(2, int(round(w * scale)))
        target_h = max(2, int(round(h * scale)))
        if target_w <= w and target_h <= h:
            x = int(round((w - target_w) / 2 + transform.x * w))
            y = int(round((h - target_h) / 2 + transform.y * h))
            x = max(0, min(w - target_w, x))
            y = max(0, min(h - target_h, y))
            steps = (
                f"scale={target_w}:{target_h}:flags=bicubic,"
                f"pad={w}:{h}:{x}:{y}:color=black@0.0,setsar=1"
            )
        else:
            x = int(round((target_w - w) / 2 + transform.x * w))
            y = int(round((target_h - h) / 2 + transform.y * h))
            x = max(0, min(target_w - w, x))
            y = max(0, min(target_h - h, y))
            steps = (
                f"scale={target_w}:{target_h}:flags=bicubic,"
                f"crop={w}:{h}:{x}:{y},setsar=1"
            )
        return self.add_filter(f"[{picture}]{steps}", "mv")

    # -- added effects ------------------------------------------------------
    def key_stream(self, picture: str, clip: Clip) -> str:
        """Green (or blue) screen: the screen's colour taken out of the picture."""
        key = clip.active_key
        if key is None:
            return picture
        return self.add_filter(f"[{picture}]{effects.chroma_key_filter(key)}", "ck")

    def mask_stream(self, picture: str, clip: Clip) -> str:
        """The picture kept inside (or outside) its mask."""
        mask = clip.active_mask
        if mask is None:
            return picture
        path = effects.mask_image(mask, self.width, self.height)
        index = self.add_input(["-loop", "1", "-i", path])
        shape = self.add_filter(
            f"[{index}:v:0]format=gray,scale={self.width}:{self.height}:flags=bicubic,"
            f"fps={self.fps:.6f},settb=AVTB,setpts=PTS-STARTPTS",
            "mk",
        )
        if clip.active_key is None:
            return self.add_filter(f"[{picture}][{shape}]alphamerge", "ms")
        # Keyed and masked: the two alphas multiply, as on the Mac.
        left, right = self.label("mp"), self.label("ma")
        self.add_many(f"[{picture}]split=2[{left}][{right}]")
        alpha = self.add_filter(f"[{right}]alphaextract", "ma")
        shape = self.add_filter(f"[{alpha}][{shape}]blend=all_mode=multiply", "mm")
        return self.add_filter(f"[{left}][{shape}]alphamerge", "mb")

    def grain_stream(self, picture: str, grain) -> str:
        """Film grain: a new pattern every frame, with its alpha left as it was."""
        return self.alpha_safe(picture, f"noise={effects.grain_arguments(grain)}")

    def adjust_stream(self, picture: str, cube: str) -> str:
        """Hue/Saturation then Levels, as one colour table (as the Mac bakes them)."""
        return self.alpha_safe(
            picture, f"lut3d=file='{ffmpeg_escape_path(cube)}':interp=trilinear"
        )

    def alpha_safe(self, picture: str, chain: str) -> str:
        """Run `chain` on the colours and put the picture's own alpha back.

        Some FFmpeg filters (lut3d, noise) drop or noise the alpha of an RGBA frame.
        """
        left, right = self.label("as"), self.label("as")
        self.add_many(f"[{picture}]split=2[{left}][{right}]")
        alpha = self.add_filter(f"[{right}]alphaextract", "aa")
        coloured = self.add_filter(f"[{left}]{chain}", "af")
        return self.add_filter(f"[{coloured}][{alpha}]alphamerge", "ab")

    def shadow_stream(self, picture: str, shadow, duration: float) -> str:
        """The picture over its own soft shadow, the shape of what's showing of it."""
        sigma, offset_x, offset_y = effects.shadow_geometry(shadow, self.height)
        colour = shadow.color.lstrip("#")
        if len(colour) != 6:
            colour = "000000"
        index = self.add_input(
            [
                "-f",
                "lavfi",
                "-i",
                f"color=c=0x{colour}@{shadow.opacity:.4f}:s={self.width}x{self.height}"
                f":r={self.fps:.6f}:d={duration:.6f},format=rgba",
            ]
        )
        shown, blurred = self.label("sh"), self.label("sh")
        self.add_many(f"[{picture}]split=2[{shown}][{blurred}]")
        alpha = self.add_filter(f"[{blurred}]alphaextract,format=gray", "sa")
        if sigma > 0.4:
            alpha = self.add_filter(f"[{alpha}]gblur=sigma={sigma:.4f}:steps=2", "sb")
        shade = self.add_filter(f"[{index}:v:0][{alpha}]alphamerge,format=rgba", "sc")
        dx, dy = int(round(offset_x)), int(round(offset_y))
        if dx or dy:
            shade = self.add_filter(
                f"[{shade}]pad={self.width + abs(dx)}:{self.height + abs(dy)}"
                f":{max(0, -dx)}:{max(0, -dy)}:color=black@0.0,"
                f"crop={self.width}:{self.height}:{max(0, dx)}:{max(0, dy)}",
                "sd",
            )
        return self.add_filter(f"[{shade}][{shown}]overlay=format=auto:shortest=0", "se")

    def grade_steps(self, grade) -> list[str]:
        steps: list[str] = []
        if grade.is_neutral:
            return steps
        brightness = grade.exposure * 0.2
        if abs(brightness) > EPSILON:
            steps.append(f"eq=brightness={brightness:.4f}")
        if abs(grade.contrast - 1.0) > EPSILON or abs(grade.saturation - 1.0) > EPSILON:
            steps.append(
                f"eq=contrast={grade.contrast:.4f}:saturation={grade.saturation:.4f}"
            )
        if abs(grade.temperature) > EPSILON or abs(grade.tint) > EPSILON:
            red = grade.temperature * 0.3 + grade.tint * 0.1
            blue = -grade.temperature * 0.3 + grade.tint * 0.1
            green = -grade.tint * 0.2
            steps.append(
                f"colorbalance=rs={red:.4f}:gs={green:.4f}:bs={blue:.4f}"
                f":rm={red:.4f}:gm={green:.4f}:bm={blue:.4f}"
                f":rh={red:.4f}:gh={green:.4f}:bh={blue:.4f}"
            )
        if abs(grade.shadows) > EPSILON or abs(grade.highlights) > EPSILON:
            lift = grade.shadows * 0.15
            gain = 1.0 + grade.highlights * 0.2
            steps.append(f"curves=master='{lift:.4f}/{gain:.4f}'")
            steps[-1] = (
                f"curves=all='0/{max(0.0, lift):.4f} 0.5/0.5 1/{min(1.0, gain):.4f}'"
            )
        wheels = (
            ("s", grade.shadows_x, grade.shadows_y),
            ("m", grade.midtones_x, grade.midtones_y),
            ("h", grade.highlights_x, grade.highlights_y),
        )
        if any(abs(x) > EPSILON or abs(y) > EPSILON for _, x, y in wheels):
            parts = []
            for suffix, x, y in wheels:
                # Red/cyan on one axis, green/magenta on the other, as a wheel reads.
                parts.append(f"r{suffix}={x - y * 0.5:.4f}")
                parts.append(f"g{suffix}={y:.4f}")
                parts.append(f"b{suffix}={-x - y * 0.5:.4f}")
            steps.append("colorbalance=" + ":".join(parts))
        return steps

    def grade_lut(self, grade) -> str | None:
        """The grade's own .cube file, applied on its own so the picture's alpha survives."""
        if not grade.lut_path or not Path(grade.lut_path).is_file():
            return None
        return ffmpeg_escape_path(grade.lut_path)

    def text_steps(self, text) -> list[str]:
        font = font_file()
        size = max(10, int(round(self.height * text.size)))
        if getattr(text, "align", "center") == "left":
            x = f"w*{text.x:.4f}"
        else:
            x = f"w*{text.x:.4f}-text_w/2"
        y = f"h*{text.y:.4f}-text_h/2"
        parts = [
            f"text='{drawtext_escape(text.text)}'",
            f"fontsize={size}",
            f"fontcolor={text.color}",
            f"x={x}",
            f"y={y}",
        ]
        if font:
            parts.append(f"fontfile='{ffmpeg_escape_path(font)}'")
        if getattr(text, "outline", False):
            edge = getattr(text, "outline_color", "#000000")
            parts.append(f"borderw={max(2, size // 18)}:bordercolor={edge}")
        if text.box:
            box = getattr(text, "box_color", "#000000")
            alpha = float(getattr(text, "box_alpha", 0.5))
            parts.append(f"box=1:boxcolor={box}@{max(0.0, min(1.0, alpha)):.2f}:boxborderw=14")
        return [f"drawtext={':'.join(parts)}"]

    def audio_stream(self, clip: Clip, start: float, duration: float) -> str | None:
        """Build a positioned audio stream for one clip."""
        if not clip_contributes_audio(self.project, clip):
            return None
        asset = self.project.asset(clip.asset_id)
        if asset is None:
            return None
        if clip.kind in (CLIP_TEXT, CLIP_SOLID):
            return None
        if clip.is_ramped:
            source = self.ramped_audio(clip, duration)
        else:
            index = self.clip_input(clip)
            # 部分手机素材的音频包时间戳有偏移，按解码采样计时，避免尾音提前被裁掉。
            steps = ["asetpts=N/SR/TB"]
            if clip.reversed:
                steps.append("areverse")
            if clip.freeze:
                steps.append(f"apad=pad_dur={duration:.6f}")
            elif abs(clip.speed - 1.0) > EPSILON:
                steps.extend(self.tempo_steps(clip.speed))
            steps.append("apad")
            steps.append(f"atrim=duration={duration:.6f}")
            steps.append("asetpts=PTS-STARTPTS")
            source = self.add_filter(f"[{index}:a:0]{','.join(steps)}", "a")
        return self.finish_audio(source, clip, start, duration)

    @staticmethod
    def tempo_steps(factor: float) -> list[str]:
        """atempo only takes 0.5–2.0 per instance, so chain as many as needed."""
        steps: list[str] = []
        tempo = max(0.01, factor)
        while tempo > 2.0:
            steps.append("atempo=2.0")
            tempo /= 2.0
        while tempo < 0.5:
            steps.append("atempo=0.5")
            tempo /= 0.5
        steps.append(f"atempo={tempo:.6f}")
        return steps

    def ramped_audio(self, clip: Clip, duration: float) -> str:
        """Speed ramp audio: each piece retimed, then joined."""
        pieces = self.ramp_pieces(clip, duration)
        index = self.clip_input(clip)
        outputs = "".join(f"[ar{position}]" for position in range(len(pieces)))
        self.add_many(f"[{index}:a:0]asplit={len(pieces)}{outputs}")
        labels: list[str] = []
        for position, (_, timeline_span, offset, source_span) in enumerate(pieces):
            steps = [
                f"atrim=start={offset:.6f}:duration={source_span:.6f}",
                "asetpts=PTS-STARTPTS",
            ]
            steps.extend(self.tempo_steps(source_span / timeline_span))
            if clip.reversed:
                steps.append("areverse")
            labels.append(self.add_filter(f"[ar{position}]{','.join(steps)}", "ra"))
        merged = self.add_filter(
            "".join(f"[{label}]" for label in labels) + f"concat=n={len(labels)}:v=0:a=1",
            "rc",
        )
        return self.add_filter(
            f"[{merged}]apad,atrim=duration={duration:.6f},asetpts=PTS-STARTPTS", "rz"
        )

    def finish_audio(self, source: str, clip: Clip, start: float, duration: float) -> str:
        """Voice isolation, gain, equalizer, fades and the clip's position on the timeline."""
        steps: list[str] = []
        if clip.enhance == "denoise":
            steps.extend(["highpass=f=90", "afftdn=nf=-28"])
        elif clip.enhance == "voice":
            steps.extend(
                [
                    "highpass=f=85",
                    "anlmdn=s=7:p=0.002:r=0.002",
                    "acompressor=threshold=0.06:ratio=4:attack=5:release=150",
                    "volume=1.15",
                ]
            )
        gain = clip.gain_db
        if abs(gain) > EPSILON:
            steps.append(f"volume={gain:.3f}dB")
        eq = clip.eq
        if eq.is_active:
            if eq.highpass > EPSILON:
                steps.append(f"highpass=f={eq.highpass:.2f}")
            if abs(eq.bass) > EPSILON:
                steps.append(f"equalizer=f=100:width_type=o:width=2:g={eq.bass:.3f}")
            if abs(eq.mid) > EPSILON:
                steps.append(f"equalizer=f=1000:width_type=o:width=2:g={eq.mid:.3f}")
            if abs(eq.treble) > EPSILON:
                steps.append(f"equalizer=f=8000:width_type=o:width=2:g={eq.treble:.3f}")
        if clip.fade_in > EPSILON:
            curve = AFADE_CURVES.get(clip.fade_in_curve, "tri")
            steps.append(f"afade=t=in:st=0:d={clip.fade_in:.6f}:curve={curve}")
        if clip.fade_out > EPSILON:
            fade_start = max(0.0, duration - clip.fade_out)
            curve = AFADE_CURVES.get(clip.fade_out_curve, "tri")
            steps.append(
                f"afade=t=out:st={fade_start:.6f}:d={clip.fade_out:.6f}:curve={curve}"
            )
        if clip.enhance != "off" or eq.is_active:
            # Enhancement and the equalizer can lift peaks: a limiter at −1 dBFS keeps them
            # from clipping on the way out, as the Mac's AudioEnhancer does.
            steps.append("alimiter=limit=0.891:level=false")
        if start > EPSILON:
            steps.append(f"adelay={int(round(start * 1000))}|{int(round(start * 1000))}")
        if not steps:
            return source
        return self.add_filter(f"[{source}]{','.join(steps)}", "af")

    # -- track composition --------------------------------------------------
    def video_track_stream(self, layout: TrackLayout, total: float, base: bool) -> str | None:
        parts: list[str] = []
        for segment in layout.segments:
            if segment.clip is None:
                colour = "black" if base else "black@0.0"
                index = self.add_input(
                    [
                        "-f",
                        "lavfi",
                        "-i",
                        f"color=c={colour}:s={self.width}x{self.height}:r={self.fps:.6f}:d={segment.duration:.6f}",
                    ]
                )
                # 上层轨的空档必须真的透明：lavfi 的 black@0.0 出来是不透明的黑。
                alpha = "" if base else ",colorchannelmixer=aa=0.0"
                name = self.add_filter(
                    f"[{index}:v:0]format=rgba{alpha},setpts=PTS-STARTPTS,"
                    f"fps={self.fps:.6f},settb=AVTB",
                    "gap",
                )
            else:
                name = self.video_stream(segment.clip, segment.duration, fill=base)
            parts.append((name, segment.duration, segment.transition, segment.transition_kind))

        if not parts:
            return None
        current, length = parts[0][0], parts[0][1]
        for name, duration, transition, kind in parts[1:]:
            if transition > EPSILON and transition < length and transition < duration:
                offset = max(0.0, length - transition)
                ffmpeg_kind = {
                    "dissolve": "fade",
                    "dipToBlack": "fadeblack",
                    "wipe": "wipeleft",
                }.get(kind, "fade")
                merged = self.add_filter(
                    f"[{current}][{name}]xfade=transition={ffmpeg_kind}"
                    f":duration={transition:.6f}:offset={offset:.6f}",
                    "xf",
                )
                length = length + duration - transition
            else:
                merged = self.add_filter(
                    f"[{current}][{name}]concat=n=2:v=1:a=0", "cc"
                )
                length += duration
            current = merged
        if total > length + EPSILON:
            if base:
                current = self.add_filter(
                    f"[{current}]tpad=stop_mode=add:stop_duration={total - length:.6f}"
                    f":color=black",
                    "tp",
                )
            else:
                # 上层轨补到全长，用真正透明的黑，别把下面的画面盖住。
                index = self.add_input(
                    [
                        "-f",
                        "lavfi",
                        "-i",
                        f"color=c=black:s={self.width}x{self.height}:r={self.fps:.6f}"
                        f":d={total - length:.6f}",
                    ]
                )
                tail = self.add_filter(
                    f"[{index}:v:0]format=rgba,colorchannelmixer=aa=0.0,setpts=PTS-STARTPTS,"
                    f"fps={self.fps:.6f},settb=AVTB",
                    "gap",
                )
                current = self.add_filter(
                    f"[{current}][{tail}]concat=n=2:v=1:a=0", "cc"
                )
        return current

    def audio_track_stream(self, layout: TrackLayout, total: float) -> str | None:
        streams: list[str] = []
        for segment in layout.segments:
            if segment.clip is None:
                continue
            name = self.audio_stream(segment.clip, segment.start, segment.duration)
            if name:
                streams.append(name)
        if not streams:
            return None
        if len(streams) == 1:
            merged = self.add_filter(
                f"[{streams[0]}]apad=whole_dur={total:.6f},atrim=duration={total:.6f}", "am"
            )
        else:
            inputs = "".join(f"[{name}]" for name in streams)
            merged = self.add_filter(
                f"{inputs}amix=inputs={len(streams)}:normalize=0:dropout_transition=0"
                f":duration=longest,apad=whole_dur={total:.6f},atrim=duration={total:.6f}",
                "am",
            )
        gain = layout.track.gain_db
        if abs(gain) > EPSILON:
            merged = self.add_filter(f"[{merged}]volume={gain:.3f}dB", "tg")
        return merged

    # -- composites ---------------------------------------------------------
    def black_background(self, picture: str, total: float) -> str:
        """Put what's transparent on black: a masked or eased-out clip has nothing under it."""
        black = self.label("bg")
        self.add_many(
            f"color=c=black:s={self.width}x{self.height}:r={self.fps:.6f}:d={total:.6f},"
            f"format=rgba[{black}]"
        )
        return self.add_filter(
            f"[{black}][{picture}]overlay=eof_action=pass:format=auto:shortest=0", "bb"
        )

    def composite(self, base: str, overlay: str, layout: TrackLayout, total: float) -> str:
        """Put one track's picture over another, blending where its clips ask for it."""
        spans: list[tuple[float, float, str, float]] = []
        cursor = 0.0
        for segment in layout.segments:
            start = min(max(cursor, segment.start), total)
            if start > cursor + EPSILON:
                spans.append((cursor, start, "normal", 100.0))
            end = min(total, max(start, segment.end))
            mode, opacity = "normal", 100.0
            blend = segment.clip.active_blend if segment.clip is not None else None
            if blend is not None:
                mode, opacity = blend.mode, blend.opacity
            spans.append((start, end, mode, opacity))
            cursor = end
        if total > cursor + EPSILON or not spans:
            spans.append((cursor, total, "normal", 100.0))
        spans = [span for span in spans if span[1] - span[0] > EPSILON]
        if not spans:
            return base
        if all(mode == "normal" and opacity >= 99.999 for _, _, mode, opacity in spans):
            return self.add_filter(
                f"[{base}][{overlay}]overlay=eof_action=pass:format=auto:shortest=0", "ov"
            )
        count = len(spans)
        base_parts = [self.label("bs") for _ in spans]
        over_parts = [self.label("os") for _ in spans]
        self.add_many(f"[{base}]split={count}" + "".join(f"[{part}]" for part in base_parts))
        self.add_many(f"[{overlay}]split={count}" + "".join(f"[{part}]" for part in over_parts))
        pieces: list[str] = []
        for (start, end, mode, opacity), base_part, over_part in zip(spans, base_parts, over_parts):
            first = int(round(start * self.fps))
            last = max(first + 1, int(round(end * self.fps)))
            base_piece = self.add_filter(
                f"[{base_part}]trim=start_frame={first}:end_frame={last},setpts=PTS-STARTPTS",
                "bt",
            )
            over_piece = self.add_filter(
                f"[{over_part}]trim=start_frame={first}:end_frame={last},setpts=PTS-STARTPTS",
                "ot",
            )
            pieces.append(self.blend_piece(base_piece, over_piece, mode, opacity))
        return self.add_filter(
            "".join(f"[{piece}]" for piece in pieces) + f"concat=n={count}:v=1:a=0", "bc"
        )

    def blend_piece(self, base: str, top: str, mode: str, opacity: float) -> str:
        """One stretch of a track over the one under it, with its blend mode and opacity."""
        amount = max(0.0, min(100.0, opacity))
        if mode == "normal":
            if amount >= 99.999:
                return self.add_filter(f"[{base}][{top}]overlay=format=auto:shortest=0", "bn")
            faded = self.add_filter(f"[{top}]colorchannelmixer=aa={amount / 100.0:.4f}", "bo")
            return self.add_filter(f"[{base}][{faded}]overlay=format=auto:shortest=0", "bn")
        chain = effects.blend_filter(mode, amount)
        if chain is None:
            return self.add_filter(f"[{base}][{top}]overlay=format=auto:shortest=0", "bn")
        plain, masked = self.label("bl"), self.label("bl")
        self.add_many(f"[{top}]split=2[{plain}][{masked}]")
        coverage = self.add_filter(f"[{masked}]alphaextract", "bv")
        blended = self.add_filter(f"[{plain}][{base}]{chain}", "bb")
        blended = self.add_filter(f"[{blended}][{coverage}]alphamerge", "bm")
        return self.add_filter(f"[{base}][{blended}]overlay=format=auto:shortest=0", "bz")


HW_ENCODERS = {
    ("h264", "nvidia"): "h264_nvenc",
    ("hevc", "nvidia"): "hevc_nvenc",
    ("h264", "amd"): "h264_amf",
    ("hevc", "amd"): "hevc_amf",
    ("h264", "intel"): "h264_qsv",
    ("hevc", "intel"): "hevc_qsv",
}

_HW_FAMILY: list[str | None] = []


def _rate_bits(text: str) -> float:
    """把 "8.3M" / "850k" 这类写法换成 bit/s。"""
    value = str(text).strip().upper()
    try:
        if value.endswith("M"):
            return float(value[:-1]) * 1_000_000
        if value.endswith("K"):
            return float(value[:-1]) * 1_000
        return float(value)
    except ValueError:
        return 0.0


def _hw_arguments(encoder: str, quality: int, target: str | None = None, cap: str | None = None) -> list[str]:
    """各个硬件编码器自己的质量参数（和 x264 的 crf 不是同一套刻度）。

    给了 target（定码率）就走 VBR 目标码率，硬件的 CQ 模式压不准码率。
    cap 是码率上限，给了就按它卡住，避免实际码率越界。
    """
    if target:
        rate = _rate_bits(target)
        if rate > 0:
            limit = cap or str(int(rate * 1.04))
            buffer = str(int(rate * 2))
            if encoder.endswith("_nvenc"):
                return ["-preset", "p5", "-rc", "vbr", "-b:v", target,
                        "-maxrate", limit, "-bufsize", buffer]
            if encoder.endswith("_amf"):
                return ["-quality", "balanced", "-rc", "vbr", "-b:v", target,
                        "-maxrate", limit]
            if encoder.endswith("_qsv"):
                return ["-b:v", target, "-maxrate", limit, "-look_ahead", "1"]
    if encoder.endswith("_nvenc"):
        return ["-preset", "p5", "-rc", "vbr", "-cq", str(quality), "-b:v", "0"]
    if encoder.endswith("_amf"):
        return ["-quality", "balanced", "-rc", "cqp", "-qp_i", str(quality + 2),
                "-qp_p", str(quality + 2)]
    if encoder.endswith("_qsv"):
        return ["-global_quality", str(quality), "-look_ahead", "0"]
    return []


def _encoder_works(ffmpeg: str, encoder: str) -> bool:
    """真编一帧：驱动不在、显卡不支持时 -encoders 里照样列着这个名字。"""
    argv = [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin",
        "-f", "lavfi", "-i", "color=c=black:s=256x256:d=0.2", "-r", "30",
        "-c:v", encoder,
    ]
    argv.extend(_hw_arguments(encoder, 23))
    argv.extend(["-f", "null", "-"])
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        finished = subprocess.run(argv, capture_output=True, text=True,
                                  creationflags=flags, timeout=40)
    except (OSError, subprocess.SubprocessError):
        return False
    return finished.returncode == 0


def hardware_family(ffmpeg: str | None = None) -> str | None:
    """这台机器上真能用的硬件编码器家族（nvidia / amd / intel），没有返回 None。"""
    if _HW_FAMILY:
        return _HW_FAMILY[0]
    binary = ffmpeg or find_binary("ffmpeg")
    family: str | None = None
    if binary:
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        try:
            listing = subprocess.run(
                [binary, "-hide_banner", "-encoders"],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                creationflags=flags, timeout=40,
            ).stdout
        except (OSError, subprocess.SubprocessError):
            listing = ""
        for name in ("nvidia", "amd", "intel"):
            encoder = HW_ENCODERS[("h264", name)]
            if encoder in listing and _encoder_works(binary, encoder):
                family = name
                break
    _HW_FAMILY.append(family)
    return family


def forget_hardware() -> None:
    """硬件编码这次失败了：清掉缓存，后面的导出都走 CPU。"""
    _HW_FAMILY.clear()


def video_encoder(settings, hdr: bool = False) -> tuple[str, list[str]]:
    """这一条命令用哪个视频编码器：能用硬件就用，也可以只用 CPU。"""
    codec = "hevc" if (settings.codec == "hevc" or hdr) else "h264"
    mode = getattr(settings, "acceleration", "auto")
    target = getattr(settings, "video_bitrate", None)
    cap = getattr(settings, "max_bitrate", None)
    if mode != "cpu":
        family = hardware_family()
        if family is not None:
            encoder = HW_ENCODERS[(codec, family)]
            quality = settings.crf + (4 if settings.quality == "web" else 0)
            return encoder, _hw_arguments(encoder, quality, target, cap)
    fallback = "libx265" if codec == "hevc" else "libx264"
    if target:
        return fallback, ["-preset", settings.preset, "-b:v", target]
    return fallback, ["-preset", settings.preset, "-crf", str(settings.crf)]


@dataclass
class RenderPlan:
    argv: list[str]
    has_audio: bool
    duration: float
    width: int
    height: int
    fps: float
    audio_only: bool = False
    temp_files: list[Path] = field(default_factory=list)


def build_render_command(
    project: Project,
    output: str | Path,
    settings,
    ffmpeg: str | None = None,
    still: bool = False,
) -> RenderPlan:
    """Translate the project into an FFmpeg command.

    `settings` is an ExportSettings instance (see export.py) and controls size,
    codec, bitrate, audio inclusion and loudness normalisation. `still` writes a
    single JPEG instead (the frame at the in point, used by get_frame).
    """
    project.validate()
    total = rendered_duration(project)
    if total <= EPSILON:
        raise RenderError("时间线为空，无法导出。")

    width, height = canvas_size(project, settings)
    fps = project.fps if project.fps > 1 else 30.0
    graph = _Graph(project, width, height, fps)

    video_layouts = [resolve_track(project, track) for track in project.video_tracks()]
    video_layouts = [layout for layout in video_layouts if layout.segments and not layout.track.hidden]
    audio_layouts = [
        resolve_track(project, track)
        for track in project.video_tracks()
        if not track.hidden and not track.muted
    ]
    audio_layouts += [resolve_track(project, track) for track in audible_tracks(project)]
    audio_layouts = [layout for layout in audio_layouts if layout.segments]

    video_out: str | None = None
    if settings.format == "wav":
        video_layouts = []
    if video_layouts:
        # Tracks are listed top first (as the timeline shows them), so the last one is the bottom layer.
        base = graph.video_track_stream(video_layouts[-1], total, base=True)
        video_out = base
        for layout in reversed(video_layouts[:-1]):
            overlay = graph.video_track_stream(layout, total, base=False)
            if overlay is None:
                continue
            video_out = graph.composite(video_out, overlay, layout, total)
        video_out = graph.black_background(video_out, total)

    voice_streams: list[str] = []
    music_streams: list[str] = []
    for layout in audio_layouts if not still else []:
        stream = graph.audio_track_stream(layout, total)
        if stream:
            if _layout_is_music(project, layout):
                music_streams.append(stream)
            else:
                voice_streams.append(stream)

    has_audio = bool(voice_streams or music_streams) and settings.include_audio
    audio_out: str | None = None
    if has_audio:
        voice = _mix_streams(graph, voice_streams)
        music = _mix_streams(graph, music_streams)
        if voice is not None and music is not None and getattr(settings, "duck_music", True):
            # 有人说话时把配乐压下去（侧链压缩），说完再抬起来。
            key, kept = graph.label("vk"), graph.label("vk")
            graph.add_many(f"[{voice}]asplit=2[{key}][{kept}]")
            ducked = graph.add_filter(
                f"[{music}][{key}]sidechaincompress="
                "threshold=0.04:ratio=8:attack=20:release=420:makeup=1",
                "dk",
            )
            audio_out = graph.add_filter(
                f"[{kept}][{ducked}]amix=inputs=2:normalize=0:dropout_transition=0"
                ":duration=longest",
                "mix",
            )
        else:
            parts = [stream for stream in (voice, music) if stream is not None]
            audio_out = _mix_streams(graph, parts, name="mix")
        if settings.loudness is not None:
            # 真峰压在 −1.5 dBTP：验收线是 ≤ −1 dBFS，留出 AAC 编码回弹的余量。
            audio_out = graph.add_filter(
                f"[{audio_out}]loudnorm=I={settings.loudness}:TP=-1.5:LRA=11", "ln"
            )

    range_start = 0.0
    if getattr(settings, "range_only", False) and project.in_point is not None and project.out_point is not None:
        start = max(0.0, min(project.in_point, project.out_point))
        end = max(project.in_point, project.out_point)
        if end - start > EPSILON:
            span = end - start
            if video_out is not None:
                video_out = graph.add_filter(
                    f"[{video_out}]trim=start={start:.6f}:duration={span:.6f},setpts=PTS-STARTPTS",
                    "rv",
                )
            if audio_out is not None:
                audio_out = graph.add_filter(
                    f"[{audio_out}]atrim=start={start:.6f}:duration={span:.6f},asetpts=PTS-STARTPTS",
                    "ra",
                )
            total = span
            range_start = start

    temp_files: list[Path] = []
    if (
        video_out is not None
        and getattr(settings, "include_captions", True)
        and project.captions
        and not project.captions_hidden
    ):
        from .export import write_ass

        handle = tempfile.NamedTemporaryFile(suffix=".ass", delete=False)
        handle.close()
        subtitle = write_ass(
            project.captions,
            project.caption_style,
            width,
            height,
            Path(handle.name),
            offset=range_start,
        )
        temp_files.append(subtitle)
        fonts_dir = Path(__file__).resolve().parent.parent / "assets" / "library" / "fonts"
        extra = (
            f":fontsdir='{ffmpeg_escape_path(str(fonts_dir))}'" if fonts_dir.is_dir() else ""
        )
        video_out = graph.add_filter(
            f"[{video_out}]ass=filename='{ffmpeg_escape_path(str(subtitle))}'{extra}", "cap"
        )

    if graph.hdr_output and not still and settings.format != "wav" and video_out is not None:
        # SDR pictures sit at HLG's standard white (75%), as on the Mac; the file is 10-bit HLG.
        video_out = graph.add_filter(
            f"[{video_out}]format=yuv444p10le,"
            "zscale=matrixin=bt709:transferin=bt709:primariesin=bt709:rangein=tv:"
            "matrix=bt2020nc:transfer=arib-std-b67:primaries=bt2020:range=tv,"
            "format=yuv420p10le",
            "hdr",
        )

    if settings.format == "wav":
        if audio_out is None:
            raise RenderError("时间线没有可导出的音频。")
    elif video_out is None:
        raise RenderError("时间线没有可导出的画面。")

    executable = ffmpeg or require_binary("ffmpeg")
    argv: list[str] = [executable, "-hide_banner", "-loglevel", "error", "-nostdin", "-y"]
    for args in graph.inputs:
        argv.extend(args)
    graph_text = ";".join(graph.filters)
    if len(graph_text) > 6000:
        # 5 分钟、上百个片段时，滤镜图会超过 Windows 命令行长度上限，
        # 改用文件传（ffmpeg 的 -/filter_complex 写法）。
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".txt", delete=False, encoding="utf-8", newline="\n"
        )
        handle.write(graph_text)
        handle.close()
        temp_files.append(Path(handle.name))
        argv.extend(["-/filter_complex", str(Path(handle.name))])
    else:
        argv.extend(["-filter_complex", graph_text])

    if settings.format == "wav":
        argv.extend(["-map", f"[{audio_out}]", "-c:a", "pcm_s16le", "-ar", "48000", "-ac", "2"])
    elif still:
        argv.extend(["-map", f"[{video_out}]", "-frames:v", "1", "-q:v", "3", "-an"])
    else:
        argv.extend(["-map", f"[{video_out}]"])
        if audio_out:
            argv.extend(["-map", f"[{audio_out}]"])
        encoder, encoder_args = video_encoder(settings, graph.hdr_output)
        argv.extend(["-c:v", encoder, *encoder_args])
        argv.extend(
            [
                "-pix_fmt",
                "yuv420p10le" if graph.hdr_output else "yuv420p",
                "-r",
                f"{fps:.6f}",
            ]
        )
        if graph.hdr_output:
            argv.extend(
                [
                    "-color_primaries",
                    "bt2020",
                    "-color_trc",
                    "arib-std-b67",
                    "-colorspace",
                    "bt2020nc",
                    "-tag:v",
                    "hvc1",
                ]
            )
        else:
            argv.extend(
                ["-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709"]
            )
        if settings.video_bitrate:
            rate = _rate_bits(settings.video_bitrate)
            if settings.max_bitrate:
                argv.extend(["-maxrate", settings.max_bitrate, "-bufsize", settings.max_bitrate])
            elif rate > 0:
                argv.extend(["-maxrate", str(int(rate * 1.04)), "-bufsize", str(int(rate * 2))])
        elif settings.max_bitrate:
            argv.extend(["-maxrate", settings.max_bitrate, "-bufsize", settings.max_bitrate])
        if audio_out:
            rate = int(getattr(settings, "audio_rate", 48000) or 48000)
            argv.extend(["-c:a", "aac", "-b:a", settings.audio_bitrate, "-ar", str(rate)])
        else:
            argv.extend(["-an"])
        argv.extend(["-movflags", "+faststart"])

    argv.extend(["-t", f"{total:.6f}", "-progress", "pipe:1", "-nostats", str(output)])
    return RenderPlan(
        argv=argv,
        has_audio=bool(audio_out),
        duration=total,
        width=width,
        height=height,
        fps=fps,
        audio_only=settings.format == "wav",
        temp_files=temp_files,
    )


def canvas_size(project: Project, settings) -> tuple[int, int]:
    """Port of renderSize: preset height with the project aspect ratio.

    竖屏项目把预设当短边（1080p = 1080×1920），否则竖屏素材会被导出成 608 宽。
    """
    target_height = getattr(settings, "height", 0) or project.height
    aspect = project.width / project.height if project.height else 16 / 9
    if aspect < 1:
        width = int(target_height)
        height = int(round(width / aspect))
    else:
        height = int(target_height)
        width = int(round(height * aspect))
    if width % 2:
        width += 1
    if height % 2:
        height += 1
    return max(2, width), max(2, height)
