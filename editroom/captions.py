"""Captions: subtitle files in and out, phrase layout and burn-in.

Port of Editroom/Model/Captions.swift (CaptionLayout) adapted to file-based
captions, because speech recognition is not available on every Windows machine.
"""

from __future__ import annotations

import math
import re
from pathlib import Path

from .model import CaptionBlock, CaptionStyle, Project

MAX_CHARS = 26
MAX_SECONDS = 2.6
PAUSE = 0.5

_TIMECODE = re.compile(r"(\d+):(\d{1,2}):(\d{1,2})[,.](\d{1,3})")
_SHORT = re.compile(r"(\d{1,2}):(\d{1,2})[,.](\d{1,3})")
_TAGS = re.compile(r"<[^>]+>|\{[^}]*\}")
_PUNCTUATION = "，。！？、；：,.!?;:"


class CaptionError(RuntimeError):
    pass


def parse_timecode(value: str) -> float | None:
    text = value.strip()
    match = _TIMECODE.search(text)
    if match:
        hours, minutes, seconds, fraction = match.groups()
        return (
            int(hours) * 3600
            + int(minutes) * 60
            + int(seconds)
            + int(fraction) / (10 ** len(fraction))
        )
    match = _SHORT.search(text)
    if match:
        minutes, seconds, fraction = match.groups()
        return int(minutes) * 60 + int(seconds) + int(fraction) / (10 ** len(fraction))
    return None


def clean_text(value: str) -> str:
    return " ".join(_TAGS.sub(" ", value).split())


def parse_subtitles(text: str) -> list[CaptionBlock]:
    """Read SRT or WebVTT text into caption blocks."""
    blocks: list[CaptionBlock] = []
    for chunk in re.split(r"\r?\n\r?\n", text.replace("\ufeff", "")):
        lines = [line for line in chunk.splitlines() if line.strip()]
        if not lines:
            continue
        index = next((i for i, line in enumerate(lines) if "-->" in line), None)
        if index is None:
            continue
        times = lines[index].split("-->")
        if len(times) != 2:
            continue
        start = parse_timecode(times[0])
        end = parse_timecode(times[1])
        if start is None or end is None:
            continue
        body = clean_text(" ".join(lines[index + 1 :]))
        if not body:
            continue
        blocks.append(CaptionBlock(start=start, end=max(end, start + 0.2), text=body))
    blocks.sort(key=lambda block: block.start)
    return blocks


def read_subtitles(path: str | Path) -> list[CaptionBlock]:
    source = Path(path)
    try:
        text = source.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError:
        text = source.read_text(encoding="gbk", errors="replace")
    blocks = parse_subtitles(text)
    if not blocks:
        raise CaptionError("没有读道字幕内容，请检查文件格式（SRT / VTT）。")
    return blocks


def to_srt(blocks: list[CaptionBlock]) -> str:
    lines: list[str] = []
    for index, block in enumerate(blocks, start=1):
        lines.append(str(index))
        lines.append(f"{_srt_time(block.start)} --> {_srt_time(block.end)}")
        lines.append(block.text.replace("\n", " "))
        lines.append("")
    return "\n".join(lines)


def _srt_time(seconds: float) -> str:
    seconds = max(0.0, seconds)
    hours = int(seconds // 3600)
    minutes = int((seconds - hours * 3600) // 60)
    remainder = seconds - hours * 3600 - minutes * 60
    return f"{hours:02d}:{minutes:02d}:{remainder:06.3f}".replace(".", ",")


def write_subtitles(blocks: list[CaptionBlock], path: str | Path) -> Path:
    destination = Path(path)
    destination.write_text(to_srt(blocks), encoding="utf-8")
    return destination


def split_block(
    block: CaptionBlock,
    max_chars: int = MAX_CHARS,
    max_seconds: float = MAX_SECONDS,
) -> list[CaptionBlock]:
    """Cut one long cue into short phrases, like CaptionLayout.phrases does."""
    text = clean_text(block.text)
    duration = max(0.05, block.end - block.start)
    if not text:
        return []
    if len(text) <= max_chars and duration <= max_seconds:
        return [CaptionBlock(block.start, block.end, text)]

    cjk = " " not in text
    tokens = list(text) if cjk else text.split()
    joiner = "" if cjk else " "
    total = sum(len(token) for token in tokens) + len(joiner) * max(0, len(tokens) - 1)
    pieces = max(
        1,
        math.ceil(total / max(1, max_chars)),
        math.ceil(duration / max(0.4, max_seconds)),
    )
    if pieces <= 1:
        return [CaptionBlock(block.start, block.end, text)]

    target = total / pieces
    chunks: list[list[str]] = [[]]
    used = 0
    remaining_pieces = pieces
    for position, token in enumerate(tokens):
        cost = len(token) + (len(joiner) if chunks[-1] else 0)
        chunks[-1].append(token)
        used += cost
        left_tokens = len(tokens) - position - 1
        if remaining_pieces <= 1 or not chunks[-1]:
            continue
        reachable = used >= target and left_tokens >= remaining_pieces - 1
        ending = token and token[-1] in _PUNCTUATION
        if reachable and (ending or used >= target * 1.25):
            chunks.append([])
            remaining_pieces -= 1
            used = 0

    texts = [joiner.join(chunk).strip() for chunk in chunks if chunk]
    weights = [max(1, len(text_value)) for text_value in texts]
    total_weight = sum(weights) or 1
    out: list[CaptionBlock] = []
    cursor = block.start
    for value, weight in zip(texts, weights):
        span = duration * weight / total_weight
        out.append(CaptionBlock(cursor, min(block.end, cursor + span), value))
        cursor += span
    return out


def layout(blocks: list[CaptionBlock], split_long: bool = True) -> list[CaptionBlock]:
    """Split long cues and stop overlapping ones from fighting."""
    result: list[CaptionBlock] = []
    for block in blocks:
        result.extend(split_block(block) if split_long else [block])
    result.sort(key=lambda item: item.start)
    for index in range(len(result) - 1):
        if result[index].end > result[index + 1].start:
            result[index].end = max(result[index].start + 0.05, result[index + 1].start)
    return result


def import_into(project: Project, path: str | Path, split_long: bool = True) -> int:
    blocks = layout(read_subtitles(path), split_long=split_long)
    project.set_captions(blocks)
    return len(project.captions)


def whisper_source() -> str:
    """本地 faster-whisper 模型目录存在就优先用本地，否则按名字交给 faster-whisper 下载。"""
    local = Path(__file__).resolve().parent.parent / "assets" / "models" / "faster-whisper-small"
    if (local / "model.bin").is_file() and (local / "config.json").is_file():
        return str(local)
    return "small"


def transcribe(path: str | Path, language: str | None = None) -> list[CaptionBlock]:
    """Optional on-device speech recognition with faster-whisper, when installed."""
    try:
        from faster_whisper import WhisperModel  # type: ignore
    except ImportError as error:  # pragma: no cover - optional dependency
        raise CaptionError(
            "自动转写需要先安装 faster-whisper（pip install faster-whisper）。"
            "也可以直接导入 SRT / VTT 字幕文件。"
        ) from error
    model = WhisperModel(whisper_source(), device="cpu", compute_type="int8")
    segments, _info = model.transcribe(str(path), language=language, vad_filter=True)
    return layout(
        [CaptionBlock(start=float(s.start), end=float(s.end), text=clean_text(s.text)) for s in segments]
    )
