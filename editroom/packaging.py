"""自动包装：左上角广告水印、贴纸、花字、十首配乐（含躲避人声）。

全部只是往工程里放片段，画出来靠渲染管线；配乐躲避人声在 render 里做侧链压缩。
"""

from __future__ import annotations

import json
import math
import struct
import wave
from pathlib import Path

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetricsF,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPainterPathStroker,
    QPen,
)

from .media import probe_media
from .model import (
    CLIP_AUDIO,
    CLIP_IMAGE,
    CLIP_TEXT,
    TRACK_AUDIO,
    TRACK_VIDEO,
    Clip,
    Project,
    TextSpec,
    Track,
)

ACCENTS = ("#FF4D6D", "#FFB020", "#31C48D", "#4C8DFF", "#B45BFF")

LIBRARY = Path(__file__).resolve().parent.parent / "assets" / "library"
_LIBRARY_FONTS: list[str] | None = None


def font_cache_tag() -> str:
    # 扩字版沿用原族名，索引换版后不能再复用旧字形的图片。
    index = LIBRARY / 'fonts' / 'index.json'
    return str(index.stat().st_mtime_ns) if index.is_file() else 'system'


def library_fonts() -> list[str]:
    """把素材库里的可商用字体注册进 Qt，返回能直接用的字体族名（花字绘制靠这个）。"""
    global _LIBRARY_FONTS
    if _LIBRARY_FONTS is not None:
        return _LIBRARY_FONTS
    from PySide6.QtGui import QFontDatabase

    families: list[str] = []
    index = LIBRARY / "fonts" / "index.json"
    try:
        items = json.loads(index.read_text(encoding="utf-8")).get("items") or []
    except Exception:  # noqa: BLE001 - 没素材库就只用手写字体
        items = []
    for item in items:
        path = LIBRARY / "fonts" / str(item.get("file") or "")
        if not path.is_file():
            continue
        loaded = QFontDatabase.addApplicationFont(str(path))
        names = QFontDatabase.applicationFontFamilies(loaded) if loaded >= 0 else []
        if names:
            families.append(names[0])
        elif item.get("family"):
            families.append(str(item["family"]))
    # 商用素材库字体（commercial_assets）追加注册：索引不存在时自动跳过
    try:
        from . import commercial

        for path in commercial.font_paths():
            loaded = QFontDatabase.addApplicationFont(path)
            names = QFontDatabase.applicationFontFamilies(loaded) if loaded >= 0 else []
            if names and names[0] not in families:
                families.append(names[0])
    except Exception:  # noqa: BLE001 - 商用库不可用时沿用原素材库
        pass
    _LIBRARY_FONTS = families
    return families


def _font_index() -> list[dict]:
    """素材库字体清单（含自研「剪字原生」：kind 为 art 的给花字用）。"""
    try:
        index = LIBRARY / "fonts" / "index.json"
        return list(json.loads(index.read_text(encoding="utf-8")).get("items") or [])
    except Exception:  # noqa: BLE001 - 没索引就当没有
        return []


def art_fonts() -> tuple[str, ...]:
    """艺术字候选（花字用）：自研「剪字原生」花字款优先，其次素材库标题/手写体。"""
    names = library_fonts()
    self_art = tuple(self_fonts("art"))
    preferred = self_art + (
        "ZCOOL KuaiLe", "ZCOOL QingKe HuangYou", "Ma Shan Zheng", "LXGW WenKai",
        "ZCOOL XiaoWei", "Long Cang", "Zhi Mang Xing", "Liu Jian Mao Cao",
    )
    picked = tuple(name for name in preferred if name in names)
    return picked or ("SimHei",)


def subtitle_fonts() -> tuple[str, ...]:
    """自研「剪字原生」20 款的索引族名：烧字幕时把这个名字交给 libass。

    20 款都能当台词字幕用（kind 为 art 的那几款原本给花字，字号小一号也照样清）。
    字幕走 ffmpeg 的 ass 滤镜，libass 只认字体文件里的名字、不认 Qt 注册名，
    所以这里直接读索引里的中文族名（字体文件已在字体目录里留了同名入口）。
    """
    folder = LIBRARY / "fonts"
    out: list[str] = []
    for item in _font_index():
        if str(item.get("kind") or "") not in ("subtitle", "art"):
            continue
        family = str(item.get("family") or "").strip()
        if family and (folder / str(item.get("file") or "")).is_file() and family not in out:
            out.append(family)
    return tuple(out)


_SELF_FONTS: dict[str, list[str]] | None = None


def self_fonts(kind: str | None = None) -> list[str]:
    """自研「剪字原生」字体在 Qt 里的真实族名（按 kind 取：art 给花字，subtitle 给字幕）。

    族名必须用 Qt 注册后回报的那串，索引里的中文名在不同进程/编码下不一定等于它。
    """
    global _SELF_FONTS
    if _SELF_FONTS is None:
        from PySide6.QtGui import QFontDatabase

        _SELF_FONTS = {}
        for item in _font_index():
            if not str(item.get("id") or "").startswith("CTH"):
                continue
            path = LIBRARY / "fonts" / str(item.get("file") or "")
            if not path.is_file():
                continue
            loaded = QFontDatabase.addApplicationFont(str(path))
            names = QFontDatabase.applicationFontFamilies(loaded) if loaded >= 0 else []
            if names:
                _SELF_FONTS.setdefault(str(item.get("kind") or "art"), []).append(names[0])
    if kind is None:
        return [name for group in _SELF_FONTS.values() for name in group]
    return list(_SELF_FONTS.get(kind) or [])


def library_music() -> list[Path]:
    """素材库配乐：优先商用素材库（CC0/CC BY），没有就用内置 CC0 曲库。"""
    import random

    try:
        from . import commercial

        pool = commercial.music_pool()
        if pool:
            return [random.choice(pool)]
    except Exception:  # noqa: BLE001 - 商用库不可用时继续用内置曲库
        pass
    folder = LIBRARY / "music"
    try:
        items = json.loads((folder / "index.json").read_text(encoding="utf-8")).get("items") or []
    except Exception:  # noqa: BLE001 - 没索引就当没有音乐库
        return []
    paths = [
        folder / str(item.get("file"))
        for item in items
        if str(item.get("file")) and (folder / str(item["file"])).is_file()
    ]
    return [random.choice(paths)] if paths else []


def default_caption_font() -> str:
    """台词字幕默认字体：优先素材库里的思源黑体/霞鹜文楷，没有就退回系统雅黑。"""
    names = library_fonts()
    for name in ("Noto Sans CJK SC", "LXGW WenKai", "Microsoft YaHei"):
        if name in names:
            return name
    return "Microsoft YaHei"


def timeline_length(project: Project) -> float:
    """成片实际长度：叠化会把时间线压短，按压短后的长度算。"""
    from . import render

    try:
        length = render.rendered_duration(project)
    except Exception:  # noqa: BLE001 - 空时间线等情况退回原始长度
        length = 0.0
    return length if length > 0 else project.duration


def _overlay_track(project: Project, name: str, *, below: str | None = None) -> Track:
    """最上面一条视频轨（合成时列表里靠前的压在上面）。

    below 给了轨道名就插在那条轨下面一层（装饰件要垫在花字底下）。
    """
    for track in project.video_tracks():
        if track.name == name:
            return track
    track = Track(kind=TRACK_VIDEO, name=name)
    anchor = None
    if below:
        anchor = next((i for i, item in enumerate(project.tracks) if item.name == below), None)
    if anchor is not None:
        project.tracks.insert(anchor + 1, track)
        return track
    index = next((i for i, item in enumerate(project.tracks) if item.is_video), len(project.tracks))
    project.tracks.insert(index, track)
    return track


def order_overlays(project: Project) -> None:
    """固定叠层顺序：水印 > 台词花字 > 装饰花字 > 贴纸 > 装饰件 > 画面。

    轨道是「后建的压在上面」，如果只靠调用顺序，贴纸就会盖住花字、装饰件可能冒到字幕上。
    这里统一排一次，保证任何时候遮挡关系都对（台词字幕是渲染时最后烧录，永远最上层）。
    """
    ranks = {"水印": 0, "花字": 1, "花字装饰": 2, "标签": 3, "贴纸": 4, "装饰": 5}
    videos = [track for track in project.tracks if track.is_video]
    if len(videos) < 2:
        return
    first = next((i for i, track in enumerate(project.tracks) if track.is_video), None)
    if first is None:
        return
    ranked = sorted(videos, key=lambda track: ranks.get(track.name, len(ranks)))
    project.tracks = [track for track in project.tracks if not track.is_video]
    for offset, track in enumerate(ranked):
        project.tracks.insert(first + offset, track)
    for track in ranked:  # 同轨片段不许重叠：渲染按时长串接，重叠会把后面的元素整体推后
        if track.name in ranks:
            settle_track(project, track)


def settle_track(project: Project, track: Track) -> None:
    """把一条轨道上的片段排成不重叠：后一个撞上前一个就整体后移，时长不变。"""
    cursor = 0.0
    for clip in sorted(project.clips_on(track.id), key=lambda item: item.start):
        if clip.start < cursor - 0.01:
            clip.start = cursor
        cursor = max(cursor, clip.start + clip.duration)


def _audio_track(project: Project, name: str) -> Track:
    for track in project.audio_tracks():
        if track.name == name:
            return track
    track = Track(kind=TRACK_AUDIO, name=name)
    project.tracks.append(track)
    return track


def _asset_for(project: Project, path: str | Path, *, kind: str | None = None) -> tuple:
    """把一张图片/一首曲子放进素材库（同路径只进一次）。"""
    resolved = str(Path(path).resolve())
    for asset in project.assets:
        if str(Path(asset.path).resolve()) == resolved:
            return asset
    asset = probe_media(Path(resolved))
    if kind == CLIP_IMAGE:
        asset.kind = CLIP_IMAGE
        asset.has_audio = False
        asset.duration = max(asset.duration, 1.0)
    project.assets.append(asset)
    return asset


def add_watermark(
    project: Project,
    text: str,
    *,
    size: float = 0.030,
    color: str = "#FFFFFF",
    box_color: str = "#000000",
    box_alpha: float = 0.32,
) -> Clip:
    """左上角透明框广告水印，铺满整条时间线。"""
    track = _overlay_track(project, "水印")
    clip = Clip(
        kind=CLIP_TEXT,
        track_id=track.id,
        start=0.0,
        duration=timeline_length(project),
        muted=True,
    )
    clip.text = TextSpec(
        text=text,
        size=size,
        color=color,
        x=0.035,
        y=0.048,
        bold=True,
        box=True,
        box_color=box_color,
        box_alpha=box_alpha,
        align="left",
    )
    project.clips.append(clip)
    return clip


def _sticker_font(pixel_size: int) -> QFont:
    """贴纸上的字用系统里的中文字体，找不到就加载 msyh.ttc。"""
    from PySide6.QtGui import QFontDatabase

    families = set(QFontDatabase.families())
    for name in ("Microsoft YaHei UI", "Microsoft YaHei", "SimHei", "Noto Sans CJK SC", "PingFang SC"):
        if name in families:
            font = QFont(name)
            break
    else:
        installed = QFontDatabase.addApplicationFont(r"C:\Windows\Fonts\msyh.ttc")
        names = QFontDatabase.applicationFontFamilies(installed) if installed >= 0 else []
        font = QFont(names[0]) if names else QFont()
    font.setBold(True)
    font.setPixelSize(pixel_size)
    return font


def _flower_font(pixel_size: int, family: str | None = None) -> QFont:
    """花字专用字体：按语义挑字体，优先 assets/fonts 里的免费商用字体。"""
    from PySide6.QtGui import QFontDatabase

    if family and family in self_fonts():
        font = QFont(family)
        font.setPixelSize(pixel_size)
        font.setBold(True)
        return font
    folder = Path(__file__).resolve().parent.parent / "assets" / "fonts"
    files = {
        "ZCOOL QingKe HuangYou": "ZCOOLQingKeHuangYou-Regular.ttf",
        "ZCOOL KuaiLe": "ZCOOLKuaiLe-Regular.ttf",
        "ZCOOL XiaoWei": "ZCOOLXiaoWei-Regular.ttf",
        "Ma Shan Zheng": "MaShanZheng-Regular.ttf",
        "Long Cang": "LongCang-Regular.ttf",
    }
    order = ([family] if family in files else []) + [name for name in files if name != family]
    for name in order:
        path = folder / files[name]
        if not path.is_file() or path.stat().st_size < 1000:
            continue
        installed = QFontDatabase.addApplicationFont(str(path))
        families = QFontDatabase.applicationFontFamilies(installed) if installed >= 0 else []
        if families:
            font = QFont(families[0])
            font.setBold(True)
            font.setPixelSize(pixel_size)
            probe = QPainterPath()
            probe.addText(0, 0, font, "招牌")
            if probe.boundingRect().width() > 10:  # 这个字体真能出中文
                return font
    # 退而用系统里的真粗体（合成粗体在视频里会发虚）
    for path in ("C:/Windows/Fonts/msyhbd.ttc", "C:/Windows/Fonts/Dengb.ttf"):
        if not Path(path).is_file():
            continue
        installed = QFontDatabase.addApplicationFont(path)
        families = QFontDatabase.applicationFontFamilies(installed) if installed >= 0 else []
        if families:
            font = QFont(families[0])
            font.setBold(True)
            font.setPixelSize(pixel_size)
            return font
    return _sticker_font(pixel_size)


def _shade(colour: str, factor: float) -> QColor:
    """同色系亮一点 / 暗一点（渐变用）。"""
    value = QColor(colour)
    return value.lighter(int(100 * factor)) if factor >= 1 else value.darker(int(100 / factor))


def _lum(colour: str | QColor) -> float:
    """感知亮度 0–255，用来判断这个颜色上该放白字还是黑字。"""
    value = QColor(colour)
    return 0.299 * value.red() + 0.587 * value.green() + 0.114 * value.blue()


def _contrast_text(colour: str | QColor, ratio: float = 128.0) -> str:
    """底色上能看清的字色：浅底给近黑，深底给白。"""
    return "#141414" if _lum(colour) >= ratio else "#FFFFFF"


def _edge_for(fill: str | QColor) -> str:
    """纯字描边色：亮字配深边，暗字配白边，保证压在任意画面上都有轮廓。"""
    return "#121212" if _lum(fill) >= 96.0 else "#FFFFFF"


def flower_png(
    text: str,
    folder: str | Path,
    *,
    colour: str = "#FFD640",
    outline: str = "#FFFFFF",
    height: int = 300,
    shape: str = "plain",
    font_name: str | None = None,
    text_colour: str | None = None,
) -> Path:
    """花字：plain 渐变字 / banner 斜横幅 / box 圆角块 / burst 爆炸框，粗白边保证可读。"""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    safe = "".join(char if char.isalnum() else "_" for char in text)[:24] or "flower"
    tag = (text_colour or "auto").lstrip("#")
    edge_tag = (outline or "auto").lstrip("#")
    font_tag = "".join(ch for ch in (font_name or "") if ch.isalnum()) or "auto"
    path = (
        folder
        / f"flower_{safe}_{shape}_{colour.lstrip('#')}_{tag}_{edge_tag}_{height}_{font_tag}_{font_cache_tag()}_v8.png"
    )
    if path.exists() and path.stat().st_size > 1024:
        return path

    boxed = shape in ("banner", "box", "burst")
    stroke = height * (0.075 if boxed else 0.07)
    if shape == "banner":
        pad = stroke * 1.8 + height * 0.26  # 横幅贴着字，左右各留一圈白边
    elif shape == "box":
        pad = stroke * 1.8 + height * 0.12
    elif shape == "burst":
        pad = stroke * 1.8 + height * 0.26  # 爆炸齿要留位置
    else:
        pad = stroke * 2.4 + height * 0.16
    font = _flower_font(int(height * 0.72), font_name)
    probe = QPainterPath()
    probe.addText(0, 0, font, text)
    text_width = probe.boundingRect().width()
    if text_width < height * 0.05:  # 字体没取出字形（ttc 偶发），退回系统黑体
        font = _sticker_font(int(height * 0.72))
        probe = QPainterPath()
        probe.addText(0, 0, font, text)
        text_width = probe.boundingRect().width()
    if text_width < height * 0.05:
        text_width = height * 0.9 * max(1, len(text))  # 最后兜底：按字数估宽
    width = int(text_width + pad * 2)
    total = int(height + pad * 2)

    image = QImage(max(8, width), max(8, total), QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

    glyphs = QPainterPath()
    glyphs.addText(0, 0, font, text)
    bounds = glyphs.boundingRect()
    offset_x = (image.width() - bounds.width()) / 2 - bounds.left()
    offset_y = (image.height() - bounds.height()) / 2 - bounds.top()
    glyphs.translate(offset_x, offset_y)

    stroker = QPainterPathStroker()
    stroker.setWidth(stroke * 2)
    stroker.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    stroke_shape = stroker.createStroke(glyphs)

    # 有底样式：先铺一层彩色块（斜横幅 / 圆角块 / 爆炸框）
    if boxed:
        margin = stroke * 1.7
        plate = QPainterPath()
        if shape == "banner":
            skew = total * 0.16
            plate.moveTo(margin + skew, margin)
            plate.lineTo(image.width() - margin, margin)
            plate.lineTo(image.width() - margin - skew, image.height() - margin)
            plate.lineTo(margin, image.height() - margin)
            plate.closeSubpath()
        elif shape == "box":
            radius = total * 0.22
            plate.addRoundedRect(
                QRectF(margin, margin, image.width() - margin * 2, image.height() - margin * 2),
                radius,
                radius,
            )
        else:  # burst：16 齿爆炸框
            centre_x, centre_y = image.width() / 2, image.height() / 2
            reach_x, reach_y = image.width() / 2 - margin, image.height() / 2 - margin
            spikes = 16
            for index in range(spikes * 2):
                angle = math.pi * index / spikes
                reach = 1.0 if index % 2 == 0 else 0.84
                point_x = centre_x + math.cos(angle) * reach_x * reach
                point_y = centre_y + math.sin(angle) * reach_y * reach
                if index == 0:
                    plate.moveTo(point_x, point_y)
                else:
                    plate.lineTo(point_x, point_y)
            plate.closeSubpath()

        painter.save()
        painter.translate(0, height * 0.04)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(0, 0, 0, 80))
        painter.drawPath(plate)
        painter.restore()

        gradient = QLinearGradient(0, margin, image.width(), image.height())
        gradient.setColorAt(0.0, QColor(_shade(colour, 1.28)))
        gradient.setColorAt(1.0, QColor(_shade(colour, 0.80)))
        plate_edge = outline if outline else ("#2A2A2A" if _lum(colour) >= 200 else "#FFFFFF")
        painter.setPen(
            QPen(
                QColor(plate_edge),
                stroke * 1.5,
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
                Qt.PenJoinStyle.RoundJoin,
            )
        )
        painter.setBrush(gradient)
        painter.drawPath(plate)

        # 底色块上的字按块颜色取反差色：浅块用近黑字，深块用白字
        ink = text_colour or _contrast_text(colour)
        if text_colour and abs(_lum(ink) - _lum(colour)) < 80:
            ink = _contrast_text(colour)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(ink))
        painter.drawPath(glyphs)
        painter.end()
        image.save(str(path))
        _write_flower_meta(path, bounds, image)
        return path

    # 投影：描边形状向下偏一点，半透明
    painter.save()
    painter.translate(0, height * 0.035)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(0, 0, 0, 70))
    painter.drawPath(stroke_shape)
    painter.restore()

    # 双层描边：外圈一层深色细线（浅底上也分得出轮廓），里面一圈彩色描边（蓝边/绿边…）
    edge = outline or _edge_for(colour)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor("#101010"))
    painter.drawPath(stroke_shape)
    band = QPainterPathStroker()
    band.setWidth(stroke * 1.45)
    band.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setBrush(QColor(edge))
    painter.drawPath(band.createStroke(glyphs))

    if text_colour:  # 白字 + 彩色描边的花字：纯色填充
        painter.setBrush(QColor(text_colour))
    else:
        gradient = QLinearGradient(0, bounds.top(), 0, bounds.bottom())
        gradient.setColorAt(0.0, QColor(_shade(colour, 1.45)))
        gradient.setColorAt(0.55, QColor(colour))
        gradient.setColorAt(1.0, QColor(_shade(colour, 0.74)))
        painter.setBrush(gradient)
    painter.drawPath(glyphs)
    painter.end()
    image.save(str(path))
    _write_flower_meta(path, bounds, image)
    return path


def _write_flower_meta(path: Path, bounds, image: QImage) -> None:
    """记下字在 PNG 里占多大，摆装饰时要贴着字而不是贴着透明边。"""
    import json

    meta = path.with_suffix(".json")
    try:
        meta.write_text(
            json.dumps(
                {
                    "text_w": round(bounds.width() / image.width(), 4),
                    "text_h": round(bounds.height() / image.height(), 4),
                }
            ),
            encoding="utf-8",
        )
    except OSError:
        pass


def flower_text_fraction(png: str | Path) -> tuple[float, float]:
    """读花字 PNG 旁边的 meta，拿不到就按经验值。"""
    import json

    meta = Path(png).with_suffix(".json")
    try:
        data = json.loads(meta.read_text(encoding="utf-8"))
        return float(data["text_w"]), float(data["text_h"])
    except (OSError, ValueError, KeyError):
        return 0.9, 0.55


def label_png(
    text: str,
    folder: str | Path,
    *,
    colour: str = "#FF4D4F",
    height: int = 300,
    text_colour: str = "#FFFFFF",
) -> Path:
    """带尖角的标签贴纸（人均 / 停车 / 老店这类信息补位），宽度跟着文字走。"""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    safe = "".join(char if char.isalnum() else "_" for char in text)[:24] or "label"
    tag = text_colour.lstrip("#")
    path = folder / f"label_{safe}_{colour.lstrip('#')}_{tag}_{height}_v3.png"
    if path.exists() and path.stat().st_size > 512:
        return path

    font = _sticker_font(int(height * 0.34))
    text_width = QFontMetricsF(font).horizontalAdvance(text)
    width = int(max(height * 1.05, text_width + height * 0.55))
    image = QImage(width, height, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    body = QRectF(width * 0.045, height * 0.06, width * 0.91, height * 0.58)
    shape = QPainterPath()
    shape.addRoundedRect(body, height * 0.16, height * 0.16)
    tail = QPainterPath()
    tail.moveTo(width * 0.36, body.bottom() - 2)
    tail.lineTo(width * 0.46, height * 0.95)
    tail.lineTo(width * 0.58, body.bottom() - 2)
    tail.closeSubpath()
    shape = shape.united(tail)

    painter.save()  # 投影：压在任何背景上都立得住
    painter.translate(0, height * 0.035)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(0, 0, 0, 70))
    painter.drawPath(shape)
    painter.restore()

    painter.setBrush(QColor(colour))
    painter.setPen(QPen(QColor("#FFFFFF"), max(2.0, height * 0.035)))
    painter.drawPath(shape)

    glyphs = QPainterPath()  # 按字形真实包围盒居中，不靠字体基线，字永远在框里
    glyphs.addText(0, 0, font, text)
    bounds = glyphs.boundingRect()
    if bounds.width() > 1 and bounds.height() > 1:
        fit = min(body.width() * 0.84 / bounds.width(), body.height() * 0.60 / bounds.height())
        painter.save()
        painter.translate(body.center())
        painter.scale(fit, fit)
        painter.translate(-bounds.center())
        painter.fillPath(glyphs, QColor(text_colour))
        painter.restore()
    painter.end()
    image.save(str(path))
    return path


def add_label(
    project: Project,
    png: str | Path,
    at: float,
    length: float,
    *,
    x: float = 0.0,
    y: float = 0.0,
    width: float = 0.30,
) -> Clip:
    """标签独立成轨，避免跟贴纸同时出现时被顺延到下一句。"""
    track = _overlay_track(project, "标签")
    asset = _asset_for(project, png, kind=CLIP_IMAGE)
    clip = Clip(
        asset_id=asset.id,
        kind=CLIP_IMAGE,
        track_id=track.id,
        start=max(0.0, at),
        duration=max(0.6, length),
    )
    clip.transform.scale = max(0.08, width)
    clip.transform.x = x
    clip.transform.y = y
    clip.fade_in = 0.22
    clip.fade_out = 0.24
    project.clips.append(clip)
    return clip


def add_flower_image(
    project: Project,
    png: str | Path,
    at: float,
    length: float,
    *,
    width: float = 0.62,
    y: float = 0.30,
    x: float = 0.0,
    track_name: str = "花字",
) -> Clip:
    """渐变花字按图片上屏：width 是画面宽度占比，y/x 是画布位置。"""
    track = _overlay_track(project, track_name)
    asset = _asset_for(project, png, kind=CLIP_IMAGE)
    clip = Clip(
        asset_id=asset.id,
        kind=CLIP_IMAGE,
        track_id=track.id,
        start=max(0.0, at),
        duration=max(0.3, length),
    )
    clip.transform.scale = max(0.05, width)
    clip.transform.y = y - 0.5
    clip.transform.x = x
    clip.fade_in = 0.18
    clip.fade_out = 0.22
    project.clips.append(clip)
    return clip


def add_sticker(
    project: Project,
    png: str | Path,
    at: float,
    length: float,
    *,
    x: float = 0.0,
    y: float = 0.0,
    scale: float = 0.26,
) -> Clip:
    """一张贴纸：at 起 length 秒，x/y 是相对画布中心的偏移，scale 是画面宽度占比。"""
    track = _overlay_track(project, "贴纸")
    asset = _asset_for(project, png, kind=CLIP_IMAGE)
    clip = Clip(
        asset_id=asset.id,
        kind=CLIP_IMAGE,
        track_id=track.id,
        start=max(0.0, at),
        duration=max(0.2, length),
    )
    clip.transform.scale = scale
    clip.transform.x = x
    clip.transform.y = y
    clip.fade_in = 0.28
    clip.fade_out = 0.32
    project.clips.append(clip)
    return clip


def decor_png(source: str | Path, colour: str, folder: str | Path) -> Path:
    """手绘装饰染色 + 深色投影：白线在亮背景、深色在暗背景上都看得见。"""
    source = Path(source)
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"decor_{source.stem}_{colour.lstrip('#')}.png"
    if path.exists() and path.stat().st_size > 512:
        return path
    base = QImage(str(source))
    if base.isNull():
        return source
    base = base.convertToFormat(QImage.Format.Format_ARGB32)

    def tinted(value: str) -> QImage:
        image = base.copy()
        painter = QPainter(image)
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
        painter.fillRect(image.rect(), QColor(value))
        painter.end()
        return image

    margin = max(4, int(max(base.width(), base.height()) * 0.07))
    canvas = QImage(base.width() + 2 * margin, base.height() + 2 * margin, QImage.Format.Format_ARGB32)
    canvas.fill(Qt.GlobalColor.transparent)
    painter = QPainter(canvas)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setOpacity(0.38)  # 先落一层淡黑投影，压在任何背景上都有边
    painter.drawImage(margin, margin + margin // 2, tinted("#000000"))
    painter.setOpacity(1.0)
    painter.drawImage(margin, margin, tinted(colour))
    painter.end()
    canvas.save(str(path))
    return path


def add_decor(
    project: Project,
    png: str | Path,
    at: float,
    length: float,
    *,
    x: float = 0.0,
    y: float = 0.0,
    scale: float = 0.14,
) -> Clip:
    """装饰件（云朵/虚线圈/下划线/星芒）：垫在花字下面一层，压不到字上。"""
    track = _overlay_track(project, "装饰", below="花字")
    asset = _asset_for(project, png, kind=CLIP_IMAGE)
    clip = Clip(
        asset_id=asset.id,
        kind=CLIP_IMAGE,
        track_id=track.id,
        start=max(0.0, at),
        duration=max(0.2, length),
    )
    clip.transform.scale = scale
    clip.transform.x = x
    clip.transform.y = y
    clip.fade_in = 0.22
    clip.fade_out = 0.26
    project.clips.append(clip)
    return clip


def add_flower_word(
    project: Project,
    text: str,
    at: float,
    length: float = 2.4,
    *,
    y: float = 0.64,
    size: float = 0.10,
    color: str = "#FFD640",
    outline: str = "#141414",
) -> Clip:
    """花字：大号描边标题字，按时间点弹出来（一行放不下时自动收字号）。"""
    track = _overlay_track(project, "花字")
    height = max(1, project.height)
    room = 0.86 * max(1, project.width) / max(1, len(text))
    fitted = min(size, room / height)
    clip = Clip(
        kind=CLIP_TEXT,
        track_id=track.id,
        start=max(0.0, at),
        duration=max(0.4, length),
        muted=True,
    )
    clip.text = TextSpec(
        text=text,
        size=fitted,
        color=color,
        x=0.5,
        y=y,
        bold=True,
        box=False,
        outline=True,
        outline_color=outline,
    )
    clip.fade_in = 0.25
    clip.fade_out = 0.3
    project.clips.append(clip)
    return clip


def _bed_samples(index: int, seconds: float, rate: int = 44100) -> list[tuple[float, float]]:
    """一首免版权的合成配乐床：不同调、不同速度的和弦铺底加轻鼓点。"""
    tempo = 72 + (index * 7) % 42
    beat = 60.0 / tempo
    bar = beat * 4
    root = 220.0 * 2 ** (((index * 3) % 12) / 12.0)
    third = 3 if index % 2 == 0 else 4
    fifth = 7 if index % 3 else 6
    chord = (0.0, float(third), float(fifth))
    total = int(seconds * rate)
    loop = int(round(2 * bar * rate))
    out: list[tuple[float, float]] = []
    for sample in range(total):
        position = sample % loop
        t = position / rate
        swell = 0.55 + 0.45 * math.sin(2 * math.pi * t / (2 * bar))
        left = 0.0
        right = 0.0
        for order, offset in enumerate(chord):
            frequency = root * 2 ** (offset / 12.0)
            phase = 2 * math.pi * frequency * t + order * 0.35
            left += math.sin(phase)
            right += math.sin(phase + 0.4)
        left = left / len(chord) * 0.20 * swell
        right = right / len(chord) * 0.20 * swell
        # 每拍的软底鼓
        kick_phase = t % beat
        kick = math.exp(-kick_phase * 26.0) * math.sin(2 * math.pi * (68 - 42 * kick_phase) * kick_phase)
        # 反拍上的轻 hi-hat
        hat_phase = (t + beat / 2) % beat
        hat = math.exp(-hat_phase * 60.0) * 0.12
        left += kick * 0.16 + hat * 0.5
        right += kick * 0.16 + hat
        out.append((left * 0.55, right * 0.55))
    return out


def write_beds(folder: str | Path, count: int = 10, seconds: float = 30.0) -> list[Path]:
    """生成 count 首配乐（各自 30 秒），已经存在的直接复用。"""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    paths: list[Path] = []
    for index in range(count):
        path = folder / f"bed_{index + 1:02d}.wav"
        if not (path.exists() and path.stat().st_size > 1024):
            samples = _bed_samples(index, seconds)
            with wave.open(str(path), "w") as handle:
                handle.setnchannels(2)
                handle.setsampwidth(2)
                handle.setframerate(44100)
                frames = bytearray()
                for left, right in samples:
                    frames.extend(
                        struct.pack(
                            "<hh",
                            int(max(-1.0, min(1.0, left)) * 32767),
                            int(max(-1.0, min(1.0, right)) * 32767),
                        )
                    )
                handle.writeframes(bytes(frames))
        paths.append(path)
    return paths


def add_music_playlist(
    project: Project,
    songs: list[str | Path],
    *,
    gain_db: float = -17.0,
    fade: float = 1.2,
    track_name: str = "配乐",
) -> list[Clip]:
    """把若干首曲子首尾相接铺满整条时间线，交界处各自淡入淡出。"""
    track = _audio_track(project, track_name)
    total = timeline_length(project)
    fps = max(1.0, project.fps)
    clips: list[Clip] = []
    cursor = 0.0
    for path in songs:
        if cursor >= total - 0.3:
            break
        asset = _asset_for(project, path, kind=CLIP_AUDIO)
        start = round(cursor * fps) / fps
        length = round(min(asset.duration, total - cursor) * fps) / fps
        if length < 0.5:
            continue
        clip = Clip(
            asset_id=asset.id,
            kind=CLIP_AUDIO,
            track_id=track.id,
            start=start,
            duration=length,
            source_start=0.0,
            gain_db=gain_db,
        )
        clip.fade_in = min(fade, length / 4)
        clip.fade_out = min(fade, length / 4)
        project.clips.append(clip)
        clips.append(clip)
        cursor = start + length
    return clips
