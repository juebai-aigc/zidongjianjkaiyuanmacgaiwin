"""What a picture looks like over time: brightness, focus, motion and colour measured on
small frames (port of Editroom/Magic/MediaAnalyzer.swift).

Faces come from OpenCV's Haar cascade when it's installed (the Mac uses Vision);
without it a sample's `faces` stays 0 and no aesthetic term is added to the score.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import subprocess
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QImage, QPainter

from . import aesthetics
from . import thumbs
from .render import find_binary

VERSION = 2
GRID_W = 160
GRID_H = 90
COLOR_W = 48
COLOR_H = 27
MAX_SAMPLES = 60


@dataclass
class Sample:
    time: float
    luma: float
    sharpness: float
    motion: float
    color: float
    faces: int = 0


def cache_dir() -> Path:
    return Path(tempfile.gettempdir()) / "editroom-analysis"


def _cache_path(source: Path) -> Path:
    try:
        stat = source.stat()
        stamp = f"{stat.st_mtime_ns}:{stat.st_size}"
    except OSError:
        stamp = "0"
    raw = f"{source.resolve()}|{stamp}|{VERSION}"
    return cache_dir() / f"{hashlib.sha1(raw.encode('utf-8', 'replace')).hexdigest()[:20]}.json"


def _extract(source: Path, step: float, workdir: Path) -> list[Path]:
    """Frames across the file, one every `step` seconds, small and letterboxed."""
    ffmpeg = find_binary("ffmpeg")
    if not ffmpeg:
        return []
    rate = 1.0 / max(step, 0.01)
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
                "-vf",
                (
                    f"fps={rate:.6f},"
                    f"scale={GRID_W}:{GRID_H}:force_original_aspect_ratio=decrease,"
                    f"pad={GRID_W}:{GRID_H}:(ow-iw)/2:(oh-ih)/2:color=black"
                ),
                "-frames:v",
                str(MAX_SAMPLES),
                "-q:v",
                "2",
                "-y",
                str(workdir / "f%05d.jpg"),
            ],
            capture_output=True,
            timeout=300,
            creationflags=flags,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if result.returncode != 0:
        return []
    return sorted(workdir.glob("f*.jpg"))


def _opencv():
    """OpenCV 和它的 Haar 级联：装了才数人脸，没装就当没有（mac 上由 Vision 负责）。"""
    global _CV
    if _CV is not _UNSET:
        return _CV
    try:
        import cv2  # noqa: PLC0415 - 可选依赖，用到时才加载
        import numpy as np  # noqa: PLC0415

        cascade = cv2.CascadeClassifier(
            cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
        )
        _CV = None if cascade.empty() else (cv2, np, cascade)
    except Exception:  # noqa: BLE001 - 缺依赖或模型都按“没有人脸信息”处理
        _CV = None
    return _CV


_UNSET = object()
_CV = _UNSET


def count_faces(image: QImage) -> int:
    """正面人脸个数（Haar 级联，和 Vision 的 faceCount 同类用途）。"""
    tool = _opencv()
    if tool is None:
        return 0
    cv2, np, cascade = tool
    del cv2
    small = image.scaled(
        320, 180, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
    )
    gray = small.convertToFormat(QImage.Format.Format_Grayscale8)
    width, height, stride = gray.width(), gray.height(), gray.bytesPerLine()
    if not width or not height:
        return 0
    pixels = np.frombuffer(bytes(gray.constBits()), dtype=np.uint8)
    if pixels.size < stride * height:
        return 0
    frame = pixels.reshape(height, stride)[:, :width]
    found = cascade.detectMultiScale(frame, scaleFactor=1.15, minNeighbors=5, minSize=(24, 24))
    return 0 if found is None else len(found)


def measure(image: QImage, step: float, index: int, previous: bytes | None) -> tuple[Sample, bytes]:
    """Brightness, Laplacian-variance focus, change since the last frame and colourfulness."""
    small = image.scaled(GRID_W, GRID_H, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
    gray = small.convertToFormat(QImage.Format.Format_Grayscale8)
    raw = bytes(gray.constBits())
    stride = gray.bytesPerLine()

    pixels = [raw[y * stride + x] for y in range(GRID_H) for x in range(GRID_W)]
    luma = sum(pixels) / float(GRID_W * GRID_H) / 255.0

    lap = []
    for y in range(1, GRID_H - 1):
        row = y * GRID_W
        for x in range(1, GRID_W - 1):
            centre = pixels[row + x] * 4
            sides = pixels[row + x - 1] + pixels[row + x + 1] + pixels[row - GRID_W + x] + pixels[row + GRID_W + x]
            lap.append(sides - centre)
    mean = sum(lap) / float(len(lap))
    sharpness = sum((value - mean) ** 2 for value in lap) / float(len(lap))

    if previous is None:
        motion = 0.0
    else:
        difference = sum(abs(a - b) for a, b in zip(pixels, previous))
        motion = difference / float(GRID_W * GRID_H) / 255.0

    # Colourfulness, as Hasler and Süsstrunk measure it.
    tiny = small.scaled(
        COLOR_W, COLOR_H, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation
    )
    rg: list[float] = []
    yb: list[float] = []
    for y in range(COLOR_H):
        for x in range(COLOR_W):
            colour = tiny.pixelColor(x, y)
            r, g, b = float(colour.red()), float(colour.green()), float(colour.blue())
            rg.append(r - g)
            yb.append(0.5 * (r + g) - b)

    def stats(values: list[float]) -> tuple[float, float]:
        average = sum(values) / len(values)
        deviation = math.sqrt(sum((value - average) ** 2 for value in values) / len(values))
        return average, deviation

    mean_rg, sd_rg = stats(rg)
    mean_yb, sd_yb = stats(yb)
    colourfulness = (math.hypot(sd_rg, sd_yb) + 0.3 * math.hypot(mean_rg, mean_yb)) / 110.0

    sample = Sample(
        time=round(index * step, 3),
        luma=round(luma, 4),
        sharpness=round(sharpness, 2),
        motion=round(motion, 4),
        color=round(min(1.5, colourfulness), 4),
        faces=count_faces(image),
    )
    return sample, bytes(pixels)


def analyse(path: str | Path, duration: float, is_image: bool = False) -> dict | None:
    """The whole file's samples, cached on disk (an edited file is looked at again)."""
    source = Path(path) if path else None
    if source is None or not source.is_file():
        return None
    cache = _cache_path(source)
    try:
        if cache.is_file():
            data = json.loads(cache.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("samples"):
                return data
    except (OSError, ValueError):
        pass

    step = 0.0
    samples: list[Sample] = []
    if is_image:
        image = QImage(str(source))
        if image.isNull():
            return None
        sample, _ = measure(image, 0.0, 0, None)
        sample.time = 0.0
        samples = [sample]
        duration = 5.0
    else:
        length = max(0.0, duration)
        if length <= 0.2:
            return None
        step = max(0.25, length / MAX_SAMPLES)
        with tempfile.TemporaryDirectory(prefix="editroom-frames-") as directory:
            frames = _extract(source, step, Path(directory))
            previous: bytes | None = None
            for index, picture in enumerate(frames):
                image = QImage(str(picture))
                if image.isNull():
                    continue
                sample, previous = measure(image, step, index, previous)
                samples.append(sample)
    if not samples:
        return None
    data = {"duration": round(duration, 3), "step": step, "samples": [asdict(sample) for sample in samples]}
    data["aesthetic"] = aesthetics.heuristic(data["samples"])
    try:
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(data), encoding="utf-8")
    except OSError:
        pass
    return data


def percentile(values: list[float], fraction: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(round(fraction * (len(ordered) - 1)))))
    return ordered[index]


def scorer(samples: list[dict]):
    """How good each sample is, with focus and colour measured against all the footage."""
    sharp_log = [math.log1p(sample["sharpness"]) for sample in samples]
    s10 = percentile(sharp_log, 0.1)
    s90 = max(percentile(sharp_log, 0.9), s10 + 1e-6)
    m90 = max(percentile([sample["motion"] for sample in samples], 0.9), 0.02)
    c90 = max(percentile([sample["color"] for sample in samples], 0.9), 0.05)

    def score(sample: dict) -> float:
        sharp = min(1.0, max(0.0, (math.log1p(sample["sharpness"]) - s10) / (s90 - s10)))
        exposure = 1.0 - min(1.0, abs(sample["luma"] - 0.45) / 0.38)
        colour = min(1.0, sample["color"] / c90)
        motion = sample["motion"] / m90
        quality = 0.36 * sharp + 0.20 * exposure + 0.14 * colour
        # 有人脸的镜头更值得留（mac 的美学项在 Windows 上缺席，用这条近似）
        quality += min(0.18, 0.06 * int(sample.get("faces") or 0))
        quality += 0.28
        if motion > 1.1:
            quality -= min(0.3, (motion - 1.1) * 0.3)
        return quality

    return score


def moments(analysis: dict, limit: float, length: float = 2.0, count: int = 5) -> list[dict]:
    """The best moments of about `length` seconds, best first, not overlapping."""
    samples = analysis.get("samples") or []
    if not samples:
        return []
    score = scorer(samples)
    scores = [score(sample) for sample in samples]
    duration = max(float(analysis.get("duration") or 0.0), samples[-1]["time"])
    end = min(duration, limit) if limit > 0 else duration
    span = min(length, end) if end > 0 else length
    found: list[tuple[float, float, int]] = []
    start = 0.0
    while start + span <= end + 1e-6:
        inside = [
            index
            for index, sample in enumerate(samples)
            if start <= sample["time"] <= start + span
        ]
        if inside:
            values = [scores[index] for index in inside]
            quality = sum(values) / len(values) * 0.75 + min(values) * 0.25
            found.append((start, quality, max(samples[index]["faces"] for index in inside)))
        start += 0.25
    picked: list[dict] = []
    for window in sorted(found, key=lambda item: item[1], reverse=True):
        if len(picked) >= count:
            break
        if all(
            window[0] + span <= item["start"] or window[0] >= item["end"] for item in picked
        ):
            picked.append(
                {
                    "start": round(window[0], 3),
                    "end": round(window[0] + span, 3),
                    "score": round(window[1], 3),
                    "faces": window[2],
                }
            )
    return picked


def features(analysis: dict) -> list[str]:
    """Plain picture traits and rough scene tags (no object classifier on Windows)."""
    samples = analysis.get("samples") or []
    if not samples:
        return []
    mean_luma = sum(sample["luma"] for sample in samples) / len(samples)
    mean_colour = sum(sample["color"] for sample in samples) / len(samples)
    peak_motion = max(sample["motion"] for sample in samples)
    mean_sharp = sum(sample["sharpness"] for sample in samples) / len(samples)
    mean_faces = sum(sample.get("faces") or 0 for sample in samples) / len(samples)
    tags = []
    if mean_luma > 0.62:
        tags.append("明亮")
    elif mean_luma < 0.22:
        tags.append("昏暗")
    if mean_colour > 0.45:
        tags.append("鲜艳")
    elif mean_colour < 0.12:
        tags.append("灰淡")
    if peak_motion > 0.08:
        tags.append("运动")
    elif peak_motion < 0.015:
        tags.append("静态")
    if mean_sharp < 40:
        tags.append("偏软")
    # 场景近似：mac 用 Vision 的场景分类，这里按亮度、运动与人脸给出粗标签
    if mean_faces >= 0.8:
        tags.append("有人物")
        if peak_motion < 0.04 and mean_sharp >= 40:
            tags.append("特写")
    if mean_luma < 0.22 and peak_motion < 0.03:
        tags.append("夜景")
    return tags


def look_at(path: str | Path, times: list[float], columns: int = 3, tile: int = 320) -> Path | None:
    """A grid of frames with their times burned in, as one JPEG."""
    source = Path(path) if path else None
    if source is None or not source.is_file() or not times:
        return None
    pictures: list[tuple[float, QImage]] = []
    for moment in times[:12]:
        frame = thumbs.frame(source, moment, height=tile)
        if frame is None:
            continue
        image = QImage(str(frame))
        if not image.isNull():
            pictures.append((moment, image))
    if not pictures:
        return None
    columns = max(1, min(columns, len(pictures)))
    rows = int(math.ceil(len(pictures) / columns))
    canvas = QImage(columns * tile, rows * tile, QImage.Format.Format_RGB32)
    canvas.fill(QColor("#101010"))
    painter = QPainter(canvas)
    for index, (moment, image) in enumerate(pictures):
        x = (index % columns) * tile
        y = (index // columns) * tile
        shown = image.scaled(
            tile,
            tile,
            Qt.AspectRatioMode.KeepAspectRatioByExpanding,
            Qt.TransformationMode.SmoothTransformation,
        )
        left = x - (shown.width() - tile) / 2
        top = y - (shown.height() - tile) / 2
        painter.save()
        painter.setClipRect(QRectF(x, y, tile, tile))
        painter.drawImage(QRectF(left, top, shown.width(), shown.height()), shown)
        painter.restore()
        painter.fillRect(QRectF(x, y + tile - 22, tile, 22), QColor(0, 0, 0, 160))
        painter.setPen(QColor("#FFFFFF"))
        font = QFont()
        font.setPixelSize(13)
        font.setBold(True)
        painter.setFont(font)
        painter.drawText(
            QRectF(x + 8, y + tile - 22, tile - 16, 22),
            int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft),
            f"{moment:.2f}s",
        )
    painter.end()
    key = hashlib.sha1(
        f"{source.resolve()}|{[round(moment, 2) for moment in times]}".encode("utf-8", "replace")
    ).hexdigest()[:12]
    target = Path(tempfile.gettempdir()) / f"editroom-look-{key}.jpg"
    if not canvas.save(str(target), "JPEG", 88):
        return None
    return target
