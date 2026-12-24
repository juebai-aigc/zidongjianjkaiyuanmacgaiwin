"""本地 OCR：把画面里已经烧好的字幕读出来，和语音识别结果互相校对。

用的是复制过来的 RapidOCR（editroom/ocr_local.py），ONNX Runtime CPU 跑，
没装依赖或抽帧失败都只是返回空串，不会挡住出片。
"""

from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path

from . import render


def _frame(path: str | Path, at: float) -> tuple[Path, int] | None:
    """按时间抽一帧到临时 PNG，顺便把画面高度带回来（OCR 给的是像素坐标）。"""
    ffmpeg = render.find_binary("ffmpeg")
    if not ffmpeg:
        return None
    handle = tempfile.NamedTemporaryFile(suffix=".png", delete=False)
    handle.close()
    target = Path(handle.name)
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        subprocess.run(
            [
                ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                "-ss", f"{max(0.0, at):.3f}", "-i", str(path),
                "-frames:v", "1", str(target),
            ],
            capture_output=True, creationflags=flags, timeout=90,
        )
    except (OSError, subprocess.SubprocessError):
        target.unlink(missing_ok=True)
        return None
    if not target.is_file() or target.stat().st_size == 0:
        target.unlink(missing_ok=True)
        return None
    height = 0
    try:
        from PySide6.QtGui import QImage

        image = QImage(str(target))
        height = image.height()
    except Exception:  # noqa: BLE001 - 读不到高度就当 720，底部比例会偏一点但不致命
        height = 720
    return target, height or 720


def caption_line(path: str | Path, at: float, *, top: float = 0.70) -> str:
    """读这一帧底部的字幕文字（已经烧进画面的那种），没有就返回空串。"""
    shot = _frame(path, at)
    if shot is None:
        return ""
    target, height = shot
    try:
        from . import ocr_local

        data = ocr_local.ocr_image(str(target))
    except Exception:  # noqa: BLE001 - 没装 OCR 就当作没有画面字幕
        return ""
    finally:
        target.unlink(missing_ok=True)
    rows: list[tuple[float, str]] = []
    for item in data.get("items") or []:
        box = item.get("bbox") or []
        text = str(item.get("text") or "").strip()
        if not box or not text:
            continue
        ys = [point[1] for point in box]
        if min(ys) < top * height:  # 只要底部字幕区，招牌和菜单文字不算
            continue
        rows.append((min(ys), text))
    rows.sort()
    return "".join(text for _y, text in rows)
