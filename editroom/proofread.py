"""口播错字纠正：语音识别常把同音字写错（三恩餐→三人餐、配炒捐→配炒饭）。

先过一遍本地常用错字表，再问云端模型按上下文修；模型不可用、超时或返回不合法
都只用本地结果，保证离线也能出片。只接受「等长替换」，字幕和花字的时间点不会因为纠错错位。
"""

from __future__ import annotations

import difflib
import json
import re

from . import writer

# 本地兜底：只收「错得很有规律、改了不会更错」的
COMMON: tuple[tuple[str, str], ...] = (
    ("三恩餐", "三人餐"),
    ("两恩餐", "两人餐"),
    ("四恩餐", "四人餐"),
    ("五恩餐", "五人餐"),
    ("恩餐", "人餐"),
    ("炒捐", "炒饭"),
    ("抄饭", "炒饭"),
    ("炒反", "炒饭"),
    ("昏素", "荤素"),
    ("荤速搭配", "荤素搭配"),
    ("酸菜郭底", "酸菜锅底"),
    ("清汤郭底", "清汤锅底"),
    ("麻辣郭底", "麻辣锅底"),
    ("鸳鸯郭", "鸳鸯锅"),
    ("蘸谍", "蘸碟"),
    ("肥牛卷儿儿", "肥牛卷儿"),
    ("牛肉纹里", "牛肉纹理"),
    ("脂肪纹里", "脂肪纹理"),
    ("稀满", "吸满"),
    ("香香菜", "香菜"),
    ("正姜", "生姜"),
    ("心采", "青菜"),
    ("在加", "再加"),
    ("在来", "再来"),
    ("以经", "已经"),
    ("因该", "应该"),
)

_DIGIT_PEOPLE = re.compile(r"([0-9一两二三四五六七八九十几])恩餐")

PROMPT = """你是探店短视频的字幕校对员。下面是语音识别的逐句结果，里面有一到三处同音/近音错字，
例如「三恩餐」其实是「三人餐」、「配炒捐」其实是「配炒饭」、「嫩滑稀满汤汁」其实是「嫩滑吸满汤汁」。

规则：
1. 只改错别字，不许换词、不许删字、不许加字，改完每句的字数必须和原句一样。
2. 拿不准的一律不改。
3. 保持原来的行号和行数，不要合并或拆分句子。

只输出 JSON，不要解释：
{"lines":[{"i":1,"text":"改好的句子"},{"i":2,"text":"第二句"}]}"""


def apply(text: str, pairs: list[tuple[str, str]]) -> str:
    """把（错→对）的替换对落到一段文字上。"""
    for wrong, right in pairs:
        if wrong and wrong != right and wrong in text:
            text = text.replace(wrong, right)
    return text


def _local_pairs(lines: list[str]) -> list[tuple[str, str]]:
    """本地错字表里，确实出现在这批文字中的那些。"""
    joined = "\n".join(lines)
    found: list[tuple[str, str]] = []
    for wrong, right in COMMON:
        if wrong != right and wrong in joined:
            found.append((wrong, right))
    for match in _DIGIT_PEOPLE.finditer(joined):
        wrong = match.group(0)
        if not any(wrong == item[0] for item in found):
            found.append((wrong, wrong.replace("恩", "人")))
    return found


def _pairs_from_lines(before: list[str], after: list[str]) -> list[tuple[str, str]]:
    """逐字对齐，只取「等长替换」的片段当替换对（1 个字的差异不敢全局替换）。"""
    pairs: list[tuple[str, str]] = []
    for old, new in zip(before, after):
        if old == new:
            continue
        matcher = difflib.SequenceMatcher(None, old, new, autojunk=False)
        for tag, i1, i2, j1, j2 in matcher.get_opcodes():
            if tag != "replace" or (i2 - i1) != (j2 - j1):
                continue
            wrong, right = old[i1:i2], new[j1:j2]
            if len(wrong) < 2 or wrong == right:
                continue
            if (wrong, right) not in pairs:
                pairs.append((wrong, right))
    return pairs[:8]


def _ask_model(
    lines: list[str], remote: dict | None, timeout: float, facts: str = ""
) -> list[str] | None:
    """让模型按上下文改一遍；返回改好的句子，失败返回 None。"""
    listing = "\n".join(f"{index + 1}|{text}" for index, text in enumerate(lines))
    system = PROMPT
    if facts.strip():  # 门店档案：专有名词按档案写，别按同音字猜
        system += (
            "\n\n【门店档案（口播里的事实以此为准）】\n"
            f"{facts.strip()[:800]}\n"
            "店名、地址楼层、菜名、套餐名按档案里的写法改，仍然只许等长替换。"
        )
    answer = writer.ask(
        system,
        f"逐句口播（行号|文本）：\n{listing}",
        remote=remote,
        timeout=timeout,
    )
    if not answer:
        return None
    if "<think" in answer:  # 推理型模型会先吐思考过程
        tail = answer.rsplit("</think>", 1)
        if len(tail) == 2 and "{" in tail[1]:
            answer = tail[1]
    start = answer.find("{")
    end = answer.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(answer[start : end + 1])
    except ValueError:
        return None
    fixed = list(lines)
    answered = 0
    for item in data.get("lines") or []:
        if not isinstance(item, dict):
            continue
        try:
            index = int(item.get("i")) - 1
        except (TypeError, ValueError):
            continue
        text = str(item.get("text") or "").strip()
        if not 0 <= index < len(lines) or not text:
            continue
        if len(text) != len(lines[index]):  # 字数变了说明它改了词，不认
            continue
        if text == lines[index]:
            answered += 1
            continue
        changed = sum(1 for a, b in zip(lines[index], text) if a != b)
        if changed > 3:
            continue
        fixed[index] = text
        answered += 1
    return fixed if answered else None


def _dedupe(pairs: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """「三恩餐→三人餐」和「恩餐→人餐」留长的那个就够了。"""
    kept: list[tuple[str, str]] = []
    for wrong, right in sorted(pairs, key=lambda item: -len(item[0])):
        if any(wrong in other and len(other) > len(wrong) for other, _value in kept):
            continue
        if (wrong, right) not in kept:
            kept.append((wrong, right))
    return kept


def _acceptable(old: str, new: str) -> bool:
    """这一句改得靠不靠谱：同位置换字最多 3 个，另外只容忍多写/少写一个重复字（香香菜→香菜）。"""
    if old == new:
        return True
    matcher = difflib.SequenceMatcher(None, old, new, autojunk=False)
    touched = 0
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        if tag == "replace" and (i2 - i1) == (j2 - j1):
            touched += i2 - i1
            continue
        if tag in ("delete", "insert") and abs((i2 - i1) - (j2 - j1)) == 1:
            piece = old[i1:i2] if tag == "delete" else new[j1:j2]
            around = old[max(0, i1 - 1) : i1] + old[i2 : i2 + 1]
            if piece and piece in around:  # 多出来的正好是旁边重复的那个字
                touched += 1
                continue
        return False
    return touched <= 3


def accept(
    before: list[str],
    after: list[str],
    *,
    sealed: set[int] | None = None,
) -> list[str] | None:
    """校验外部（合并调用）给的纠错结果，逐句放行：不靠谱的那句保持原样，别拖累其它句。

    sealed 里的句子是本地错字表已经定过的（心采→青菜、炒捐→炒饭），模型再改就改回去了，一律不动。
    """
    if len(before) != len(after) or not before:
        return None
    kept: list[str] = []
    changed = False
    for index, (old, new) in enumerate(zip(before, after)):
        if sealed and index in sealed:
            kept.append(old)
            continue
        if not _acceptable(old, new):
            kept.append(old)
            continue
        changed = changed or new != old
        kept.append(new)
    return kept if changed else None


def fix(
    sentences: list[dict],
    *,
    remote: dict | None = None,
    timeout: float = 90.0,
    facts: str = "",
    extra_pairs: tuple[tuple[str, str], ...] = (),
) -> tuple[list[dict], list[tuple[str, str]]]:
    """返回（改好的句子, 实际用到的替换对）；识别不了或没毛病就原样返回。

    facts 是门店档案（店名/地址楼层/菜名/套餐），extra_pairs 是档案里确定的误听替换。
    """
    lines = [str(item.get("text") or "") for item in sentences]
    if not any(line.strip() for line in lines):
        return sentences, []
    pairs = [pair for pair in extra_pairs] + _local_pairs(lines)
    local = [apply(line, pairs) for line in lines]
    fixed = local
    if writer.available(remote):
        model = _ask_model(local, remote, timeout, facts)
        if model:
            extra = _pairs_from_lines(local, model)
            if extra:
                pairs += extra
                fixed = model
    if not pairs and fixed == lines:
        return sentences, []
    pairs = _dedupe(pairs)
    updated: list[dict] = []
    for item, text in zip(sentences, fixed):
        clone = dict(item)
        clone["text"] = text
        updated.append(clone)
    return updated, pairs
