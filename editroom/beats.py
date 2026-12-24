"""Beat detection and beat-aligned cuts (Editroom's "cut to the beat").

Decodes through FFmpeg, then finds onsets on an energy envelope — no extra
Python audio dependency needed.
"""

from __future__ import annotations

import array
import math
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from .model import Clip, Project
from .render import find_binary

SAMPLE_RATE = 22050
HOP = 512
FRAME = 1024


class BeatError(RuntimeError):
    pass


@dataclass
class MusicAnalysis:
    """一首歌的节拍网格：tempo、每拍时刻和每拍的强弱（自动成片用来选卡点）。"""

    bpm: float
    period: float
    beats: list[float] = field(default_factory=list)
    energy: list[float] = field(default_factory=list)
    bar_phase: int = 0
    duration: float = 0.0


def decode_pcm(path: str | Path, start: float = 0.0, duration: float | None = None) -> bytes:
    ffmpeg = find_binary("ffmpeg")
    if ffmpeg is None:
        raise BeatError("未找到 FFmpeg，无法分析节拍。")
    argv = [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin"]
    if start > 0:
        argv += ["-ss", f"{start:.3f}"]
    if duration is not None and duration > 0:
        argv += ["-t", f"{duration:.3f}"]
    argv += ["-i", str(path), "-vn", "-ac", "1", "-ar", str(SAMPLE_RATE), "-f", "s16le", "-"]
    result = subprocess.run(argv, capture_output=True, timeout=600)
    if result.returncode != 0:
        raise BeatError(result.stderr.decode("utf-8", "replace").strip() or "音频解码失败。")
    return result.stdout


def _samples(pcm: bytes) -> array.array:
    samples = array.array("h")
    samples.frombytes(pcm[: len(pcm) - len(pcm) % 2])
    return samples


def _beats_from(samples: array.array, start: float, min_gap: float, sensitivity: float) -> list[float]:
    if len(samples) < FRAME * 3:
        return []

    energies: list[float] = []
    for offset in range(0, len(samples) - FRAME, HOP):
        window = samples[offset : offset + FRAME]
        energies.append(math.sqrt(sum(value * value for value in window) / FRAME))
    if len(energies) < 3:
        return []

    flux = [0.0]
    for index in range(1, len(energies)):
        flux.append(max(0.0, energies[index] - energies[index - 1]))
    mean = sum(flux) / len(flux)
    variance = sum((value - mean) ** 2 for value in flux) / len(flux)
    threshold = mean + sensitivity * math.sqrt(variance)

    hop_seconds = HOP / SAMPLE_RATE
    beats: list[float] = []
    previous = -1e9
    for index in range(1, len(flux) - 1):
        if flux[index] < threshold or flux[index] < flux[index - 1] or flux[index] < flux[index + 1]:
            continue
        moment = start + index * hop_seconds
        if moment - previous < min_gap:
            continue
        beats.append(moment)
        previous = moment
    return beats


def detect_beats(
    path: str | Path,
    start: float = 0.0,
    duration: float | None = None,
    min_gap: float = 0.22,
    sensitivity: float = 1.4,
) -> list[float]:
    """Times (in the file's own seconds) where the beat lands."""
    pcm = decode_pcm(path, start, duration)
    return _beats_from(_samples(pcm), start, min_gap, sensitivity)


def music_analysis(path: str | Path, duration: float | None = None) -> MusicAnalysis | None:
    """一首歌的 tempo、拍点网格和每拍的强弱；拍子太少（不像音乐）返回 None。"""
    try:
        pcm = decode_pcm(path, 0.0, duration)
    except BeatError:
        return None
    samples = _samples(pcm)
    beats = _beats_from(samples, 0.0, 0.22, 1.4)
    if len(beats) < 8:
        return None
    gaps = sorted(b - a for a, b in zip(beats, beats[1:]) if b - a > 0.08)
    if not gaps:
        return None
    period = gaps[len(gaps) // 2]
    hop_seconds = HOP / SAMPLE_RATE
    lengths: list[float] = []
    for beat in beats:
        first = max(0, int(beat / hop_seconds))
        last = min(len(samples) - 1, int((beat + period) / hop_seconds))
        window = samples[first * HOP : min(len(samples), last * HOP + FRAME)]
        lengths.append(
            math.sqrt(sum(value * value for value in window) / len(window)) if window else 0.0
        )
    loudest = max(lengths) or 1.0
    total = len(samples) / SAMPLE_RATE
    return MusicAnalysis(
        bpm=60.0 / period,
        period=period,
        beats=beats,
        energy=[value / loudest for value in lengths],
        bar_phase=0,
        duration=total,
    )


def beats_of_clip(project: Project, clip: Clip, start: float = 0.0, end: float | None = None) -> list[float]:
    """A music clip's beats, placed on the timeline."""
    asset = project.asset(clip.asset_id)
    if asset is None:
        raise BeatError("片段引用的素材不存在。")
    span = clip.source_length
    first = clip.source_start + max(0.0, start - clip.start) * max(clip.speed, 1e-6)
    length = (min(end, clip.end) if end is not None else clip.end) - max(start, clip.start)
    raw = detect_beats(asset.path, first, max(0.0, length) * max(clip.speed, 1e-6))
    return [
        clip.start + (moment - clip.source_start) / max(clip.speed, 1e-6)
        for moment in raw
        if max(clip.start, start) <= clip.start + (moment - clip.source_start) / max(clip.speed, 1e-6) <= clip.end
    ]


def cut_to_beat(
    project: Project,
    beats: list[float],
    track_ids: set[str] | None = None,
    limit: float | None = None,
) -> int:
    """Split every video clip the beats fall inside. Returns how many cuts were made."""
    video_ids = {track.id for track in project.video_tracks()}
    tracks = video_ids if track_ids is None else (track_ids & video_ids)
    min_duration = 0.5 / max(project.fps, 1.0)
    made = 0
    for beat in sorted(beats):
        if limit is not None and beat > limit:
            break
        targets = {
            clip.id
            for clip in project.clips
            if clip.track_id in tracks
            and clip.kind not in ("text", "solid")
            and clip.start + min_duration < beat < clip.end - min_duration
        }
        if targets:
            made += len(project.split(targets, beat))
    return made
