"""画面美学评分（移植 Editroom/Magic/MediaAnalyzer.swift 的 aesthetics 项）。

macOS 15 有系统美学模型；Windows 侧先看有没有放 ONNX 模型（NIMA 一类的 1–10 分模型）：

    %USERPROFILE%\\.editroom\\aesthetic.onnx   或者环境变量 EDITROOM_AESTHETIC_MODEL 指向它

没有模型时用启发式兜底（清晰度、曝光、色彩、人脸、运动加权），结果同样是 -1…1。
"""

from __future__ import annotations

import math
import os
from pathlib import Path

MODEL_ENV = "EDITROOM_AESTHETIC_MODEL"
MODEL_NAME = "aesthetic.onnx"
_SESSION = None
_UNSET = object()


def model_path() -> Path | None:
    configured = os.environ.get(MODEL_ENV)
    if configured:
        candidate = Path(configured)
        return candidate if candidate.is_file() else None
    default = Path.home() / ".editroom" / MODEL_NAME
    return default if default.is_file() else None


def available() -> bool:
    return _session() is not None


def _session():
    """ONNX 会话（懒加载）；缺依赖或缺模型都返回 None。"""
    global _SESSION
    if _SESSION is not _UNSET:
        return _SESSION
    source = model_path()
    if source is None:
        _SESSION = None
        return None
    try:
        import onnxruntime  # noqa: PLC0415 - 可选依赖
        import numpy as np  # noqa: PLC0415

        del np
        _SESSION = onnxruntime.InferenceSession(str(source), providers=["CPUExecutionProvider"])
    except Exception:  # noqa: BLE001 - 模型坏了就当没有
        _SESSION = None
    return _SESSION


def score_image(image) -> float | None:
    """模型给出 -1…1 的美学分；没有模型或推理失败返回 None。"""
    session = _session()
    if session is None or image is None:
        return None
    try:
        import numpy as np  # noqa: PLC0415

        small = image.scaled(224, 224).convertToFormat(image.Format.Format_RGB888)
        width, height, stride = small.width(), small.height(), small.bytesPerLine()
        raw = bytes(small.constBits())
        pixels = np.frombuffer(raw, dtype=np.uint8).reshape(height, stride)[:, : width * 3]
        tensor = pixels.reshape(height, width, 3).astype("float32") / 255.0
        tensor = np.transpose(tensor, (2, 0, 1))[None, ...]
        outputs = session.run(None, {session.get_inputs()[0].name: tensor})
        values = np.asarray(outputs[0]).reshape(-1)
        if values.size == 0:
            return None
        mean = float((values * (np.arange(values.size) + 1)).sum() / values.sum())
        return max(-1.0, min(1.0, (mean - 1.0) / 4.5 - 1.0))
    except Exception:  # noqa: BLE001
        return None


def heuristic(samples: list[dict]) -> float:
    """没有模型时的替代：清晰、曝光合适、色彩不过淡、有人物的画面得分更高。"""
    if not samples:
        return 0.0
    total = 0.0
    for sample in samples:
        luma = float(sample.get("luma") or 0.0)
        sharp = float(sample.get("sharpness") or 0.0)
        colour = float(sample.get("color") or 0.0)
        faces = int(sample.get("faces") or 0)
        exposure = 1.0 - min(1.0, abs(luma - 0.45) / 0.45)
        clarity = min(1.0, math.log1p(sharp) / math.log1p(900.0))
        rich = min(1.0, colour / 0.6)
        people = min(1.0, faces * 0.35)
        total += 0.34 * clarity + 0.28 * exposure + 0.22 * rich + 0.16 * people
    return round(max(-1.0, min(1.0, total / len(samples) * 2.0 - 1.0)), 4)
