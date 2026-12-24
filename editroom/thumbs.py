"""Media thumbnails for the bin (port of Editroom/MCP/ContactSheet.swift).

One JPEG per file, cached in the temp folder and reused until the file changes.
"""

from __future__ import annotations

import hashlib
import os
import subprocess
import tempfile
from pathlib import Path

from .media import AUDIO_SUFFIXES
from .render import find_binary

THUMB_HEIGHT = 90
FRAME_HEIGHT = 64
GRID = 16  # filmstrip frames are cached on a 1/16 s grid of the source


def cache_dir() -> Path:
    return Path(tempfile.gettempdir()) / "editroom-thumbs"


def frame_grid(at: float) -> float:
    """A source time snapped to the filmstrip grid, so frames are reused between zooms."""
    return round(max(0.0, at) * GRID) / GRID


def _cache_path(source: Path, height: int = THUMB_HEIGHT, at: float | None = None) -> Path:
    try:
        stamp = f"{source.stat().st_mtime_ns}:{source.stat().st_size}"
    except OSError:
        stamp = "0"
    parts = f"{source.resolve()}|{stamp}|{height}"
    if at is not None:
        parts += f"|{frame_grid(at):.4f}"
    key = hashlib.sha1(parts.encode("utf-8", "replace")).hexdigest()[:20]
    return cache_dir() / f"{key}.jpg"


def thumbnail(path: str | Path, height: int = THUMB_HEIGHT, at: float = 0.5) -> Path | None:
    """A JPEG frame for a video or image; None for audio or when FFmpeg is missing."""
    return _grab(path, height, at, with_time=False)


def frame(path: str | Path, at: float, height: int = FRAME_HEIGHT) -> Path | None:
    """One filmstrip frame: the same time gives the same file back (the 1/16 s grid)."""
    return _grab(path, height, at, with_time=True)


def _grab(path: str | Path, height: int, at: float, with_time: bool) -> Path | None:
    source = Path(path) if path else None
    if source is None or not source.is_file():
        return None
    if source.suffix.lower() in AUDIO_SUFFIXES:
        return None
    target = _cache_path(source, height, at if with_time else None)
    if target.is_file() and target.stat().st_size > 0:
        return target
    ffmpeg = find_binary("ffmpeg")
    if not ffmpeg:
        return None
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        result = subprocess.run(
            [
                ffmpeg,
                "-v",
                "error",
                "-nostdin",
                "-ss",
                f"{max(0.0, at):.3f}",
                "-i",
                str(source),
                "-frames:v",
                "1",
                "-vf",
                f"scale=-2:{max(16, height)}",
                "-y",
                str(target),
            ],
            capture_output=True,
            timeout=60,
            creationflags=flags,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0 or not target.is_file() or target.stat().st_size == 0:
        try:
            target.unlink()
        except OSError:
            pass
        return None
    return target
