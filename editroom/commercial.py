"""商用素材库接入层：给自动剪辑读取 commercial_assets 的正式索引。

设计原则：
- 收录失败或索引缺失时静默回退到原有内置素材，不影响出片；
- 按用途过滤授权（默认公司成片 / 客户商业视频），随软件分发时排除 DENIED 的素材；
- 只做检索与推荐，不复制、不修改原始素材文件。
"""
from __future__ import annotations

import json
import os
import random
import re
from pathlib import Path

_CACHE: dict | None = None
_CACHE_MTIME: float = 0.0


def _root() -> Path:
    env = os.environ.get("EDITROOM_COMMERCIAL_ASSETS")
    if env:
        return Path(env)
    return Path(__file__).resolve().parents[2] / "commercial_assets"


def _index_path() -> Path:
    return _root() / "manifests" / "index.json"


def available() -> bool:
    return _index_path().is_file()


def _load() -> dict:
    global _CACHE, _CACHE_MTIME
    path = _index_path()
    if not path.is_file():
        return {}
    try:
        mtime = path.stat().st_mtime
        if _CACHE is not None and mtime == _CACHE_MTIME:
            return _CACHE
        data = json.loads(path.read_text(encoding="utf-8"))
        _CACHE = data
        _CACHE_MTIME = mtime
        return data
    except Exception:  # noqa: BLE001 - 索引损坏时回退内置素材
        return {}


def items(kind: str, *, usage: str = "company_video", allow_conditional: bool = True) -> list[dict]:
    rows = (_load().get("items") or {}).get(kind) or []
    out = []
    for row in rows:
        right = (row.get("rights") or {}).get(usage, "UNKNOWN")
        if right == "ALLOWED" or (allow_conditional and right == "CONDITIONAL"):
            out.append(row)
    return out


def font_paths(limit: int = 30) -> list[str]:
    """注册进 Qt 的商用字体路径：优先字幕 / 花字用途，且中文覆盖完整。"""
    rows = items("font")
    preferred = ("字幕", "花字", "粗标题", "招牌", "价格", "高清字幕")
    picked: list[dict] = []
    families: set[str] = set()
    ranked = sorted(rows, key=lambda r: (-sum(1 for u in preferred if u in (r.get("uses") or [])),
                                         -int(r.get("cjk_glyphs") or 0)))
    for row in ranked:
        family = str(row.get("family") or "")
        if family in families:
            continue
        if int(row.get("cjk_glyphs") or 0) < 3000 and not row.get("latin"):
            continue
        families.add(family)
        picked.append(row)
        if len(picked) >= limit:
            break
    return [str(_root() / row["file"]) for row in picked]


def font_candidates(text: str, use: str = "字幕", limit: int = 8) -> list[dict]:
    """按语言与用途排序字体候选，调用方可再用已注册字体族过滤。"""
    rows = items("font")
    has_cjk = bool(re.search(r"[\u4e00-\u9fff]", text))
    has_vi = bool(re.search(r"[ăâđêôơưĂÂĐÊÔƠƯáàảãạắằẳẵặấầẩẫậéèẻẽẹếềểễệíìỉĩịóòỏõọốồổỗộớờởỡợúùủũụứừửữựýỳỷỹỵ]", text))
    scored = []
    for row in rows:
        if has_cjk and int(row.get("cjk_glyphs") or 0) < 3000:
            continue
        if has_vi and not row.get("vietnamese"):
            continue
        score = sum(2 for u in (row.get("uses") or []) if u == use)
        family = str(row.get("family") or "")
        if has_cjk:
            score += 2 if int(row.get("cjk_glyphs") or 0) > 6000 else 0
            if re.search(r"\b(SC|GB)\b|WenKai|CJK SC|Source Han Sans|Noto Sans", family) or "简" in family:
                score += 2
            if re.search(r"\b(TC|HK)\b|繁", family):
                score -= 3
        score += 1 if row.get("supports_small_text") else 0
        scored.append((score, row))
    scored.sort(key=lambda item: -item[0])
    return [row for _, row in scored[:limit]]


def font_for(text: str, use: str = "字幕") -> dict | None:
    """按文本语言与用途挑字体：中文优先覆盖全的，越南语必须有声调字形。"""
    rows = font_candidates(text, use, 1)
    return rows[0] if rows else None


def sticker_for(text: str, scene: str = "") -> dict | None:
    """按台词挑贴纸：先精确名字命中，再按语义标签（食材/动作/情绪）匹配。"""
    rows = items("sticker")
    best, best_score = None, 0
    for row in rows:
        name = str(row.get("name_zh") or "")
        score = 0
        if len(name) >= 2 and name in text:
            score = 20
        tags = row.get("scene_tags") or []
        hits = [tag for tag in tags if tag and (tag in text or tag in scene)]
        score += len(hits) * 4
        if scene and scene in str(row.get("usage_ok") or ""):
            score += 1
        if score > best_score:
            best, best_score = row, score
    return best if best_score >= 4 else None


def sticker_map() -> dict[str, Path]:
    """中文名 → 贴纸文件，供自动剪辑按台词字面匹配。"""
    table: dict[str, Path] = {}
    for row in items("sticker"):
        name = str(row.get("name_zh") or "").strip()
        if not name:
            continue
        path = _root() / row["file"]
        if path.is_file():
            table.setdefault(name, path)
    return table


def music_pool(*, allow_redistribute: bool = True) -> list[Path]:
    pool: list[Path] = []
    for row in items("music"):
        if allow_redistribute and (row.get("rights") or {}).get("redistribute_software") == "DENIED":
            continue
        path = _root() / row["file"]
        if path.is_file():
            pool.append(path)
    return pool


STYLE_ALIASES = {
    "美食探店": ["轻快生活", "咖啡店", "爵士", "Lo-fi", "放克", "夜市烟火"],
    "探店": ["轻快生活", "咖啡店", "Lo-fi"],
    "轻快": ["轻快生活", "流行器乐"],
    "国风": ["国风", "古风器乐"],
    "探店口播": ["轻松采访", "轻快生活"],
}


def _style_list(style: str) -> list[str]:
    if not style:
        return []
    return [style, *STYLE_ALIASES.get(style, [])]


def pick_music(style: str = "", *, bpm: float | None = None) -> Path | None:
    rows = items("music")
    if not rows:
        return None
    scored = []
    matched = False
    styles = _style_list(style)
    for row in rows:
        if (row.get("rights") or {}).get("redistribute_software") == "DENIED":
            continue
        score = 0
        hits = [item for item in styles
                if item in (row.get("scenes") or []) or item in (row.get("moods") or [])
                or item in " ".join(row.get("tags") or [])]
        hit = bool(hits)
        if hit:
            score += 5 * len(hits)
            matched = True
        if bpm and row.get("bpm"):
            score -= abs(float(row["bpm"]) - bpm) / 10.0
        title_text = str(row.get("title") or "").lower()
        if any(word in title_text for word in ("christmas", "holiday", "halloween",
                                               "horror", "scary", "zombie", "creepy")) \
                and "节庆" not in style:
            score -= 6
        if row.get("narration_friendly"):
            score += 1
        path = _root() / row["file"]
        if path.is_file():
            scored.append((score, path, hit))
    if not scored:
        return None
    if matched:
        best = max(score for score, _, hit in scored if hit)
        return random.choice([path for score, path, hit in scored if hit and score >= best - 1])
    scored.sort(key=lambda item: -item[0])
    top = [path for score, path, _ in scored[:6] if score >= scored[0][0] - 1]
    return random.choice(top or [scored[0][1]])


SFX_ACTION_KEYS = {
    "点击": ("click", "tap", "button", "鼠标"), "弹出": ("pop", "bubble"),
    "提示": ("beep", "notify", "alert", "chime", "ding", "notification", "提示"),
    "转场": ("whoosh", "swoosh", "swish", "transition", "sweep"),
    "滑动": ("slide", "swipe"), "闪光": ("sparkle", "shine", "magic", "twinkle"),
    "价格出现": ("coin", "cash", "register", "money", "cha-ching", "价格"),
    "重点强调": ("impact", "hit", "punch", "boom", "bass", "强调"),
    "搞笑反应": ("cartoon", "boing", "funny", "comedy", "slap"),
    "惊喜": ("surprise", "reveal", "wow"), "掌声": ("applause", "clap", "cheer", "鼓掌"),
    "厨房烹饪": ("kitchen", "cooking", "sizzle", "frying", "pan", "厨房"),
    "煎炸": ("fry", "sizzle", "oil", "煎"), "沸腾": ("boil", "bubble", "kettle"),
    "倒饮料": ("pour", "drink", "liquid", "bottle", "倒"),
    "切菜": ("chop", "knife", "cut", "slice", "切"),
    "咀嚼": ("chew", "bite", "eat", "crunch", "吃"),
    "店铺环境": ("restaurant", "cafe", "ambience", "market", "环境"),
    "人群": ("crowd", "people", "chatter", "人群"), "风声": ("wind", "breeze", "风"),
    "城市环境": ("city", "traffic", "street", "urban", "城市"), "脚步": ("footstep", "walk", "step"),
    "门": ("door", "open", "close"), "水声": ("water", "splash", "drip"),
    "火声": ("fire", "flame", "crackle"), "机械": ("machine", "engine", "motor"),
    "自然": ("bird", "rain", "thunder", "nature"), "游戏": ("game", "8bit", "retro", "arcade"),
    "警报": ("alarm", "siren", "warning"), "镜头": ("camera", "shutter", "photo"),
}


def sfx_candidates(action: str, limit: int = 3) -> list[Path]:
    rows = items("sfx")
    keys = SFX_ACTION_KEYS.get(action, (action,)) if action else ()
    hits: list[tuple[int, Path]] = []
    for row in rows:
        hay = " ".join([str(row.get("title") or ""), *[str(t) for t in (row.get("tags") or [])]]).lower()
        score = sum(2 for key in keys if key and key.lower() in hay)
        if action and action in hay:
            score += 4
        if score:
            path = _root() / row["file"]
            if path.is_file():
                hits.append((score, path))
    hits.sort(key=lambda item: -item[0])
    return [path for _, path in hits[:limit]]


def graphic_candidates(kind: str, limit: int = 6) -> list[Path]:
    rows = items("graphic")
    hits = [row for row in rows if kind and (kind in " ".join(row.get("tags") or [])
                                              or kind == row.get("graphic_type"))]
    return [(_root() / row["file"]) for row in hits[:limit] if (_root() / row["file"]).is_file()]


def stats() -> dict:
    data = _load()
    return {"available": bool(data), "counts": data.get("kinds") or {},
            "generated_at": data.get("generated_at")}


def describe(path: str | Path) -> dict | None:
    """反查某个素材文件的索引记录（测试报告里用来说明授权来源）。"""
    target = Path(path).resolve()
    for rows in (_load().get("items") or {}).values():
        for row in rows:
            if (_root() / row["file"]).resolve() == target:
                return row
    return None

