"""1000 套花字库：按口播词渲染「多字槽排版 + 矢量装饰」的花字 PNG。

素材在 assets/library/flowers：templates/*.json 是排版（每个字槽的字体、字号、填充、描边、
旋转、中心点），decor/*.png 是装饰笔画。库里只存排版，不带文字，所以任何同字数的口播词都能套。
底色用库内原配色。
"""

from __future__ import annotations

import hashlib
import json
import random
import re
from pathlib import Path

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontDatabase,
    QImage,
    QPainter,
    QPainterPath,
    QPainterPathStroker,
    QPixmap,
    QTransform,
)

from .packaging import font_cache_tag

LIB = Path(__file__).resolve().parent.parent / "assets" / "library" / "flowers"
_INDEX: list[dict] | None = None
_TEMPLATES: dict[str, dict] = {}
_FAMILIES: set[str] | None = None


def _index() -> list[dict]:
    global _INDEX
    if _INDEX is None:
        try:
            data = json.loads((LIB / "index.json").read_text(encoding="utf-8"))
            _INDEX = list(data.get("assets") or [])
        except Exception:  # noqa: BLE001 - 没装花字库就当没有
            _INDEX = []
    return _INDEX


def _template(asset_id: str) -> dict | None:
    if asset_id in _TEMPLATES:
        return _TEMPLATES[asset_id]
    item = next((row for row in _index() if row["id"] == asset_id), None)
    if item is None:
        return None
    try:
        data = json.loads((LIB / item["template"]).read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - 模板文件缺了就跳过这套
        return None
    _TEMPLATES[asset_id] = data
    return data


def _families() -> set[str]:
    global _FAMILIES
    if _FAMILIES is None:
        from . import packaging

        packaging.library_fonts()  # 先把素材库字体注册进去，无界面进程也能拿到字族名
        _FAMILIES = set(QFontDatabase.families())
    return _FAMILIES


def _font(family: str, weight: int, pixel: float) -> QFont:
    """库里写的字体名映射到本机可用字体；缺字体就回退自研花字字体 / 思源黑体。"""
    installed = _families()
    name = family if family in installed else None
    if name is None:
        from . import packaging

        guesses = (*packaging.art_fonts(), "Noto Sans CJK SC", "Noto Sans SC",
                   "Source Han Sans SC", "Microsoft YaHei")
        name = next((guess for guess in guesses if guess in installed), None)
    font = QFont(name or "Microsoft YaHei")
    font.setPixelSize(max(8, int(round(pixel))))
    font.setBold(weight >= 600)
    return font


def _single_slot(row: dict) -> bool:
    """整套排版只有一个字槽、字也占得够大：整词一行连排，不会拆成 2+2 或缩成小字。"""
    template = _template(row["id"])
    if template is None:
        return False
    slots = [slot for slot in (template.get("slots") or []) if str(slot.get("text") or "")]
    if len(slots) != 1:
        return False
    canvas_w, canvas_h = template.get("canvas") or [1200, 620]
    box = template.get("content_bbox") or [0, 0, canvas_w, canvas_h]
    box_h = max(1.0, float(box[3]) - float(box[1]))
    return float(slots[0].get("font_size_px") or 0) / box_h >= 0.35


def _candidates(phrase: str) -> list[dict]:
    rows = [row for row in _index() if row.get("chars") == len(phrase)]
    if not rows:
        return []
    words = [phrase[index : index + 2] for index in range(max(0, len(phrase) - 1))]
    scored: list[tuple[int, dict]] = []
    for row in rows:
        haystack = " ".join(
            str(row.get(key) or "") for key in ("name", "category", "semantic", "layout")
        )
        score = sum(2 for word in words if word and word in haystack)
        if row.get("name") == phrase:
            score += 8
        elif phrase in str(row.get("name") or ""):
            score += 4
        scored.append((score, row))
    best = max(score for score, _ in scored)
    top = [row for score, row in scored if score == best and score > 0]
    pool = top or [row for _, row in scored]
    pool.sort(key=lambda row: row["id"])
    # 4 字词优先连排：多字槽常把 4 字拆成大小不一的 2+2，读起来散；同字数里没有连排才退回原池
    if len(phrase) == 4:
        flat = [row for row in pool if _single_slot(row)]
        if not flat:
            flat = [row for row in rows if _single_slot(row)]
        if flat:
            flat.sort(key=lambda row: row["id"])
            pool = flat
    return pool


def headline(phrase: str, folder: Path, *, family: str, edge: str, mark: str,
             price: bool, avoid: set[str], template: dict | None = None) -> tuple[Path, str]:
    """自动出片保留库里的装饰笔画和角度，正文按实际字面重排，避免空槽把词拆开。"""
    number = re.search(r"\d+(?:[.~～至到-]\d+)*(?:块\d+)?", phrase)
    pool = [] if number or template else _candidates(phrase)
    fresh = [row for row in pool if row['id'] not in avoid] or pool
    seed = int(hashlib.sha1(phrase.encode()).hexdigest()[:8], 16)
    design = template or (fresh[seed % len(fresh)] if fresh else {})
    asset_id = str(design.get('id') or '')
    digest = hashlib.sha1(f'{phrase}|{asset_id}|{family}|{edge}|{mark}|{price}|3|{font_cache_tag()}'.encode()).hexdigest()[:14]
    target = folder / f'headline_{digest}.png'
    if target.is_file():
        return target, asset_id
    folder.mkdir(parents=True, exist_ok=True)
    slots = (_template(asset_id) or {}).get('slots') if pool else None
    tilt = float(slots[0].get('rotation_deg') or 0) if slots else -3
    tilt = max(-4, min(0, tilt))
    # 价格整串放大，品名只强调修饰词；普通短词保持完整白字。
    focus = number or re.search(r'^(?:鲜切|现切|手工|招牌|带皮|浓郁|百香果|酸菜|清汤|限时|特价)|(?:紧实|爆汁|鲜嫩|酥脆|纹理)$', phrase)
    begin, end = focus.span() if focus else (0, 0)
    parts = []
    outline = QPainterPath()
    for run, accent in ((phrase[:begin], False), (phrase[begin:end], True), (phrase[end:], False)):
        if not run:
            continue
        numeric = bool(number and accent)
        font = _font(family, 400, 156 if price and numeric else 120)
        for text in ([run] if numeric else run):
            glyph = QPainterPath()
            glyph.addText(QPointF(0, 0), font, text)
            box = glyph.boundingRect()
            x = outline.boundingRect().right() + (14 if numeric else 10) if parts else 0
            glyph.translate(x - box.left(), -box.center().y())
            outline.addPath(glyph)
            parts.append((glyph, mark if accent else '#FFFFFF'))
    bounds = outline.boundingRect()
    transform = QTransform().rotate(tilt)
    frame = transform.mapRect(bounds.adjusted(-22, -18, 22, 40))
    image = QImage(int(frame.width() * 2) + 2, int(frame.height() * 2) + 2, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.transparent)
    p = QPainter(image)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    p.scale(2, 2)
    p.translate(-frame.x(), -frame.y())
    p.rotate(tilt)
    p.setPen(Qt.PenStyle.NoPen)
    ink = QColor(edge)
    deep = ink.darker(245)
    stroker = QPainterPathStroker()
    stroker.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    # 先统一铺底再填字，后一个字的描边不会吃掉前一个字的笔画。
    for width, dy, colour in ((23, 6, deep), (18, 0, ink.darker(125))):
        stroker.setWidth(width)
        p.fillPath(stroker.createStroke(outline).translated(0, dy), colour)
    for path, fill in parts:
        stroker.setWidth(2.5)
        p.fillPath(stroker.createStroke(path), QColor(fill))
        p.fillPath(path, QColor(fill))
    if price or template or focus:
        # 一笔托住重点词，不截取模板底图，避免缩小后留下零碎细线。
        emphasis = QPainterPath()
        for path, fill in parts:
            if fill == mark:
                emphasis.addPath(path)
        area = emphasis.boundingRect() if not emphasis.isEmpty() else bounds
        left, right = area.left() - 6, area.right() + 6
        middle = (left + right) / 2
        y = bounds.bottom() + 23
        swoosh = QPainterPath(QPointF(left, y + 10))
        swoosh.quadTo(middle, y - 13, right, y - 2)
        swoosh.quadTo(middle, y + 1, left + 5, y + 14)
        swoosh.closeSubpath()
        stroker.setWidth(5)
        p.fillPath(stroker.createStroke(swoosh), deep)
        p.fillPath(swoosh, QColor(mark))
    p.end()
    image.save(str(target))
    return target, asset_id


def render(
    phrase: str,
    folder: str | Path,
    *,
    height: int = 320,
    avoid: set[str] | None = None,
) -> tuple[Path, str] | None:
    """给这句口播词渲染一张花字图；没有同字数的设计就返回 None（调用方回退自绘）。"""
    phrase = (phrase or "").strip()
    if not 2 <= len(phrase) <= 8:
        return None
    pool = _candidates(phrase)
    if not pool:
        return None
    avoid = avoid or set()
    fresh = [row for row in pool if row["id"] not in avoid]
    row = random.choice(fresh or pool)
    template = _template(row["id"])
    if template is None:
        return None
    slots = template.get("slots") or []
    if sum(len(str(slot.get("text") or "")) for slot in slots) != len(phrase):
        return None

    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    digest = hashlib.md5(f"{phrase}|v2|{font_cache_tag()}".encode("utf-8")).hexdigest()[:10]
    target = folder / f"lib_{row['id']}_{digest}_{height}.png"
    if target.exists() and target.stat().st_size > 0:
        return target, row["id"]

    canvas_w, canvas_h = template.get("canvas") or [1200, 620]
    left, top, right, bottom = template.get("content_bbox") or [0, 0, canvas_w, canvas_h]
    # 内容框留 6% 余量：槽位是按设计字面算的，我们替换文字后字宽会变，不留边容易被裁掉
    pad_x = (right - left) * 0.06
    pad_y = (bottom - top) * 0.06
    left = max(0, left - pad_x)
    top = max(0, top - pad_y)
    right = min(canvas_w, right + pad_x)
    bottom = min(canvas_h, bottom + pad_y)
    box_w, box_h = max(1, right - left), max(1, bottom - top)
    scale = height / box_h
    image = QImage(int(round(box_w * scale)), int(round(height)), QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    painter.scale(scale, scale)
    painter.translate(-left, -top)

    decor = LIB / str(row.get("decor") or "")
    if decor.is_file():
        pixmap = QPixmap(str(decor))
        if not pixmap.isNull():
            painter.drawPixmap(QPointF(0, 0), pixmap.scaled(canvas_w, canvas_h, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation))

    offset = 0
    for slot in slots:
        size = len(str(slot.get("text") or ""))
        piece = phrase[offset : offset + size]
        offset += size
        if not piece:
            continue
        font = _font(str(slot.get("font_family") or ""), int(slot.get("font_weight") or 700), float(slot.get("font_size_px") or 100))
        painter.setFont(font)
        metrics = painter.fontMetrics()
        path = QPainterPath()
        advance = metrics.horizontalAdvance(piece)
        baseline = metrics.ascent() / 2  # 让文字视觉中心落在槽中心
        path.addText(QPointF(-advance / 2, baseline), font, piece)
        bounds = path.boundingRect()
        path.translate(-bounds.center().x(), -bounds.center().y())

        stroke_width = float(slot.get("stroke_px") or 0)
        stroke_colour = slot.get("stroke")
        fill_colour = slot.get("fill")
        cx, cy = (slot.get("center_px") or [canvas_w / 2, canvas_h / 2])[:2]

        painter.save()
        painter.translate(float(cx), float(cy))
        painter.rotate(float(slot.get("rotation_deg") or 0))
        painter.setPen(Qt.PenStyle.NoPen)
        if stroke_colour and stroke_width > 0:
            stroker = QPainterPathStroker()
            stroker.setWidth(stroke_width * 2)  # 库里的 stroke 是单边宽度
            stroker.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            painter.setBrush(QColor(str(stroke_colour)))
            painter.drawPath(stroker.createStroke(path))
        if not slot.get("hollow") and fill_colour:
            painter.setBrush(QColor(str(fill_colour)))
            painter.drawPath(path)
        painter.restore()

    painter.end()
    # 统一加一层很淡的投影：库内配色偏浅的设计压在天空、白墙上容易看不清，
    # 投影只加暗边不改原配色，观感基本不变
    image = _with_shadow(image)
    image.save(str(target))
    return target, row["id"]


def _with_shadow(image: QImage, alpha: int = 96) -> QImage:
    """复制一层染黑并下移的剪影垫在底下，给浅色花字兜底对比度。"""
    from PySide6.QtGui import QPainter as _Painter

    width, height = image.width(), image.height()
    offset = max(2, int(round(height * 0.012)))
    shadow = QImage(image.size(), QImage.Format.Format_ARGB32)
    shadow.fill(Qt.GlobalColor.transparent)
    painter = _Painter(shadow)
    painter.drawImage(0, 0, image)
    painter.setCompositionMode(_Painter.CompositionMode.CompositionMode_SourceIn)
    painter.fillRect(shadow.rect(), QColor(0, 0, 0, alpha))
    painter.end()

    out = QImage(width, height + offset, QImage.Format.Format_ARGB32)
    out.fill(Qt.GlobalColor.transparent)
    painter = _Painter(out)
    painter.setRenderHint(_Painter.RenderHint.SmoothPixmapTransform, True)
    painter.drawImage(0, offset, shadow)
    painter.drawImage(0, 0, image)
    painter.end()
    return out
