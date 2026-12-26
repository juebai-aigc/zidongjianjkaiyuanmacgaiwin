"""把画面帧交给云端多模态模型，定花字 / 贴纸的落点。

本地那套是「人脸框 + 九宫格」规则，正脸能认、侧脸和手挡住的脸就漏，
花字还会互相叠在一起。这里让模型直接看画面给坐标：花字放哪、贴纸放哪、
脸在哪；回来之后本地再复核一遍（人脸框、字幕区、广告角、互相重叠），
不合规就退回本地规则，绝不出「压脸」「两个元素叠在一起」的成片。
"""

from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

from . import render, stickerlib, writer

FRAME_WIDTH = 540  # 发图的宽度：再大模型也看不清细节，只会拖慢和多吃 token
TIMEOUT = 420.0  # 推理型模型看 4–6 张图 + 推坐标，实测一张约 40 秒
SAMPLE_INTERVAL = 0.5
VISUAL_NAMES = ('火锅', '鸡腿', '鸡', '鱼', '牛排', '啤酒', '冰淇淋', '意面', '披萨', '摩天轮', '游乐园', '辣椒', '排骨', '米饭', '面条', '玉米', '锅气升腾', '火焰颠锅', '夹子翻动烤肉')

PROMPT = """你是竖屏探店短视频的包装排版师。下面逐帧给你画面（每帧注明时间），
逐帧为具体卖点、动作、体验和情绪主动挑选贴纸。花字负责点题，贴纸负责表现动作、氛围或指引视线，两者可以同帧互补，分别决策。逐帧提名，不设数量目标；间隔、缩放和避让交给本地排版。花字只在原句有值得放大的重点信息且画面适合承载时出现。
你的任务是给确实需要的花字和贴纸选落点，保证不遮人脸、不互相遮挡、不压字幕。

画布：竖屏 720×1282。坐标归一化到 0–1，左上角是原点，x 向右、y 向下。

硬规则（一条都不能破）：
1. 人脸和嘴绝对不能压：先把每帧里所有人脸框出来（正脸、侧脸、被头发或手挡了一半的脸、
   远处背景里的路人脸都算），花字框和贴纸框都不能与任何脸框相交，还要留 0.02 的余量。
   嘴在脸的下半部，贴着下巴的字也算压嘴，一律不要。人身上（衣服、手臂）可以压，脸不行。
2. 底部 y>0.74 是口播字幕区，不能放；左上角（x<0.20 且 y<0.14）是「广告」角标，不能放。
3. 菜品、产品、招牌可以压（花字压在菜上没问题），但同一帧里花字和贴纸不许互相重叠，
   也不许压脸、压嘴、压左上角「广告」角标。优先找颜色干净的背景（深色墙面、虚化处、天空），
   找不到就贴着主体边缘放，不要糊在画面正中间。
4. 花字尺寸我在输入里给了（占宽、占高），你只给中心点。中心点要保证整块不出画：
   x 在 宽/2+0.03 到 0.97-宽/2 之间，y 在 高/2+0.06 到 0.72-高/2 之间。
5. 同一帧里花字和贴纸不能重叠，贴纸和花字之间至少留 0.03 的间隙；
   贴纸一般贴在花字的斜上或斜下方，别压住花字的字。
6. 一帧只有一个花字时，优先贴在人的斜上方（左肩上方或右肩上方），跟着人走；
   那一带要是脸或招牌字，就换到画面另一侧的空处。
7. 多帧之间要让位置有变化：不要每帧都放同一个角落，跟着人被拍的方位走。
8. 从清单选 sticker.name，优先本帧候选，why 简述依据。实物必须与画面或本句一致，不用类似商品代替。没有同名实物时优先选表现用途：如烤制用火苗、训练发力用肌肉或闪电、精细操作用放大镜、空间氛围用星芒、满意体验用点赞或爱心。不同卖点尽量换图。仅贴纸帧不返回花字。普通问候、连接词、无依据、否定或对比项明确 skip。卖点成立但拿不准图标、价格由本地匹配或位置难定时，返回 sticker.auto=true 并尽量提供 anchor 和 place，不要因已有花字或上一帧有贴纸而 skip。
9. 结合当前视频题材与画面主体判断是否值得出花字；只有原句包含价格、品类、招牌卖点、关键动作、结果或强情绪，且画面能承载时才出。普通介绍、重复字幕、连接句和无信息量短语 skip。花字风格随视频而变，不同题材不可套同一模板；文字必须来自对应口播原句，不编造。花字颜色和字幕主色应与画面协调且对比清晰。

10. 位置必须是「贴在该贴的东西旁边」：先用 subjects 把这一帧的主体框出来
    （正在拍的产品、酒水罐、菜、招牌、屏幕上正在演示的东西、人的脸），
    然后花字和贴纸都用 anchor（subjects 的序号，从 0 开始）+ place（above / below / left / right）
    指向它，我再换算成坐标。不要给「画面某个空角落」，要贴着主体和说话内容。
11. 根据视频整体题材与全片抽样画面的主色，给字幕选高可读的主字色、深色描边和协调的重点色。只返回 caption_palette: {"color":"#FFFFFF","outline":"#141414","highlight":"#FFD640"}；若不确定保持白字深描边。
12. 若画面与台词都无语义依据、无合适主体可指向，或贴上去必然压脸/压主体/出画，就返回 skip，不要乱贴。

可用贴纸名字：{stickers}

输出只给 JSON，不要解释、不要 Markdown：
{"frames":[{"i":1,
  "faces":[[x0,y0,x1,y1]],
  "subjects":[[x0,y0,x1,y1],[x0,y0,x1,y1]],
  "flower":{"anchor":0,"place":"above"},
  "sticker":{"name":"啤酒","anchor":0,"place":"right"},
  "word":"","why":"一句话"}]}
i 是帧号；faces / subjects 用 0–1 的框（左上 + 右下）；
anchor 是 subjects 的下标；place 只能是 above / below / left / right；
贴纸不贴时写成 {"sticker":{"skip":true,"why":"…"}}。

注意：凭整体构图一眼定落点就行，不要在思考里逐像素验算坐标、来回改；
每帧一句理由，然后立刻输出上面的 JSON。"""


@dataclass
class Placement:
    """视觉模型给的落点：按时间取用，人脸框、贴纸名字、改词建议一并回传。"""

    layout: dict[float, dict] = field(default_factory=dict)
    faces: dict[float, list[tuple]] = field(default_factory=dict)
    words: dict[float, str] = field(default_factory=dict)
    palette: dict[str, str] = field(default_factory=dict)
    why: str = ""

    def __bool__(self) -> bool:
        return bool(self.layout)


def sticker_names() -> list[str]:
    """贴纸库里所有能用的名字（让模型从这些里面挑，避免生造）。"""
    path = Path(__file__).resolve().parent.parent / "assets" / "stickers" / "index.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - 没索引就不给清单
        return []
    return sorted({str(item.get("name") or "").strip() for item in data.get("items") or []} - {""} - {
        "标签蓝", "标签红", "标签绿", "标签黄", "标签橙"  # 空白标签底，不给花字配贴纸用
    })


def _shot(video: str | Path, at: float) -> bytes | None:
    """抽一帧出来（缩到 540 宽，转成 jpg，体积小、模型也够看）。"""
    ffmpeg = render.find_binary("ffmpeg")
    if not ffmpeg:
        return None
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        result = subprocess.run(
            [
                ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                "-ss", f"{max(0.0, at):.2f}", "-i", str(video), "-frames:v", "1",
                "-vf", f"scale={FRAME_WIDTH}:-1", "-q:v", "4", "-c:v", "mjpeg", "-f", "image2pipe", "pipe:1",
            ],
            stdout=subprocess.PIPE, check=True, creationflags=flags, timeout=120,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout or None


def headline_size(phrase: str, kind: str) -> tuple[float, float]:
    """视觉定位与入轨共用宽度；入轨高度按渲染后的 PNG 实测。"""
    if kind == 'price':
        return min(0.66, 0.23 + 0.075 * len(phrase)), 0.125
    return min(0.65, 0.105 + 0.105 * len(phrase)), 0.10


def _payload(frames: list[tuple[int, float, tuple[bytes, str]]], total: float) -> list[dict]:
    """一帧一段文字 + 一张图，拼成 OpenAI 兼容的多模态消息。"""
    content: list[dict] = [{"type": "text", "text": f"成片总长 {total:.2f} 秒，共 {len(frames)} 帧。"}]
    for index, at, (image, caption) in frames:
        content.append({"type": "text", "text": f"第 {index} 帧（{at:.2f} 秒）：{caption}"})
        encoded = base64.b64encode(image).decode("ascii")
        content.append(
            {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + encoded}}
        )
    return content


def _ranges(data, limit: int) -> list[tuple]:
    """把 [[x0,y0,x1,y1], …] 收成 0–1 的矩形，乱的丢掉。"""
    rows: list[tuple] = []
    for item in data or []:
        try:
            x0, y0, x1, y1 = (float(str(value).strip()) for value in item)
        except (TypeError, ValueError):
            continue
        if x0 > x1:
            x0, x1 = x1, x0
        if y0 > y1:
            y0, y1 = y1, y0
        if x1 - x0 < 0.01 or y1 - y0 < 0.01:
            continue
        rows.append(
            (max(0.0, x0), max(0.0, y0), min(1.0, x1), min(1.0, y1))
        )
    return rows[:limit]


def _point(data, width: float) -> tuple[float, float] | None:
    try:
        x, y = float(data[0]), float(data[1])
    except (TypeError, ValueError, IndexError):
        return None
    if not (0.0 < x < 1.0 and 0.0 < y < 1.0):
        return None
    return min(0.995 - width / 2, max(width / 2 + 0.005, x)), min(0.98, max(0.02, y))


def _salvage(text: str) -> dict | None:
    """答案被 token 上限截断时，从思考的尾巴里把 frames 那段 JSON 抠出来。"""
    marker = text.rfind('"frames"')
    if marker < 0:
        return None
    start = text.rfind("{", 0, marker)
    if start < 0:
        return None
    depth, quoted, escape = 0, False, False
    for index in range(start, len(text)):
        char = text[index]
        if escape:
            escape = False
            continue
        if char == "\\":
            escape = True
            continue
        if char == '"':
            quoted = not quoted
            continue
        if quoted:
            continue
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                try:
                    data = json.loads(text[start : index + 1])
                except ValueError:
                    return None
                return data if isinstance(data, dict) else None
    return None


def _salvage_frames(text: str) -> list[dict]:
    """思考被截断时，把 frames 数组里已经写完整的对象一个个抠出来。"""
    start = text.find('"frames"')
    if start < 0:
        return []
    start = text.find("[", start)
    if start < 0:
        return []
    found: list[dict] = []
    depth, begin, quoted, escape = 0, -1, False, False
    for index in range(start + 1, len(text)):
        char = text[index]
        if escape:
            escape = False
            continue
        if char == "\\":
            escape = True
            continue
        if char == '"':
            quoted = not quoted
            continue
        if quoted:
            continue
        if char == "{":
            depth += 1
            if depth == 1:
                begin = index
        elif char == "}":
            depth -= 1
            if depth == 0 and begin >= 0:
                try:
                    item = json.loads(text[begin : index + 1])
                except ValueError:
                    item = None
                if isinstance(item, dict):
                    found.append(item)
                begin = -1
    return found


def subject_distance(x: float, y: float, box: tuple) -> float:
    x0, y0, x1, y1 = box
    return (max(x0 - x, 0, x - x1) ** 2 + max(y0 - y, 0, y - y1) ** 2) ** 0.5


def _resolve(
    data, subjects: list[tuple], half_w: float, half_h: float
) -> tuple[float, float] | None:
    """把「锚定哪个主体 + 放在它的哪一侧」换算成中心点；老格式的 [cx,cy] 也认。"""
    if isinstance(data, (list, tuple)):
        return _point(data, half_w * 2)
    if not isinstance(data, dict):
        return None
    try:
        anchor = int(data.get("anchor"))
    except (TypeError, ValueError):
        anchor = -1
    place = str(data.get("place") or "").lower()
    if 0 <= anchor < len(subjects) and place in ("above", "below", "left", "right"):
        x0, y0, x1, y1 = subjects[anchor]
        gap = 0.002  # 差一点点就贴上去，剩下的净空由本地复核补
        if place == "above":
            return (x0 + x1) / 2, max(half_h + 0.02, y0 - gap - half_h)
        if place == "below":
            return (x0 + x1) / 2, min(1 - half_h - 0.02, y1 + gap + half_h)
        if place == "left":
            return max(half_w + 0.01, x0 - gap - half_w), (y0 + y1) / 2
        return min(1 - half_w - 0.01, x1 + gap + half_w), (y0 + y1) / 2
    if "xy" in data:
        return _point(data.get("xy"), half_w * 2)
    return None


def extend(box: tuple) -> tuple:
    """把模型给的脸框扩成「脸 + 上身」（跟 delivery._face_rect 互逆）。"""
    x0, y0, x1, y1 = box
    width = max(0.01, (x1 - x0) / 0.62)
    height = max(0.01, (y1 - y0) / 0.45)
    bx = x0 - width * 0.19
    by = y0 - height * 0.12
    return (bx, by, width, height)


def place(
    video: str | Path,
    flowers: list[tuple],
    *,
    remote: dict | None = None,
    total: float = 0.0,
    captions: list[tuple[float, float, str]] | None = None,
    notes: list | None = None,
    sticker_inventory: set[str] | None = None,
) -> Placement | None:
    """问一次多模态模型：这批花字 / 贴纸该放哪、贴纸选哪个、花字要不要换词。"""
    if not writer.available(remote):
        return None
    inventory = set(sticker_names()) if sticker_inventory is None else sticker_inventory
    frame_candidates: list[list[str]] = []
    items: list[tuple[int, float, tuple[bytes, str], tuple]] = []
    samples = list(flowers)
    if not samples:
        times = [i * SAMPLE_INTERVAL for i in range(max(0, int((total - 3) / SAMPLE_INTERVAL)))]
        samples = [("", at, at + 2.2, "visual") for at in times]
    # 在花字之间补采关键帧，优先覆盖时间轴空缺最大的区间；按素材时长动态采样，不设固定条数上限。
    times = [i * SAMPLE_INTERVAL for i in range(max(0, int((total - 3) / SAMPLE_INTERVAL)))]
    while times:
        gaps = [(min((abs(t - f[1]) for f in samples), default=total), t) for t in times]
        gap, at = max(gaps)
        if gap < 1.15:
            break
        samples.append(('', at, at + 2.2, 'visual'))
    for flower in sorted(samples, key=lambda item: item[1]):
        phrase, start, stop = str(flower[0]), float(flower[1]), float(flower[2])
        kind = str(flower[3]) if len(flower) > 3 else "food"
        shot = _shot(video, start + 0.12)
        if shot is None:
            continue
        width, height = headline_size(phrase, kind)
        said = '；'.join(text for begin, end, text in (captions or [])
                        if begin <= start + 0.12 < end)
        caption = (
            f"要放花字「{phrase}」（占宽 {width:.2f}、占高 {height:.2f}），贴纸按需。"
            "实物必须对应同一种商品，不用相似菜品替代；也可用指示、强调图标指向口播中的主体。"
            + (f"；这一帧对应的口播是「{said}」" if said else "")
        )
        if kind == 'visual':
            caption = f'仅贴纸帧，当前口播「{said}」。结合画面与语义判断，返回主体框和贴纸锚点或跳过。'
        candidates = stickerlib.semantic_candidates(f"{said} {phrase}", inventory)
        if candidates:
            caption += " 本帧推荐贴纸（也可从总清单选更匹配的图标，anchor 指向关联主体）：" + "、".join(candidates) + "。"
        frame_candidates.append(candidates)
        items.append((len(items) + 1, start, (shot, caption), (phrase, start, stop, kind, width)))
    if not items:
        return None

    model = str((remote or {}).get("model") or "").strip() or writer.DEFAULT_MODEL
    names = list(dict.fromkeys([
        *stickerlib.general_icons(inventory),
        *(name for name in (*VISUAL_NAMES, "帐篷") if name in inventory),
        *(name for candidates in frame_candidates for name in candidates),
    ]))
    _known = set(names)
    system = PROMPT.replace("{stickers}", "、".join(names))
    body = {
        "model": model,
        "temperature": 0.35,
        "max_tokens": 30000,  # 推理型模型会在思考里反复验算坐标，额度给足，别把答案截断
        "messages": [
            {"role": "system", "content": system},
            {
                "role": "user",
                "content": _payload([(index, at, shot_pair) for index, at, shot_pair, _ in items], total),
            },
        ],
    }
    raw = writer._post(body, remote, TIMEOUT, limit=400_000) or {}
    answer = writer._reply(raw)
    data = writer._json_payload(answer)
    if data is None:
        data = _salvage(answer)  # 思考被截断时，答案常常已经写在思考的尾巴里
    if data is None:
        frames = _salvage_frames(answer)  # 连 JSON 都没收尾：把完整的帧对象捞出来
        if frames:
            data = {"frames": frames}
    if data is None:
        if notes is not None:
            notes.append(f"视觉落点没拿到可用 JSON（{writer.LAST_ERROR or '返回为空'}）")
        return None
    place_result = Placement(why=str(data.get("reply") or "")[:120])
    palette = data.get("caption_palette") or data.get("palette")
    if isinstance(palette, dict):
        place_result.palette = {
            key: str(value).strip()
            for key, value in palette.items()
            if key in ("color", "outline", "highlight")
            and re.fullmatch(r"#[0-9A-Fa-f]{6}", str(value).strip())
        }
    for row in data.get("frames") or []:
        if not place_result.palette:
            palette = row.get("caption_palette") or row.get("palette")
            if isinstance(palette, dict):
                place_result.palette = {
                    key: str(value).strip()
                    for key, value in palette.items()
                    if key in ("color", "outline", "highlight")
                    and re.fullmatch(r"#[0-9A-Fa-f]{6}", str(value).strip())
                }
        if not isinstance(row, dict):
            continue
        try:
            index = int(row.get("i"))
        except (TypeError, ValueError):
            continue
        if not 1 <= index <= len(items):
            continue
        _index, at, _shot_pair, (phrase, start, stop, kind, width) = items[index - 1]
        faces = _ranges(row.get("faces"), 12)
        if faces:
            place_result.faces[round(start, 2)] = [extend(box) for box in faces]
        subjects = _ranges(row.get("subjects"), 8)
        flower = _resolve(row.get("flower"), subjects, width / 2, 0.05)
        hint = {}
        if flower is not None:
            x, y = flower
            hint = {"flower_x": round(x - 0.5, 3), "flower_y": round(y, 3), "side": "left" if x < 0.5 else "right"}
        sticker_row = row.get("sticker")
        if isinstance(sticker_row, dict) and sticker_row.get("skip"):
            hint["no_sticker"] = "explicit_skip"  # 仅记录模型明确拒绝，坐标无效应交给本地候选重试
        else:
            sticker = _resolve(sticker_row, subjects, 0.07, 0.07)
            if sticker is not None:
                # 贴纸必须贴着主体（模型标的 subjects）放，悬在空处的直接不贴
                try:
                    anchor = int(sticker_row.get("anchor", -1)) if isinstance(sticker_row, dict) else -1
                except (TypeError, ValueError):
                    anchor = -1
                targets = [subjects[anchor]] if 0 <= anchor < len(subjects) else subjects
                near = [box for box in targets if subject_distance(sticker[0], sticker[1], box) <= 0.12]
                if near:
                    hint["sticker_subject"] = min(near, key=lambda box: subject_distance(*sticker, box))
                    hint["sticker_x"] = round(sticker[0] - 0.5, 3)
                    hint["sticker_y"] = round(sticker[1] - 0.5, 3)
                else:
                    hint["no_sticker"] = "invalid_placement"
        name = ""
        if isinstance(sticker_row, dict):
            name = str(sticker_row.get("name") or "").strip()
        if hint.get('no_sticker') != 'explicit_skip':
            if name in _known:
                hint['sticker_name'] = name
            elif isinstance(sticker_row, dict) and (sticker_row.get('auto') or name):
                hint['sticker_auto'] = True
        word = str(row.get("word") or "").strip()
        if 2 <= len(word) <= 7:
            place_result.words[round(start, 2)] = word
        place_result.layout[round(start, 2)] = hint
    if notes is not None:
        notes.append(f"视觉落点 {len(place_result.layout)}/{len(items)} 处")
    if os.environ.get("EDITROOM_DEBUG_DECOR"):
        rows = list(place_result.layout.values())
        print(
            "[vision] 帧数 %d 有名字 %d 有主体 %d 明确跳过 %d 坐标无效 %d" % (
                len(rows),
                sum(1 for hint in rows if hint.get("sticker_name")),
                sum(1 for hint in rows if hint.get("sticker_subject")),
                sum(1 for hint in rows if hint.get("no_sticker") == "explicit_skip"),
                sum(1 for hint in rows if hint.get("no_sticker") == "invalid_placement"),
            ),
            file=sys.stderr,
        )
    return place_result if place_result.layout else None
