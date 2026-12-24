"""开源模板库（D:\\设计\\模板库）接入层：12 套「花字 + 贴纸」成套样式。

每套模板自带主字/副标文案、字体、填充色、描边色与重点色，还有一张配套贴纸的名字。
库里只存样式不存成片，所以任何同类型的口播词都能套；模板贴纸文件本身缺失，
贴纸按名字去现有贴纸库（D:\\贴纸库 / OpenMoji / 商用库）里找，找不到就只出字。

库不存在或索引损坏时静默返回 None，出片继续走 1000 套花字库。
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetricsF,
    QImage,
    QPainter,
    QPainterPath,
    QPainterPathStroker,
)
from PySide6.QtWidgets import QApplication

ROOT_ENV = "EDITROOM_TEMPLATE_LIB"
_DEFAULT = Path("D:/设计/模板库")
_CACHE: list[dict] | None = None

# 关键词 → 模板 id。按「具体卖点」优先，命中越多越靠前，避免价格模板吃到所有数字。
RULES: tuple[tuple[tuple[str, ...], str], ...] = (
    (("免费停车", "停车", "车位"), "oss-005"),
    (("包厢", "包间", "私密"), "oss-007"),
    (("酒水", "畅饮", "啤酒", "饮料"), "oss-006"),
    (("好评", "口碑", "回头客", "评价"), "oss-008"),
    (("导航", "地址", "位置", "广场", "几楼", "四楼", "二楼"), "oss-010"),
    (("营业", "全天", "宵夜", "24小时"), "oss-009"),
    (("巨幕", "超清", "4K", "屏幕", "音响", "点歌"), "oss-011"),
    (("聚会", "开唱", "唱歌", "生日", "团建", "干杯"), "oss-012"),
    (("套餐", "人均", "团购", "优惠", "性价比", "划算", "打折", "会员"), "oss-004"),
    (("新鲜", "现切", "现做", "现穿", "当日", "直供", "明档"), "oss-003"),
    (("人气", "排队", "爆满", "火爆", "热闹", "人多"), "oss-002"),
    (("招牌", "必点", "特色", "主打", "推荐"), "oss-001"),
)


def _root() -> Path:
    env = os.environ.get(ROOT_ENV)
    return Path(env) if env else _DEFAULT


def available() -> bool:
    return (_root() / "index.json").is_file()


def templates() -> list[dict]:
    global _CACHE
    if _CACHE is not None:
        return _CACHE
    try:
        data = json.loads((_root() / "index.json").read_text(encoding="utf-8-sig"))
        rows = [row for row in data.get("templates") or [] if row.get("text")]
    except Exception:  # noqa: BLE001 - 没库/索引坏了就当没有
        rows = []
    _CACHE = rows
    return _CACHE


def get(template_id: str) -> dict | None:
    return next((row for row in templates() if row.get("id") == template_id), None)


def pick(phrase: str, avoid: set | None = None) -> dict | None:
    """按口播词挑一套模板：命中关键词最多、关键词最长的优先。

    avoid 是这条片已经用过的模板 id：同样的词有好几套模板时，先换一套没出现过的，
    免得一条片里两三个花字版式一模一样。
    """
    text = phrase or ""
    if len(text) < 2:
        return None
    used = avoid or set()
    ranked: list[tuple[bool, int, dict]] = []
    for words, template_id in RULES:
        hits = [word for word in words if word in text]
        if not hits:
            continue
        row = get(template_id)
        if row is None:
            continue
        ranked.append((template_id in used, -sum(len(word) for word in hits), row))
    if not ranked:
        return None
    ranked.sort(key=lambda item: (item[0], item[1]))
    return ranked[0][2]


def sticker_name(phrase: str) -> str:
    """模板配套贴纸的名字（只给名字，具体文件由调用方在贴纸库里查）。"""
    row = pick(phrase)
    if row is None:
        return ""
    return str((row.get("sticker") or {}).get("name") or "").strip()


def _family(name: str, fallback: str) -> str:
    from PySide6.QtGui import QFontDatabase

    installed = set(QFontDatabase.families())
    if name and name in installed:
        return name
    return fallback


def _ensure_app() -> None:
    if QApplication.instance() is None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        QApplication([])


def _text_path(text: str, font: QFont) -> QPainterPath:
    path = QPainterPath()
    path.addText(QPointF(0, 0), font, text)
    return path


def render(
    phrase: str,
    folder: str | Path,
    *,
    height: int = 300,
    template: dict | None = None,
) -> Path | None:
    """按模板样式渲染一张「主字 + 副标」的花字图；模板缺失返回 None。"""
    phrase = (phrase or "").strip()
    if not 2 <= len(phrase) <= 8:
        return None
    tpl = template or pick(phrase)
    if tpl is None:
        return None
    text = tpl.get("text") or {}
    sub = str(text.get("sub") or "").strip()
    if sub and all(char in phrase for char in sub if char.strip()):
        sub = ""  # 副标的信息主字已经说了（例如「人均68元」配「元/人」），不再重复
    fill = str(text.get("fill") or "#FFFFFF")
    edge = text.get("edge")
    mark = str(text.get("mark") or fill)
    _ensure_app()
    from . import flowerlib, packaging

    main_family = _family(str(text.get("font") or ""), flowerlib._font("", 700, 100).family())
    main_px, sub_px = 120.0, 42.0
    main_font = QFont(main_family)
    main_font.setPixelSize(int(main_px))
    main_font.setBold(True)
    sub_font = QFont(main_family)
    sub_font.setPixelSize(int(sub_px))
    sub_font.setBold(True)
    main_metrics = QFontMetricsF(main_font)
    sub_metrics = QFontMetricsF(sub_font)
    main_w = main_metrics.horizontalAdvance(phrase)
    sub_w = sub_metrics.horizontalAdvance(sub) if sub else 0.0
    gap = sub_px * 0.7 if sub else 0.0
    body_h = main_px + gap + (sub_px if sub else 0.0)
    pad = main_px * 0.16
    canvas_w = max(main_w, sub_w) + pad * 2
    canvas_h = body_h + pad * 1.2

    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    digest = hashlib.md5(f"{phrase}|{tpl.get('id')}|t1|{packaging.font_cache_tag()}".encode("utf-8")).hexdigest()[:10]
    target = folder / f"tpl_{tpl.get('id')}_{digest}_{height}.png"
    if target.exists() and target.stat().st_size > 0:
        return target

    scale = height / canvas_h
    image = QImage(int(round(canvas_w * scale)), int(height), QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    painter.scale(scale, scale)
    stroke = max(3.0, main_px * 0.085) if edge else 0.0

    def draw(body: str, font: QFont, metrics: QFontMetricsF, colour: str,
             top: float, size: float, stroke_w: float) -> None:
        path = _text_path(body, font)
        width = metrics.horizontalAdvance(body)
        painter.save()
        painter.translate((canvas_w - width) / 2, top + metrics.ascent())
        if stroke_w > 0 and edge:
            stroker = QPainterPathStroker()
            stroker.setWidth(stroke_w)
            stroker.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(str(edge)))
            painter.drawPath(stroker.createStroke(path))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(colour))
        painter.drawPath(path)
        painter.restore()

    pad_top = pad * 0.6
    draw(phrase, main_font, main_metrics, fill, pad_top, main_px, stroke)
    if sub:
        draw(sub, sub_font, sub_metrics, mark, pad_top + main_px + gap, sub_px,
             max(2.0, sub_px * 0.10) if edge else 0.0)
    painter.end()
    image = flowerlib._with_shadow(image)
    image.save(str(target))
    return target


def stats() -> dict:
    rows = templates()
    return {
        "available": available(),
        "root": str(_root()),
        "count": len(rows),
        "types": sorted({str(row.get("type") or "") for row in rows}),
        "names": [row.get("name") for row in rows],
    }
