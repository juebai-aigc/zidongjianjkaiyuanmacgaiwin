"""Audio peaks for the timeline (port of Editroom/Engine/ScrubStrips.swift).

FFmpeg decodes the file's audio to a small mono PCM stream; the peak of each
1/125 s bucket is what the timeline draws. Results are cached on disk so a file
is only decoded once.
"""

from __future__ import annotations

import array
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from .render import find_binary

PEAKS_PER_SECOND = 125
SAMPLE_RATE = 8000
BUCKET = SAMPLE_RATE // PEAKS_PER_SECOND


def cache_dir() -> Path:
    return Path(tempfile.gettempdir()) / "editroom-waveforms"


def _cache_key(source: Path) -> str:
    try:
        stamp = source.stat().st_mtime_ns
    except OSError:
        stamp = 0
    raw = f"{source.resolve()}|{stamp}|{PEAKS_PER_SECOND}|{source.stat().st_size if source.is_file() else 0}"
    return hashlib.sha1(raw.encode("utf-8", "replace")).hexdigest()[:20]


def _decode(source: Path) -> bytes:
    ffmpeg = find_binary("ffmpeg")
    if not ffmpeg:
        return b""
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        result = subprocess.run(
            [
                ffmpeg,
                "-v",
                "error",
                "-nostdin",
                "-i",
                str(source),
                "-vn",
                "-ac",
                "1",
                "-ar",
                str(SAMPLE_RATE),
                "-f",
                "s16le",
                "-",
            ],
            capture_output=True,
            timeout=600,
            creationflags=flags,
        )
    except (OSError, subprocess.SubprocessError):
        return b""
    return result.stdout or b""


def peaks_for(path: str | Path) -> list[float]:
    """Peaks in 0..1, one per 1/125 second, or [] when there is no audio."""
    source = Path(path) if path else None
    if source is None or not source.is_file():
        return []
    target = cache_dir() / f"{_cache_key(source)}.json"
    try:
        if target.is_file():
            data = json.loads(target.read_text(encoding="utf-8"))
            if isinstance(data, list) and data:
                return [float(value) for value in data]
    except (OSError, ValueError):
        pass

    raw = _decode(source)
    if not raw:
        return []
    samples = array.array("h")
    samples.frombytes(raw[: len(raw) - (len(raw) % 2)])
    if sys.byteorder == "big":
        samples.byteswap()

    peaks: list[float] = []
    for start in range(0, len(samples), BUCKET):
        chunk = samples[start : start + BUCKET]
        if not chunk:
            break
        peak = max(max(chunk), -min(chunk))
        peaks.append(round(min(1.0, peak / 32768.0), 4))
    if not peaks:
        return []
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(peaks), encoding="utf-8")
    except OSError:
        pass
    return peaks


def clear_cache() -> None:
    root = cache_dir()
    if not root.is_dir():
        return
    for item in root.glob("*.json"):
        try:
            item.unlink()
        except OSError:
            pass
