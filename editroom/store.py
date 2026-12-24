"""门店档案：把店名、地址楼层、菜名、套餐卖点这些专有名词变成「事实」，

转写前当热词喂给语音识别，转写后当依据喂给字幕校对——模型听不清的专有名词，
有了档案就能逐字对回来（「五洲国际广场移动」→「五洲国际广场四楼」）。

档案是本地 JSON，放在 assets/stores/，一个门店一个文件，index.json 列出清单。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

FOLDER = Path(__file__).resolve().parent.parent / "assets" / "stores"


@dataclass
class Store:
    """一家门店的档案。字段都可空，有多少写多少。"""

    id: str = ""
    name: str = ""
    aliases: list[str] = field(default_factory=list)  # 口播里会叫的简称
    place: str = ""  # 商圈 / 商场
    address: str = ""  # 完整地址（含楼层，错字重灾区）
    dishes: list[str] = field(default_factory=list)  # 招牌菜 / 卖点词
    offers: list[str] = field(default_factory=list)  # 套餐、价格、时长这些硬信息
    sounds: list[list[str]] = field(default_factory=list)  # 常见误听：[["广场移动", "广场四楼"]]
    notes: str = ""  # 人工备注，原样进提示词

    def keywords(self) -> list[str]:
        """要喂给语音识别的专有名词：长词排前面，去重，只留 2–14 字的。"""
        raw = [self.name, *self.aliases, self.place, self.address, *self.dishes, *self.offers]
        seen: set[str] = set()
        words: list[str] = []
        for word in raw:
            text = str(word or "").strip()
            if not 2 <= len(text) <= 14 or text in seen:
                continue
            seen.add(text)
            words.append(text)
        return words

    def hotwords(self) -> str:
        """语音识别用的热词串（whisper 的提示窗口很窄，控制在 160 字内）。"""
        joined = "、".join(self.keywords()[:14])
        return joined[:160]

    def pairs(self) -> list[tuple[str, str]]:
        """确定能改的误听（等长替换才收，动了字数会让字幕错位）。"""
        found: list[tuple[str, str]] = []
        for item in self.sounds:
            if len(item) != 2:
                continue
            wrong, right = str(item[0]).strip(), str(item[1]).strip()
            if wrong and right and wrong != right and len(wrong) == len(right):
                found.append((wrong, right))
        return found

    def mismatched(self, text: str) -> int:
        """口播里像是这家店、但被听错的专有名词个数（0.62 ≤ 相似度 < 1）。"""
        labels = [self.name, *self.aliases] + ([self.place] if self.place else [])
        return sum(1 for label in labels if label and 0.62 <= _closeness(label, text) < 1.0)

    def points(self) -> list[str]:
        """能直接上画面的卖点词：招牌、套餐、价格这些拆成 2–8 个字的短词。"""
        import re

        words: list[str] = []
        for item in [*self.dishes, *self.offers]:
            for part in re.split(r"[，,、/｜|；;：:\s]+", str(item or "")):
                text = part.strip("（）()【】[]「」\"' ")
                if 2 <= len(text) <= 8 and text not in words:
                    words.append(text)
        return words

    def context(self) -> str:
        """给校对模型的门店档案（事实清单，模型只许据此改字，不许补信息）。"""
        rows: list[str] = []
        if self.name:
            rows.append(f"店名：{self.name}" + (f"（口播简称：{'、'.join(self.aliases)}）" if self.aliases else ""))
        if self.place:
            rows.append(f"所在：{self.place}")
        if self.address:
            rows.append(f"地址：{self.address}")
        if self.dishes:
            rows.append("招牌/卖点：" + "、".join(self.dishes))
        if self.offers:
            rows.append("套餐与价格：" + "、".join(self.offers))
        if self.notes:
            rows.append(f"备注：{self.notes}")
        return "\n".join(rows)


def _read(path: Path) -> Store | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    def strings(key: str) -> list[str]:
        value = data.get(key)
        if isinstance(value, str):
            return [value] if value.strip() else []
        return [str(item).strip() for item in value or [] if str(item).strip()]

    sounds: list[list[str]] = []
    for item in data.get("sounds") or []:
        if isinstance(item, list) and len(item) == 2:
            sounds.append([str(item[0]), str(item[1])])
    return Store(
        id=str(data.get("id") or path.stem),
        name=str(data.get("name") or ""),
        aliases=strings("aliases"),
        place=str(data.get("place") or ""),
        address=str(data.get("address") or ""),
        dishes=strings("dishes"),
        offers=strings("offers"),
        sounds=sounds,
        notes=str(data.get("notes") or ""),
    )


def load_all() -> list[Store]:
    """assets/stores 下的全部门店档案（index.json 之外的文件也认）。"""
    if not FOLDER.is_dir():
        return []
    wanted: list[str] = []
    try:
        data = json.loads((FOLDER / "index.json").read_text(encoding="utf-8"))
        for item in data.get("stores") or []:
            if isinstance(item, dict) and item.get("file"):
                wanted.append(str(item["file"]))
            elif isinstance(item, str):
                wanted.append(item)
    except (OSError, ValueError):
        pass
    files = [FOLDER / name for name in wanted if (FOLDER / name).is_file()]
    files += [path for path in sorted(FOLDER.glob("*.json")) if path.name != "index.json" and path not in files]
    stores = [store for store in (_read(path) for path in files) if store is not None]
    return stores


def _closeness(label: str, text: str) -> float:
    """档案里的词在口播里出现了多少：完全相同给 1.0，同音听错（麦八/麦霸）给近似分。"""
    import difflib

    label = label.strip()
    if not label or not text:
        return 0.0
    if label in text:
        return 1.0
    if len(label) < 4:  # 两个字以内的简称只认一模一样的，免得乱配
        return 0.0
    best = 0.0
    span = len(label)
    for start in range(max(0, len(text) - span + 1)):
        ratio = difflib.SequenceMatcher(None, label, text[start : start + span]).ratio()
        if ratio > best:
            best = ratio
            if best >= 0.88:
                break
    return best


def resolve(value: str = "", *, text: str = "", name: str = "") -> Store | None:
    """找这条片子对应的门店：先按指定的 id/店名，再按文件名，最后按口播文本（含听错的近似匹配）。"""
    stores = load_all()
    if not stores:
        return None
    key = str(value or "").strip()
    if key:
        for store in stores:
            labels = [store.id, store.name, *store.aliases]
            if key in labels or key in store.name:
                return store
        return None
    haystack = f"{name}\n{text}"
    best: Store | None = None
    score = 0.0
    for store in stores:
        labels = [store.name, *store.aliases] + ([store.place] if store.place else [])
        local = 0.0
        for label in labels:
            close = _closeness(label, haystack)
            if close >= 0.62:
                local = max(local, close * len(label))
        if local > score:
            best, score = store, local
    return best if score >= 4 else None
