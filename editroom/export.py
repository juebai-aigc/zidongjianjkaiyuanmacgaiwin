"""Export pipeline: settings, FCPXML writer and the FFmpeg process runner.

Port of Editroom/Engine/Exporter.swift and FCPXMLExporter.swift.
"""

from __future__ import annotations

import copy
import json
import os
import re
import subprocess
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from . import render
from .model import (
    CLIP_AUDIO,
    CLIP_IMAGE,
    CLIP_SOLID,
    CLIP_TEXT,
    CLIP_VIDEO,
    CaptionBlock,
    Project,
)

LOUDNESS_TARGETS = {"none": None, "web": -14.0, "podcast": -16.0, "broadcast": -23.0}

VIDEO_HEIGHTS = (2160, 1440, 1080, 720, 480)
ASPECT_PRESETS = {
    "原始比例": None,
    "16:9 横屏": (16, 9),
    "9:16 竖屏": (9, 16),
    "1:1 方形": (1, 1),
    "4:5 竖版": (4, 5),
    "21:9 宽银幕": (21, 9),
}


@dataclass
class ExportSettings:
    format: str = "mp4"  # mp4 | wav | fcpxml
    codec: str = "h264"  # h264 | hevc
    quality: str = "high"  # high | web
    height: int = 1080
    include_audio: bool = True
    include_captions: bool = True
    loudness: float | None = -14.0
    range_only: bool = False
    preset: str = "medium"
    audio_bitrate: str = "192k"
    max_bitrate: str | None = "20M"
    video_bitrate: str | None = None  # 定码率（交付标准要求 8M 档时用），给了就压过 CRF
    duck_music: bool = True  # 有人说话时把背景音乐压下去
    chunk_seconds: float = 0.0  # >0 时按这个长度分段渲染再拼接（长片省内存）
    acceleration: str = "auto"  # auto：GPU 优先，失败自动回退 CPU；cpu：只用 CPU；gpu：只用硬件
    jobs: int = 0  # 分段并行个数：0 = 自动（GPU 可用时多路并行，GPU 编码 + CPU 滤镜同时跑）
    audio_rate: int = 48000

    @property
    def crf(self) -> int:
        if self.codec == "hevc":
            return 22 if self.quality == "high" else 26
        return 18 if self.quality == "high" else 23

    @property
    def extension(self) -> str:
        return {"mp4": ".mp4", "wav": ".wav", "fcpxml": ".fcpxml"}[self.format]


@dataclass
class ExportResult:
    output: Path
    duration: float
    audio: bool


def slice_project(project: Project, start: float, end: float) -> Project:
    """切出 [start, end) 这一段的工程副本，片段位移、裁掉首尾的淡入淡出。"""
    clone = copy.deepcopy(project)
    clone.in_point = None
    clone.out_point = None
    clone.captions = [
        CaptionBlock(start=block.start - start, end=block.end - start, text=block.text)
        for block in project.captions
        if block.end > start and block.start < end
    ]
    floor = 1.0 / max(project.fps, 1.0)
    clips = []
    for clip in clone.clips:
        overlap_start = max(start, clip.start)
        overlap_end = min(end, clip.end)
        if overlap_end - overlap_start < floor:
            continue
        offset = overlap_start - clip.start
        if offset > 1e-6:
            clip.source_start = clip.source_start + offset * clip.speed
            clip.fade_in = 0.0
            clip.transition_in = None
        if overlap_end < clip.end - 1e-6:
            clip.fade_out = 0.0
        clip.start = overlap_start - start
        clip.duration = overlap_end - overlap_start
        clips.append(clip)
    clone.clips = clips
    return clone


def _concat_parts(
    parts: list[Path], destination: Path, settings: ExportSettings, has_audio: bool
) -> None:
    """分段无损拼接；音频在拼接时统一做一次响度归一，段与段之间不会忽大忽小。"""
    listing = parts[0].parent / "parts.txt"
    listing.write_text(
        "\n".join(f"file '{part.as_posix()}'" for part in parts) + "\n", encoding="utf-8"
    )
    argv = [
        render.require_binary("ffmpeg"),
        "-hide_banner",
        "-loglevel",
        "error",
        "-nostdin",
        "-y",
        "-f",
        "concat",
        "-safe",
        "0",
        "-i",
        str(listing),
        "-c:v",
        "copy",
    ]
    if has_audio:
        rate = int(getattr(settings, "audio_rate", 48000) or 48000)
        argv.extend(["-c:a", "aac", "-b:a", settings.audio_bitrate, "-ar", str(rate)])
        if settings.loudness is not None:
            argv.extend(["-af", f"loudnorm=I={settings.loudness}:TP=-1.5:LRA=11"])
    else:
        argv.append("-an")
    argv.extend(["-movflags", "+faststart", str(destination)])
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    finished = subprocess.run(argv, capture_output=True, text=True, creationflags=flags)
    _remove_partial(listing)
    if finished.returncode != 0:
        raise render.RenderError(finished.stderr.strip() or "拼接失败")


def auto_jobs(settings: ExportSettings) -> int:
    """自动并行段数：硬件编码可用时让 GPU 编码和 CPU 滤镜同时在跑。"""
    requested = int(getattr(settings, "jobs", 0) or 0)
    if requested > 0:
        return requested
    if getattr(settings, "acceleration", "auto") == "cpu":
        return 1
    if render.hardware_family() is None:
        return 1
    return min(4, max(2, (os.cpu_count() or 4) // 2))


def export_in_chunks(
    project: Project,
    output: str | Path,
    settings: ExportSettings,
    chunk_seconds: float,
    on_progress: Callable[[float], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
    jobs: int | None = None,
) -> ExportResult:
    """分段渲染再拼接：每段滤镜图小、内存可控；多段并行时 GPU 与 CPU 同时出力。"""
    total = render.rendered_duration(project)
    destination = Path(output)
    folder = Path(tempfile.mkdtemp(prefix="editroom-chunks-"))
    options = copy.copy(settings)
    options.chunk_seconds = 0.0
    options.loudness = None  # 拼接时统一归一
    spans: list[tuple[float, float]] = []
    start = 0.0
    while start < total - 0.01:
        end = min(total, start + chunk_seconds)
        spans.append((start, end))
        start = end
    if not spans:
        raise render.RenderError("时间线为空，无法导出。")
    parts = [folder / f"part_{index:03d}.mp4" for index in range(len(spans))]
    progress = [0.0] * len(spans)
    lock = threading.Lock()
    has_audio = [False] * len(spans)

    def report(index: int, value: float) -> None:
        with lock:
            progress[index] = min(1.0, max(0.0, value))
            share = sum(progress) / len(progress)
        if on_progress:
            on_progress(min(0.98, share))

    def render_part(index: int) -> None:
        if should_cancel and should_cancel():
            raise render.RenderError("导出已取消。")
        begin, finish = spans[index]
        piece = slice_project(project, begin, finish)
        result = export_media(
            piece,
            parts[index],
            options,
            on_progress=lambda value, index=index: report(index, value),
            should_cancel=should_cancel,
        )
        has_audio[index] = bool(result.audio)

    workers = jobs if jobs and jobs > 0 else auto_jobs(settings)
    try:
        if workers > 1:
            with ThreadPoolExecutor(max_workers=min(workers, len(spans))) as pool:
                for future in [pool.submit(render_part, index) for index in range(len(spans))]:
                    future.result()
        else:
            for index in range(len(spans)):
                render_part(index)
        _concat_parts(parts, destination, settings, all(has_audio))
        if on_progress:
            on_progress(1.0)
        return ExportResult(destination, total, all(has_audio))
    finally:
        for part in parts:
            _remove_partial(part)
        try:
            folder.rmdir()
        except OSError:
            pass


def export_media(
    project: Project,
    output: str | Path,
    settings: ExportSettings,
    on_progress: Callable[[float], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> ExportResult:
    """Render the project to disk, reporting 0..1 progress.

    默认 GPU 优先：硬件编码失败（驱动被占用、显卡不支持这种参数）时，自动改用 CPU 再导一次，
    用户不会因为选了加速就导不出来。
    """
    try:
        return _export_media(project, output, settings, on_progress, should_cancel)
    except render.RenderError:
        if getattr(settings, "acceleration", "cpu") == "cpu":
            raise
        if should_cancel is not None and should_cancel():
            raise
        render.forget_hardware()
        fallback = copy.copy(settings)
        fallback.acceleration = "cpu"
        return _export_media(project, output, fallback, on_progress, should_cancel)


def _export_media(
    project: Project,
    output: str | Path,
    settings: ExportSettings,
    on_progress: Callable[[float], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> ExportResult:
    destination = Path(output)
    if settings.format == "fcpxml":
        write_fcpxml(project, destination)
        if on_progress:
            on_progress(1.0)
        return ExportResult(destination, project.duration, False)
    if settings.format == "mp4" and settings.chunk_seconds > 0:
        span = render.rendered_duration(project)
        if span > settings.chunk_seconds * 1.6:
            return export_in_chunks(
                project,
                destination,
                settings,
                settings.chunk_seconds,
                on_progress=on_progress,
                should_cancel=should_cancel,
                jobs=auto_jobs(settings),
            )

    plan = render.build_render_command(project, destination, settings)
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        with tempfile.TemporaryFile("w+", encoding="utf-8", errors="replace") as errors:
            process = subprocess.Popen(
                plan.argv,
                stdout=subprocess.PIPE,
                stderr=errors,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=flags,
            )
            assert process.stdout is not None
            try:
                for line in process.stdout:
                    if should_cancel and should_cancel():
                        process.kill()
                        break
                    key, _, value = line.strip().partition("=")
                    if key in ("out_time_us", "out_time_ms") and plan.duration > 0:
                        try:
                            seconds = int(value) / 1_000_000
                        except ValueError:
                            continue
                        if on_progress:
                            on_progress(min(0.99, seconds / plan.duration))
                process.wait(timeout=30)
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait(timeout=10)
                process.stdout.close()
            errors.seek(0)
            detail = errors.read().strip()
            returncode = process.returncode
    finally:
        for temporary in plan.temp_files:
            _remove_partial(Path(temporary))

    if returncode != 0:
        _remove_partial(destination)
        raise render.RenderError(detail or f"FFmpeg 退出码 {returncode}")

    if on_progress:
        on_progress(1.0)
    return ExportResult(destination, plan.duration, plan.has_audio)


def _remove_partial(path: Path) -> None:
    try:
        if path.is_file():
            path.unlink()
    except OSError:
        pass


def _ass_colour(value: str) -> str:
    """#RRGGBB → ASS's &HAABBGGRR."""
    text = (value or "#FFFFFF").lstrip("#")
    if len(text) != 6:
        text = "FFFFFF"
    return f"&H00{text[4:6]}{text[2:4]}{text[0:2]}"


def _ass_time(seconds: float) -> str:
    seconds = max(0.0, seconds)
    hours = int(seconds // 3600)
    minutes = int((seconds - hours * 3600) // 60)
    return f"{hours:d}:{minutes:02d}:{seconds - hours * 3600 - minutes * 60:05.2f}"


def _ass_text(text: str) -> str:
    return text.replace("\\", "/").replace("{", "(").replace("}", ")").replace("\n", r"\N")


_UNIT = r"(?:人餐|个人|块钱|元|块|折|公斤|斤|两|人|秒|分钟|个|份|串|碗|盘|厘米|种|款|道菜|桌|杯|瓶|间|位|小时)"
_CN_AMOUNT = r"[一二两三四五六七八九十百千万零]+"
# 79块9 / 58元5 这种口头价格、4~6人餐 这种区间，都要连着一块标
_HIGHLIGHT = re.compile(
    rf"\d+(?:\.\d+)?\s*[块元]\s*\d+"  # 79块9
    rf"|\d+(?:\.\d+)?\s*[~～\-—到至]\s*\d+(?:\.\d+)?\s*{_UNIT}?"  # 4~6人餐
    rf"|\d+(?:\.\d+)?\s*{_UNIT}?"
    rf"|(?<![第这那一二两三四五六七八九十百千万零]){_CN_AMOUNT}(?:[~～\-—到至]{_CN_AMOUNT})?{_UNIT}"  # 三种、四个人、两到三人餐，不单标「一」
)


def _highlight_pattern(words) -> re.Pattern[str]:
    """数字（含 4~6人餐 这种区间）加上口播里的关键词。"""
    if not words:
        return _HIGHLIGHT
    alternation = "|".join(re.escape(word) for word in sorted(words, key=len, reverse=True))
    return re.compile(rf"{_HIGHLIGHT.pattern}|{alternation}")


def _ass_highlight(text: str, highlight: str, primary: str, words=None) -> str:
    """把数字（价格、份量）和关键词换成强调色，和样例字幕里的黄字一样。"""
    if not highlight:
        return text
    found = list(_highlight_pattern(words).finditer(text))
    if words:
        numbers = [match for match in found if _HIGHLIGHT.fullmatch(match.group(0))]
        extras = [match for match in found if not _HIGHLIGHT.fullmatch(match.group(0))][:2]
        found = sorted(numbers + extras, key=lambda match: match.start())
        if sum(len(match.group(0)) for match in found) > len(text) * 0.7:
            found = numbers  # 大半句都标黄就没重点了，只留数字
    mark = "{\\c" + highlight + "&}"  # &H00BBGGRR → {\c&H00BBGGRR&}
    back = "{\\c" + primary + "&}"
    out: list[str] = []
    cursor = 0
    for match in found:
        out.append(text[cursor : match.start()])
        out.append(f"{mark}{match.group(0)}{back}")
        cursor = match.end()
    out.append(text[cursor:])
    return "".join(out)


def write_ass(
    blocks,
    style,
    width: int,
    height: int,
    path: str | Path,
    offset: float = 0.0,
) -> Path:
    """Burn-in subtitles for FFmpeg's `ass` filter (port of CaptionStyle rendering).

    整片一个字体、一个颜色：白字 + 一种彩色描边，只有重点词换成重点色，不用底色块。
    """
    destination = Path(path)
    size = max(12, int(round(style.size * height)))
    bold = -1 if getattr(style, "bold", True) else 0
    outline = 2.4 if getattr(style, "outline", True) else 0.0
    shadow = 2.0 if outline else 0.0  # 不带底色块，用一点投影把白字从亮背景上托起来
    font = str(getattr(style, "font", "") or "Microsoft YaHei")
    edge = str(getattr(style, "outline_color", "#141414") or "#141414")
    mark = str(getattr(style, "highlight_color", "#FFD640") or "#FFD640")
    header = [
        "[Script Info]",
        "ScriptType: v4.00+",
        f"PlayResX: {max(2, int(width))}",
        f"PlayResY: {max(2, int(height))}",
        "WrapStyle: 2",
        "ScaledBorderAndShadow: yes",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
        "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
        "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: Default,{font},{size},{_ass_colour(style.color)},"
        f"{_ass_colour(mark)},{_ass_colour(edge)},"
        f"&H78000000,{bold},0,0,0,100,100,0,0,1,{outline:.1f},{shadow:.1f},"
        "5,0,0,0,1",
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    position_x = int(round(getattr(style, "x", 0.5) * width))
    position_y = int(round(getattr(style, "y", 0.78) * height))
    primary = _ass_colour(style.color)
    highlight = _ass_colour(mark)
    lines = list(header)
    for block in blocks:
        start = block.start - offset
        end = block.end - offset
        if end <= 0 or not block.text.strip():
            continue
        body = _ass_highlight(
            _ass_text(block.text), highlight, primary, getattr(style, "highlight_words", None)
        )
        lines.append(
            f"Dialogue: 0,{_ass_time(start)},{_ass_time(end)},Default,,0,0,0,,"
            f"{{\\an5\\pos({position_x},{position_y})}}{body}"
        )
    destination.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return destination


def write_fcpxml(project: Project, output: str | Path) -> Path:
    """Port of FCPXMLExporter: V1 spine with gaps, connected lanes, titles and solids."""
    destination = Path(output)
    fps = max(1, int(round(project.fps or 30)))
    frame = 1.0 / fps
    duration = max(project.duration, frame)

    def time(seconds: float) -> str:
        return f"{max(0, int(round(seconds * fps)))}/{fps}s"

    def clean(text: str) -> str:
        return (
            str(text)
            .replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
            .replace('"', "&quot;")
        )

    def colour(value: str) -> str:
        text = (value or "#FFFFFF").lstrip("#")
        if len(text) != 6:
            text = "FFFFFF"
        red, green, blue = (int(text[index : index + 2], 16) / 255 for index in (0, 2, 4))
        return f"{red:.3f} {green:.3f} {blue:.3f} 1"

    video_tracks = project.video_tracks()
    audio_tracks = project.audio_tracks()
    # Tracks are listed top-down, so the bottom video track (V1) is the primary storyline.
    v1 = video_tracks[-1].id if video_tracks else None
    video_index = {track.id: index for index, track in enumerate(video_tracks)}
    audio_index = {track.id: index for index, track in enumerate(audio_tracks)}
    used = [asset for asset in project.assets if any(clip.asset_id == asset.id for clip in project.clips)]

    # A video and the sound detached from it stay in sync as one explicit pair.
    consumed: set[str] = set()
    linked_audio: dict[str, object] = {}
    for video_clip in project.clips:
        if video_clip.kind != CLIP_VIDEO or not video_clip.link_id:
            continue
        for audio_clip in project.clips:
            if (
                audio_clip.kind == CLIP_AUDIO
                and audio_clip.link_id == video_clip.link_id
                and audio_clip.asset_id == video_clip.asset_id
                and audio_clip.id not in consumed
                and abs(audio_clip.start - video_clip.start) < 1e-4
                and abs(audio_clip.duration - video_clip.duration) < 1e-4
                and abs(audio_clip.source_start - video_clip.source_start) < 1e-4
            ):
                linked_audio[video_clip.id] = audio_clip
                consumed.add(audio_clip.id)
                break

    next_id = 2

    def alloc() -> str:
        nonlocal next_id
        identifier = f"r{next_id}"
        next_id += 1
        return identifier

    asset_format: dict[str, str] = {}
    for asset in used:
        if asset.kind in (CLIP_VIDEO, CLIP_IMAGE):
            if (
                asset.width == project.width
                and asset.height == project.height
                and abs(asset.fps - project.fps) < 0.05
            ):
                asset_format[asset.id] = "r1"
            else:
                asset_format[asset.id] = alloc()
    asset_ref = {asset.id: alloc() for asset in used}
    title_effect = alloc() if any(clip.kind == CLIP_TEXT for clip in project.clips) else None
    solid_effect = alloc() if any(clip.kind == CLIP_SOLID for clip in project.clips) else None

    primary = sorted(
        (
            clip
            for clip in project.clips
            if clip.kind != CLIP_AUDIO and clip.track_id == v1
        ),
        key=lambda clip: clip.start,
    )
    children: list[tuple[object, int]] = []
    for clip in project.clips:
        if clip.kind == CLIP_AUDIO:
            if clip.id in consumed:
                continue
            children.append((clip, -(audio_index.get(clip.track_id, 0) + 1)))
        elif clip.track_id != v1:
            lane = (len(video_tracks) - 1) - video_index.get(clip.track_id, 0)
            children.append((clip, max(1, lane)))
    children.sort(key=lambda item: (item[0].start, item[1]))

    segments: list[list] = []
    cursor = 0.0
    for clip in primary:
        if clip.start > cursor + 1e-6:
            segments.append([cursor, clip.start - cursor, None, []])
        start = max(clip.start, cursor)
        span = max(frame, clip.end - start)
        segments.append([start, span, clip, []])
        cursor = start + span
    if cursor < duration - 1e-6:
        segments.append([cursor, duration - cursor, None, []])
    if not segments:
        segments.append([0.0, duration, None, []])
    for item in children:
        index = max(
            (position for position, segment in enumerate(segments) if segment[0] <= item[0].start + 1e-6),
            default=0,
        )
        segments[index][3].append(item)

    markers: dict[int, list[float]] = {}
    for marker in project.markers:
        index = max(
            (position for position, segment in enumerate(segments) if segment[0] <= marker + 1e-6),
            default=0,
        )
        markers.setdefault(index, []).append(marker)

    def inner_elements(clip, indent: str) -> list[str]:
        inner: list[str] = []
        transform = clip.transform
        if transform is not None and clip.kind != CLIP_AUDIO and not transform.is_identity:
            aspect = project.width / max(1, project.height)
            px = transform.x * 100.0 * aspect
            py = -transform.y * 100.0
            inner.append(
                f'{indent}<adjust-transform position="{px:.3f} {py:.3f}" '
                f'scale="{transform.scale:.3f} {transform.scale:.3f}"/>'
            )
        if clip.freeze or (clip.kind != CLIP_TEXT and abs(clip.speed - 1.0) > 1e-4):
            source_start = clip.source_start
            source_end = (
                source_start
                if clip.freeze
                else source_start + clip.duration * clip.speed
            )
            inner.append(f"{indent}<timeMap>")
            inner.append(
                f'{indent}    <timept time="0s" value="{time(source_start)}" interp="smooth2"/>'
            )
            inner.append(
                f'{indent}    <timept time="{time(clip.duration)}" '
                f'value="{time(source_end)}" interp="smooth2"/>'
            )
            inner.append(f"{indent}</timeMap>")
        return inner

    def volume_element(gain_db: float, muted: bool, indent: str) -> str | None:
        if muted:
            return f'{indent}<adjust-volume amount="-96dB"/>'
        if abs(gain_db) > 0.05:
            return f'{indent}<adjust-volume amount="{gain_db:.3f}dB"/>'
        return None

    def emit(
        clip, offset: float, span: float, lane: int | None, indent: str, extras: list[str] | None = None
    ) -> list[str]:
        extras = extras or []
        lane_attr = f' lane="{lane}"' if lane is not None else ""
        track = project.track(clip.track_id)
        enabled = ""
        if track is not None:
            if clip.kind == CLIP_AUDIO:
                if track.muted:
                    enabled = ' enabled="0"'
            elif track.hidden:
                enabled = ' enabled="0"'
        body = inner_elements(clip, indent + "    ")
        if clip.kind == CLIP_AUDIO:
            gain = clip.gain_db + (track.gain_db if track else 0.0)
            volume = volume_element(gain, bool(track.muted) if track else False, indent + "    ")
            if volume:
                body.append(volume)

        asset = project.asset(clip.asset_id) if clip.asset_id else None
        if clip.kind == CLIP_TEXT:
            style_id = f"ts_{clip.id[:8]}"
            name = clean(clip.text.text)
            text = clip.text
            bold_attr = ' bold="1"' if text.bold else ""
            lines = [
                f'{indent}<title ref="{title_effect or "rTitle"}"{lane_attr} offset="{time(offset)}" '
                f'name="{name}" duration="{time(span)}" start="0s"{enabled}>',
                f"{indent}    <text>",
                f'{indent}        <text-style ref="{style_id}">{name}</text-style>',
                f"{indent}    </text>",
                f"{indent}    <text-style-def id=\"{style_id}\">",
                f'{indent}        <text-style font="Microsoft YaHei" '
                f'fontSize="{max(1, round(text.size * project.height))}" '
                f'fontColor="{colour(text.color)}"'
                f'{bold_attr} alignment="center"/>',
                f"{indent}    </text-style-def>",
            ]
            lines.extend(body)
            lines.extend(extras)
            lines.append(f"{indent}</title>")
            return lines
        if clip.kind == CLIP_SOLID:
            lines = [
                f'{indent}<video ref="{solid_effect or "rSolid"}"{lane_attr} offset="{time(offset)}" '
                f'name="Solid" duration="{time(span)}" start="0s"{enabled}>',
                f'{indent}    <param name="Color" key="9999/999166631/999166633/5/999166635" '
                f'value="{colour(clip.text.color)}"/>',
            ]
            lines.extend(body)
            lines.extend(extras)
            lines.append(f"{indent}</video>")
            return lines
        if asset is None:
            return [f'{indent}<gap offset="{time(offset)}" duration="{time(span)}"/>']

        name = clean(asset.name)
        reference = asset_ref.get(asset.id, "r1")
        source_start = 0.0 if clip.freeze else clip.source_start
        format_attr = f' format="{asset_format[asset.id]}"' if asset.id in asset_format else ""
        if clip.kind == CLIP_AUDIO:
            tag = "asset-clip" if asset.kind == CLIP_AUDIO else "audio"
            role = ' role="dialogue"'
        elif clip.id in linked_audio:
            tag = "asset-clip"
            role = ""
            linked = linked_audio[clip.id]
            linked_track = project.track(linked.track_id)
            volume = volume_element(
                linked.gain_db + (linked_track.gain_db if linked_track else 0.0),
                bool(linked_track.muted) if linked_track else False,
                indent + "    ",
            )
            if volume:
                body.append(volume)
        elif asset.has_audio:
            tag = "video"
            role = ""
        else:
            tag = "asset-clip"
            role = ""
        attributes = (
            f'ref="{reference}"{lane_attr} offset="{time(offset)}" name="{name}" '
            f'duration="{time(span)}" start="{time(source_start)}"{format_attr}{role}{enabled}'
        )
        if not body and not extras:
            return [f"{indent}<{tag} {attributes}/>"]
        return [f"{indent}<{tag} {attributes}>", *body, *extras, f"{indent}</{tag}>"]

    lines: list[str] = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        "<!DOCTYPE fcpxml>",
        '<fcpxml version="1.10">',
        "    <resources>",
        f'        <format id="r1" name="FFVideoFormat{project.height}p{fps}" '
        f'frameDuration="1/{fps}s" width="{project.width}" height="{project.height}" '
        f'colorSpace="{"9-18-9 (Rec. 2020 HLG)" if project.hdr else "1-1-1 (Rec. 709)"}"/>',
    ]
    for asset in used:
        identifier = asset_format.get(asset.id)
        if identifier and identifier != "r1":
            asset_fps = max(1, int(round(asset.fps or project.fps)))
            lines.append(
                f'        <format id="{identifier}" frameDuration="1/{asset_fps}s" '
                f'width="{max(2, asset.width)}" height="{max(2, asset.height)}"/>'
            )
    for asset in used:
        has_video = asset.kind in (CLIP_VIDEO, CLIP_IMAGE)
        has_audio = asset.has_audio or asset.kind == CLIP_AUDIO
        attributes = (
            f'id="{asset_ref[asset.id]}" name="{clean(asset.name)}" start="0s" '
            f'duration="{time(0.0 if asset.kind == CLIP_IMAGE else max(asset.duration, frame))}"'
        )
        if has_video:
            attributes += ' hasVideo="1"'
            if asset.id in asset_format:
                attributes += f' format="{asset_format[asset.id]}"'
        if has_audio:
            attributes += ' hasAudio="1" audioSources="1" audioChannels="2" audioRate="48000"'
        attributes += f' src="{clean(asset.url.as_uri())}"'
        lines.append(f"        <asset {attributes}/>")
    if title_effect:
        lines.append(
            f'        <effect id="{title_effect}" name="Basic Title" '
            'uid=".../Titles.localized/Bumper:Opener.localized/Basic Title.localized/Basic Title.moti"/>'
        )
    if solid_effect:
        lines.append(
            f'        <effect id="{solid_effect}" name="Custom" '
            'uid=".../Generators.localized/Solids.localized/Custom.localized/Custom.motn"/>'
        )
    lines.extend(
        [
            "    </resources>",
            "    <library>",
            '        <event name="Editroom">',
            f'            <project name="{clean(project.name)}">',
            f'                <sequence format="r1" duration="{time(duration)}" '
            'tcStart="0s" tcFormat="NDF">',
            "                    <spine>",
        ]
    )
    def marker_lines(values: list[float], base: float, indent: str) -> list[str]:
        return [
            f'{indent}<marker start="{time(marker - base)}" duration="{time(frame)}" '
            f'value="标记" note="标记"/>'
            for marker in values
        ]

    for index, (offset, span, clip, attached) in enumerate(segments):
        if clip is None:
            lines.append(
                f'                        <gap name="Gap" offset="{time(offset)}" '
                f'duration="{time(span)}">'
            )
            for item, lane in attached:
                lines.extend(
                    emit(
                        item,
                        max(0.0, item.start - offset),
                        item.duration,
                        lane,
                        "                            ",
                    )
                )
            lines.extend(marker_lines(markers.get(index, []), offset, "                            "))
            lines.append("                        </gap>")
            continue
        lines.extend(
            emit(
                clip,
                offset,
                span,
                None,
                "                        ",
                marker_lines(markers.get(index, []), offset, "                            "),
            )
        )
        for item, lane in attached:
            lines.extend(
                emit(item, max(0.0, item.start - offset), item.duration, lane, "                            ")
            )
    lines.extend(
        [
            "                    </spine>",
            "                </sequence>",
            "            </project>",
            "        </event>",
            "    </library>",
            "</fcpxml>",
            "",
        ]
    )
    destination.write_text("\n".join(lines), encoding="utf-8")
    return destination


def suggest_output(project: Project, settings: ExportSettings) -> Path:
    first = project.assets[0] if project.assets else None
    if first:
        base = Path(first.path).with_suffix("")
        return base.with_name(f"{base.name}_edited{settings.extension}")
    return Path.home() / f"editroom_export{settings.extension}"


def ensure_unique(path: Path) -> Path:
    """Never overwrite source media: append a counter when needed."""
    if not path.exists():
        return path
    stamp = time.strftime("%H%M%S")
    return path.with_name(f"{path.stem}_{stamp}{path.suffix}")


def settings_path() -> Path:
    base = os.environ.get("APPDATA")
    root = Path(base) if base else Path.home() / "AppData" / "Roaming"
    return root / "Editroom" / "export.json"


def load_export_settings(path: str | Path | None = None) -> dict:
    target = Path(path) if path is not None else settings_path()
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def save_export_settings(settings: ExportSettings, path: str | Path | None = None) -> None:
    target = Path(path) if path is not None else settings_path()
    data = load_export_settings(target)
    data.update(
        {
            "format": settings.format,
            "codec": settings.codec,
            "quality": settings.quality,
            "height": settings.height,
            "include_audio": settings.include_audio,
            "include_captions": settings.include_captions,
            "loudness": settings.loudness,
            "duck_music": settings.duck_music,
            "acceleration": settings.acceleration,
        }
    )
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass


def remembered_export_dir(path: str | Path | None = None) -> Path | None:
    folder = load_export_settings(path).get("directory")
    if isinstance(folder, str) and folder:
        candidate = Path(folder)
        if candidate.is_dir():
            return candidate
    return None


def remember_export_dir(directory: str | Path, path: str | Path | None = None) -> None:
    target = Path(path) if path is not None else settings_path()
    data = load_export_settings(target)
    data["directory"] = str(directory)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass
