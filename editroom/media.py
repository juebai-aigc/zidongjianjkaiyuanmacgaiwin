"""Media probing and import helpers (FFprobe based)."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
from fractions import Fraction
from pathlib import Path

from .model import CLIP_AUDIO, CLIP_IMAGE, CLIP_VIDEO, MediaAsset
from .render import RenderError, find_binary, require_binary

IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".bmp", ".webp", ".gif", ".tif", ".tiff", ".heic"}
AUDIO_SUFFIXES = {".wav", ".mp3", ".aac", ".m4a", ".flac", ".aiff", ".ogg", ".wma"}

VIDEO_FILTER = "视频文件 (*.mp4 *.mov *.mkv *.avi *.webm *.m4v *.mts *.m2ts);;所有文件 (*)"
AUDIO_FILTER = "音频文件 (*.wav *.mp3 *.aac *.m4a *.flac *.aiff *.ogg);;所有文件 (*)"
IMAGE_FILTER = "图片文件 (*.png *.jpg *.jpeg *.bmp *.webp *.gif *.tif *.tiff);;所有文件 (*)"
MEDIA_FILTER = "媒体文件 (*.mp4 *.mov *.mkv *.avi *.webm *.m4v *.mts *.wav *.mp3 *.m4a *.flac *.png *.jpg *.jpeg);;所有文件 (*)"

FOLDER_SUFFIXES = (
    {".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v", ".mts", ".m2ts"}
    | AUDIO_SUFFIXES
    | IMAGE_SUFFIXES
)


def media_files_in(folder: str | Path) -> list[Path]:
    """Every media file under a folder, in a stable order (the MediaFolders scan)."""
    root = Path(folder).expanduser()
    if not root.is_dir():
        return []
    found = [
        path
        for path in root.rglob("*")
        if path.is_file()
        and path.suffix.lower() in FOLDER_SUFFIXES
        and not path.name.startswith(".")
    ]
    found.sort(key=lambda path: (path.parent.as_posix().lower(), path.name.lower()))
    return found


class MediaError(RenderError):
    pass


def parse_frame_rate(value: str | None) -> float:
    if not value or value == "0/0":
        return 30.0
    try:
        rate = float(Fraction(value))
        return rate if rate > 0 else 30.0
    except (ValueError, ZeroDivisionError):
        return 30.0


def _probe_path(path: str | Path) -> dict:
    source = Path(path).expanduser().resolve()
    if not source.is_file():
        raise MediaError("素材文件不存在。")
    ffprobe = require_binary("ffprobe")
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        result = subprocess.run(
            [
                ffprobe,
                "-v",
                "error",
                "-show_streams",
                "-show_format",
                "-of",
                "json",
                str(source),
            ],
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=flags,
        )
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or "无法读取素材").strip()
        raise MediaError(detail) from exc
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise MediaError("FFprobe 返回了无法解析的素材信息。") from exc


def probe_media(path: str | Path, default_image_duration: float = 5.0) -> MediaAsset:
    """Probe a video, audio or image file into a MediaAsset."""
    source = Path(path).expanduser().resolve()
    suffix = source.suffix.lower()
    if suffix in IMAGE_SUFFIXES:
        data = _probe_path(source)
        video = next(
            (stream for stream in data.get("streams", []) if stream.get("codec_type") == "video"),
            None,
        )
        width = int((video or {}).get("width") or 1920)
        height = int((video or {}).get("height") or 1080)
        return MediaAsset(
            path=str(source),
            name=source.name,
            duration=default_image_duration,
            width=width,
            height=height,
            fps=30.0,
            has_audio=False,
            kind=CLIP_IMAGE,
        )

    data = _probe_path(source)
    streams = data.get("streams", [])
    video = next((stream for stream in streams if stream.get("codec_type") == "video"), None)
    has_audio = any(stream.get("codec_type") == "audio" for stream in streams)

    if video is None:
        if not has_audio:
            raise MediaError("素材不包含可用的画面或音频。")
        try:
            duration = float(data.get("format", {}).get("duration") or 0.0)
        except (TypeError, ValueError) as exc:
            raise MediaError("无法确定素材时长。") from exc
        if duration <= 0:
            raise MediaError("素材时长必须大于零。")
        return MediaAsset(
            path=str(source),
            name=source.name,
            duration=duration,
            width=0,
            height=0,
            fps=30.0,
            has_audio=True,
            kind=CLIP_AUDIO,
        )

    try:
        duration = float(data.get("format", {}).get("duration") or video.get("duration"))
    except (KeyError, TypeError, ValueError) as exc:
        raise MediaError("无法确定素材时长。") from exc
    if duration <= 0:
        raise MediaError("素材时长必须大于零。")
    return MediaAsset(
        path=str(source),
        name=source.name,
        duration=duration,
        width=int(video.get("width") or 1920),
        height=int(video.get("height") or 1080),
        fps=parse_frame_rate(video.get("avg_frame_rate") or video.get("r_frame_rate")),
        has_audio=has_audio,
        kind=CLIP_VIDEO,
        transfer=str(video.get("color_transfer") or "bt709").lower(),
        primaries=str(video.get("color_primaries") or "bt709").lower(),
        bit_depth=bit_depth_of(str(video.get("pix_fmt") or "")),
    )


def bit_depth_of(pix_fmt: str) -> int:
    """How many bits a pixel format keeps (8, 10, 12 or 16)."""
    for depth in ("16", "12", "10"):
        if f"p{depth}" in pix_fmt or f"{depth}le" in pix_fmt or f"{depth}be" in pix_fmt:
            return int(depth)
    return 8


def probe_audio(path: str | Path) -> MediaAsset:
    asset = probe_media(path)
    if not asset.has_audio:
        raise MediaError("该文件不包含音轨。")
    return asset


def notes_path() -> Path:
    """Where `note_media` keeps what an agent saw in a file (never in the project)."""
    base = os.environ.get("LOCALAPPDATA")
    root = Path(base) if base else Path(tempfile.gettempdir())
    return root / "Editroom" / "media-notes.json"


def load_notes(path: str | Path | None = None) -> dict[str, str]:
    target = Path(path) if path is not None else notes_path()
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(key): str(value) for key, value in data.items() if str(value).strip()}


def media_note(asset_id: str, path: str | Path | None = None) -> str | None:
    return load_notes(path).get(asset_id)


def save_note(asset_id: str, notes: str, path: str | Path | None = None) -> Path:
    target = Path(path) if path is not None else notes_path()
    data = load_notes(target)
    text = notes.strip()
    if text:
        data[asset_id] = text
    else:
        data.pop(asset_id, None)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return target


def format_time(seconds: float, milliseconds: bool = True) -> str:
    total_ms = max(0, round(seconds * 1000))
    hours, remainder = divmod(total_ms, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    secs, ms = divmod(remainder, 1000)
    if milliseconds:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}.{ms:03d}"
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"


def parse_time(text: str) -> float | None:
    """Accept 12.5, 01:02.5 or 00:01:02.500."""
    text = text.strip()
    if not text:
        return None
    try:
        parts = [float(part) for part in text.replace(",", ".").split(":")]
    except ValueError:
        return None
    if not parts or any(part < 0 for part in parts):
        return None
    seconds = 0.0
    for part in parts:
        seconds = seconds * 60 + part
    return seconds
