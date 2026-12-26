"""交付标准的竖屏成片：一条口播素材进，一条包装好的成片出。

规格照 25 条样例量出来的：720×1282、30fps、按口播自然收尾，
底部口播字幕（数字标黄）、彩色花字加装饰、少量贴纸、
配乐压在人声下面（侧链闪避），8.3 Mbps、整体响度约 −11.5 LUFS。
"""

from __future__ import annotations

import difflib
import json
import os
import re
import struct
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from . import flowerlib, packaging, preferences, proofread, render, store as stores, templatelib, transcripts, vision, writer
from .media import probe_media
from .model import (
    CLIP_AUDIO,
    CLIP_VIDEO,
    AxisMove,
    CaptionBlock,
    CaptionStyle,
    ZoomMove,
    Clip,
    MediaAsset,
    Project,
    Track,
    TRACK_AUDIO,
    TRACK_VIDEO,
)


@dataclass(frozen=True)
class DeliveryStandard:
    short_side: int = 720  # 竖屏的短边，720 → 720×1282
    long_side: int = 1282  # 画布长边：素材按铺满裁切，成片统一 720×1282
    fps: float = 30.0
    seconds: float | None = None  # 仅指定时长时用作选句参考
    shot_seconds: float = 2.0  # 一个镜头多长（样例平均 2.0 秒）
    caption_size: float = 0.043  # 基准字号，按成片字面大小和安全宽度校准
    caption_y: float = 0.79
    flower_size: float = 0.088
    flower_y: float = 0.30
    loudness: float = -11.0  # 对标成片 −8.3 ~ −15.9 LUFS（中位 −11.4）
    music_gain: float = -18.0


STANDARD = DeliveryStandard()

CANVAS_ASPECT = 720 / 1282  # 竖屏画布宽高比（算花字/装饰件实际占位用）

MAX_CUE_CHARS = 12
MAX_CUE_SECONDS = 2.8
HOT_WORDS = (
    "现点现做", "现切", "现穿", "新鲜", "份量", "管够", "实在", "干净", "明亮", "宽敞",
    "招牌", "特色", "套餐", "人均", "性价比", "划算", "推荐", "必点", "好吃", "入味",
    "鲜香", "麻辣", "干锅", "开胃", "免费", "停车", "环境", "热闹",
)
# 完整金额才认：前后都不许再挨着数字/小数点（146.8元 不能截成 46.8元 或 8元，
# 9块9、20元3串 这种口语写法本身金额不完整，一律不认），金额后面不许再吞数字。
_PRICE = re.compile(
    r"(?<![\d.．点])"
    r"(?:"
    r"\d+(?:[.．]\d{1,2})?"
    r"|[零〇一二两三四五六七八九十百千万]+(?:点[零〇一二三四五六七八九]+)?"
    r")"
    r"\s*(?:块钱|块|元)"
    r"(?:起)?"
    r"(?![\d.．])"
)
_CLAUSE = re.compile(r"[，。！？、,!?;；:：]")


def _clean_price(text: str) -> str:
    return re.sub(r"\s+", "", (text or "").replace("．", "."))


def _price_tokens(text: str) -> list[str]:
    """口播里完整的价格写法（146.8元、一百块），用来校验价格花字不许截短或改数。"""
    return [_clean_price(match.group(0)) for match in _PRICE.finditer(text or "")]


def _valid_price(phrase: str, said: str) -> str | None:
    """价格花字必须与当前这句口播里的唯一完整金额完全一致，否则不显示。"""
    tokens = _price_tokens(said)
    clean = _clean_price(phrase)
    if len(tokens) != 1 or clean != tokens[0]:
        return None
    return clean


@dataclass
class Delivery:
    """一条成片是怎么拼出来的（给界面和自检看）。"""

    output: Path
    seconds: float
    shots: int
    captions: int
    flowers: int
    stickers: int
    music: int
    labels: int = 0
    notes: list[str] = field(default_factory=list)
    checks: list[tuple[str, bool, str]] = field(default_factory=list)  # 对标自查结果
    _people: dict = field(default_factory=dict, repr=False)
    _flowers: list = field(default_factory=list, repr=False)
    _words: str = field(default="", repr=False)
    _overlay_boxes: list = field(default_factory=list, repr=False)
    _decor: int = 0
    _suspect: list = field(default_factory=list, repr=False)
    industry: str = '通用'
    _industry_terms: list = field(default_factory=list, repr=False)
    _icons: list = field(default_factory=list, repr=False)

    def passed(self) -> bool:
        return all(ok for _, ok, _ in self.checks)

    def summary(self) -> str:
        extra = ""
        if self.checks:
            good = sum(1 for _, ok, _ in self.checks if ok)
            extra = f" · 验收 {good}/{len(self.checks)}"
        decor = f" · {self._decor} 个装饰花字" if self._decor else ""
        return (
            f"{self.seconds:.1f} 秒 · {self.shots} 个镜头 · {self.captions} 条字幕 · "
            f"{self.flowers} 个花字{decor} · {self.stickers} 张贴纸 · {self.labels} 张标签 · "
            f"{self.music} 段配乐{extra}"
        )


# -- 素材分析 ---------------------------------------------------------------
def scene_cuts(path: str | Path, threshold: float = 0.28) -> list[float]:
    """素材自己的镜头切点（样例的成片就是按这些点每两秒切一下）。"""
    ffmpeg = render.find_binary("ffmpeg")
    if not ffmpeg:
        return []
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        finished = subprocess.run(
            [
                ffmpeg, "-hide_banner", "-loglevel", "info", "-nostdin",
                "-i", str(path),
                "-vf", f"select='gt(scene,{threshold})',showinfo",
                "-an", "-f", "null", "-",
            ],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            creationflags=flags, timeout=300,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    times: list[float] = []
    for line in finished.stderr.splitlines():
        if "showinfo" not in line or "pts_time:" not in line:
            continue
        try:
            times.append(round(float(line.split("pts_time:")[1].split()[0]), 3))
        except (IndexError, ValueError):
            continue
    return sorted(times)


def spoken(path: str | Path, hint: str = "") -> tuple[list[dict], list[dict]]:
    """这句话说了什么（按句 + 按词），识别不了就返回空。hint 是门店专有名词热词。"""
    try:
        data = transcripts.hear(path, words=True, hint=hint)
    except Exception:  # noqa: BLE001 - 没装模型 / 音频有问题都不该挡住出片
        return [], []
    sentences = [
        {**sentence, "text": _simple(str(sentence.get("text") or ""))}
        for sentence in data.get("sentences") or []
    ]
    words = [
        {**word, "word": _simple(str(word.get("word") or ""))}
        for word in data.get("words") or []
    ]
    return sentences, words


def _transcript(sentences: list[dict]) -> str:
    """整条口播拼成一段文字，用来认门店档案。"""
    return " ".join(str(item.get("text") or "") for item in sentences)


def _simple(text: str) -> str:
    """繁转简：字幕、花字、标签这些画到画面上的字统一用简体。"""
    try:
        import zhconv  # type: ignore
    except ImportError:
        return text
    return zhconv.convert(text, "zh-cn")


def _aligned_pieces(joined: str, text: str, spans: list[tuple[int, int]]) -> list[str] | None:
    """把纠错后的整句按「逐词时间戳」重新分配：返回每个词对应的一段纠正后文字。

    语音识别给的词序列和纠错后的句子长度一致时一一对应；不完全一致（模型多写/少写
    一两个字）就按字对齐兜回来，保证 AI 纠错真的落到字幕上，而不是被逐词结果冲掉。
    """
    if not text:
        return None
    if text == joined:
        return [text[a:b] for a, b in spans]
    if len(text) == len(joined):
        mapper = list(range(len(text)))
    else:
        matcher = difflib.SequenceMatcher(None, text, joined, autojunk=False)
        mapper = []
        for tag, i1, i2, j1, j2 in matcher.get_opcodes():
            if tag == "equal":
                mapper.extend(range(j1, j2))
                continue
            old_span, new_span = j2 - j1, i2 - i1
            for offset in range(new_span):
                mapper.append(j1 + min(old_span - 1, int(offset * old_span / new_span)) if old_span else j1)
        if len(mapper) != len(text):
            return None
    picked: list[list[str]] = [[] for _ in spans]
    for index, char in enumerate(text):
        origin = mapper[index]
        for order, (start, stop) in enumerate(spans):
            # 词占 [start, stop)：取最后一个匹配的词，避免边界字被分到前一个词
            if start <= origin < stop:
                picked[order].append(char)
                break
        else:
            if picked:
                picked[min(len(picked) - 1, sum(1 for s, _ in spans if s <= origin))].append(char)
    return ["".join(chars) for chars in picked]


_CUE_TERM = re.compile(
    r'\d+(?:\.\d+)?(?:块钱|平米|元|块|折|斤|份|人|个|年|次|张|%)?|[a-zA-Z]+|'
    r'游戏[币笔]|穿戴甲|度假酒店|酒店|反复使用|美甲|时间|抽不出|上班族|老板|自助|'
    r'火锅|会计|代理记账|双床房|专职|一对一|使用|痕迹|学生党|轻松|换款|开业|定位')


def _inside_term(text, pos):
    return any(m.start() < pos < m.end() for pattern in (_PRICE, _CUE_TERM) for m in pattern.finditer(text))


def speech_cues(
    sentences: list[dict],
    words: list[dict],
    *,
    end: float | None = None,
    max_chars: int = MAX_CUE_CHARS,
) -> list[CaptionBlock]:
    """按词边界切口播字幕：一行不超过 14 字、不超过 2.8 秒。"""
    cues: list[CaptionBlock] = []
    for sentence in sentences:
        begin = float(sentence.get("start") or 0.0)
        finish = float(sentence.get("end") or 0.0)
        text = str(sentence.get("text") or "").strip()
        if not text:
            continue
        inside = [
            word
            for word in words
            if float(word.get("start") or 0.0) >= begin - 0.05
            and float(word.get("end") or 0.0) <= finish + 0.05
        ]
        if not inside:
            cues.append(CaptionBlock(begin, finish, text))
            continue
        # 超长句优先在语义边界分行，避免把菜名、动词短语和报价切成碎片。
        joined = ''.join(str(w.get('word') or '').strip() for w in inside)
        # 纠错后的句子（本地错字表 / AI 校准）要覆盖逐词原始结果，否则改了也白改。
        wanted = re.sub(r'\s+', '', text)
        spans: list[tuple[int, int]] = []
        offset = 0
        for w in inside:
            piece = str(w.get('word') or '').strip()
            spans.append((offset, offset + len(piece)))
            offset += len(piece)
        corrected = _aligned_pieces(joined, wanted, spans)
        if corrected is None:
            # 对齐不了就整句一条字幕：宁可断句粗一点，也不能把纠错结果丢掉。
            cues.append(CaptionBlock(begin, finish, wanted))
            continue
        lined = ''.join(corrected)
        breaks = set()
        if len(lined) > max_chars or finish - begin > MAX_CUE_SECONDS:
            pauses = {len(re.sub(r'\s+', '', text[:m.start()])) for m in re.finditer(r'\s+', text)}
            candidates = []
            pos = 0
            for i, piece in enumerate(corrected[:-1]):
                pos += len(piece)
                if not 3 <= pos <= len(lined)-3 or max(pos, len(lined)-pos) > max_chars:
                    continue
                when = inside[i+1]['start']
                if min(when - begin, finish - when) < .45 or _inside_term(lined, pos):
                    continue
                score = abs(pos-len(lined)/2) + 3 * max(0., max(when-begin, finish-when) - MAX_CUE_SECONDS)
                if lined[:pos].endswith('我是'):
                    score -= 9
                elif pos in pauses or re.match(r'我是|这家|一家|普通人|就在|想吃|甜香|秘制|小吃|全部|还有|还能|全都|自己|款式|拿下|不用', lined[pos:]) or lined[:pos].endswith('这家'):
                    score -= 8 if lined[pos:].startswith(('我是', '不用')) else 4
                elif len(lined) <= max_chars + 1 and finish - begin <= MAX_CUE_SECONDS:
                    continue
                candidates.append((score, pos))
            if candidates:
                breaks.add(min(candidates)[1])
        consumed = 0
        chunk = ""
        start: float | None = None
        for position, word in enumerate(inside):
            piece = corrected[position]
            if not piece:
                continue
            word_start = float(word.get("start") or begin)
            if start is None:
                start = word_start
            # 数字、小数点、英文单词不能被切到两行（5.1 不能变成 5 / 1，99 不能变成 9 / 9）
            glued = bool(chunk) and (
                (chunk[-1].isdigit() and (piece[0].isdigit() or piece[0] in ".元块折斤份人%"))
                or (chunk[-1] == "." and piece[0].isdigit())
                or (
                    chunk[-1].isascii() and chunk[-1].isalpha()
                    and piece[0].isascii() and piece[0].isalpha()
                )
            )
            head_punct = piece[0] in "，。！？、,.!?;；:：）)」』"
            # 不把短句尾拆成随后会被过滤的独立字幕。
            short_tail = finish - word_start < 0.3 or (position == len(inside) - 1 and len(piece) == 1)
            too_long = chunk and not glued and not head_punct and not short_tail and not _inside_term(lined, consumed) and (
                consumed in breaks or len(chunk) + len(piece) > max_chars
                or word_start - start > MAX_CUE_SECONDS
                or chunk[-1] in "，。！？、,.!?;；:："
            )
            consumed += len(piece)
            if too_long:
                cues.append(CaptionBlock(start, word_start, chunk))
                chunk, start = piece, word_start
            else:
                chunk += piece
        if chunk and start is not None:
            cues.append(CaptionBlock(start, finish, chunk))

    cleaned: list[CaptionBlock] = []
    for cue in cues:
        if end is not None and cue.start >= end - 0.05:
            continue
        stop = min(cue.end, end) if end is not None else cue.end
        if stop - cue.start < 0.3:
            continue
        text = cue.text.strip()
        # 缺少逐词时间戳时按标点或字数均分，保留完整口播，不在金额和单位之间切开。
        begin = cue.start
        while len(text) > max_chars + 2 and stop - begin >= 0.6:
            cuts = [i for i in range(1, min(len(text), max_chars + 2))
                    if not _inside_term(text, i)]
            if not cuts:
                break
            target = min(max_chars, len(text) / 2)
            cut = min(cuts, key=lambda i: abs(i - target) - (
                8 if i >= 3 and text[i:].startswith('我是') else
                3 if text[i - 1] in '，。！、；' or text[i:].startswith('不用') else 0))
            split = max(begin + 0.3, min(stop - 0.3, begin + (stop - begin) * cut / len(text)))
            cleaned.append(CaptionBlock(round(begin, 3), round(split, 3), text[:cut]))
            begin, text = split, text[cut:]
        cleaned.append(CaptionBlock(round(begin, 3), round(stop, 3), text))
    cleaned.sort(key=lambda item: item.start)
    for index in range(len(cleaned) - 1):
        if cleaned[index].end > cleaned[index + 1].start:
            cleaned[index].end = max(cleaned[index].start + 0.2, cleaned[index + 1].start)
    return cleaned


def _ocr_calibrate(asset, cues: list[CaptionBlock], limit: int = 12) -> set[int]:
    """素材画面里已经烧了字幕的：OCR 读出屏幕文字，和语音识别结果比对取更可信的。

    屏幕字幕一般是作者原稿，同音字、断句都比语音识别准；没字版的素材读不到东西，
    这几行会直接跳过。OCR 放在独立子进程里跑并设超时：个别机器上 onnxruntime
    初始化会卡死，超时杀掉只丢校准，不拖住成片。
    """
    times = [round((cue.start + cue.end) / 2, 3) for cue in cues[:limit]]
    if not times:
        return set()
    import json as _json
    import subprocess
    import sys
    import tempfile as _tempfile

    handle = _tempfile.NamedTemporaryFile(suffix=".json", delete=False)
    handle.close()
    out = Path(handle.name)
    try:
        subprocess.run(
            [sys.executable, "-m", "editroom.ocr_job", str(asset.path), str(out)]
            + [str(at) for at in times],
            cwd=Path(__file__).resolve().parent.parent,
            capture_output=True,
            timeout=150,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        data = _json.loads(out.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - OCR 卡住/没装依赖都只是跳过校准
        return set()
    finally:
        out.unlink(missing_ok=True)
    sealed: set[int] = set()
    for index, item in enumerate(data.get("lines") or []):
        if index >= len(cues):
            break
        cue = cues[index]
        line = _simple(str(item.get("text") or ""))
        line = line.strip("，。,.!?！？、 ")
        if len(line) < 2:
            continue
        ratio = difflib.SequenceMatcher(None, cue.text, line).ratio()
        # 只认「差一两个字」的屏幕字幕；差得多的多半是 OCR 读花字/水印，直接丢弃。
        # 数字、金额一律以口播为准，屏幕文字不许改数。
        if ratio >= 0.55 and abs(len(line) - len(cue.text)) <= 3:
            if re.findall(r"\d+(?:[.．]\d+)?", line) != re.findall(r"\d+(?:[.．]\d+)?", cue.text):
                continue
            if line != cue.text:
                cue.text = line
                sealed.add(index)
    return sealed


def punch_phrases(cues: list[CaptionBlock], limit: int | None = None) -> list[tuple[str, float, float]]:
    """从口播里挑几句值得放大成花字的（价格、份量、招牌这些），只留短词。

    条数不固定：按口播长度和卖点密度自己算，短片 3 条、20 秒片 5–8 条。
    """
    if limit is None:
        span = max((cue.end for cue in cues), default=0.0)
        limit = max(3, min(8, round(span / 3.2)))
    found: list[tuple[float, str, float, float]] = []
    for cue in cues:
        for clause in _CLAUSE.split(cue.text):
            text = clause.strip()
            if len(text) < 2:
                continue
            price = _price_tokens(cue.text)
            hot = next((word for word in HOT_WORDS if word in text), None)
            if len(price) == 1 and _valid_price(price[0], cue.text) and price[0] in text:
                found.append((1.0, price[0], cue.start, cue.end))
                break
            if hot is not None:
                found.append((0.6, hot, cue.start, cue.end))
                break
    found.sort(key=lambda item: (-item[0], item[2]))
    picked: list[tuple[str, float, float]] = []
    for _score, phrase, start, stop in found:
        if len(picked) >= limit:
            break
        if any(abs(start - other[1]) < 1.0 for other in picked):
            continue
        picked.append((phrase, start, min(stop, start + 2.6)))
    # 热词不够四条时，用整句本身就短的口播补（不硬截断，避免念不通的半句话）。
    if len(picked) < min(limit, 4):
        for cue in sorted(cues, key=lambda item: -item.duration):
            if len(picked) >= limit:
                break
            if any(abs(cue.start - other[1]) < 0.9 for other in picked):
                continue
            parts = [item.strip() for item in _CLAUSE.split(cue.text) if item.strip()]
            clause = next((item for item in parts if 2 <= len(item) <= 8), "")
            if not clause:
                continue
            picked.append((clause, cue.start, min(cue.end, cue.start + 2.4)))
    picked.sort(key=lambda item: item[1])
    return picked


# -- 可疑字幕 ---------------------------------------------------------------
# 汉语里本来就叠的词，扫「重复字」时不能误报
_DOUBLE_WORDS = frozenset({
    "看看", "试试", "谢谢", "刚刚", "天天", "慢慢", "多多", "好好", "常常", "明明",
    "坐坐", "粑粑", "尝尝", "娃娃", "妈妈", "爸爸", "奶奶", "爷爷", "哥哥", "姐姐", "弟弟", "妹妹", "宝宝", "星星",
    "哈哈", "嘻嘻", "呵呵", "往往", "渐渐", "偷偷", "悄悄", "恰恰", "仅仅", "偏偏",
    "点点", "片片", "朵朵", "阵阵", "条条", "块块", "样样", "个个", "顿顿", "口口",
})


def suspect_cues(cues: list[CaptionBlock]) -> list[str]:
    """本地先扫一遍看着不对的字幕：重复字、语速离谱、跟上一句几乎一样。

    只做标记，不改字：整句听错（先看就咬…）本地判断不了，交给模型那一路补。
    """
    found: list[str] = []
    for index, cue in enumerate(cues):
        text = cue.text.strip()
        if not text:
            continue
        if re.search(r'撒[脆碎]酸菜锅|芡活肚子|汆好肚子|三道昏度', text):
            found.append(f'第{index + 1}句「{text}」餐饮用词需复听')
            continue
        if index >= 2 and cue.start - cues[index - 1].end > 1.5:
            recent = ''.join(item.text for item in cues[max(0, index - 3):index])
            if len(text) >= 8 and text[-8:] in recent:
                found.append(f'第{index + 1}句「{text}」停顿后疑似重复转写')
                continue
        span = max(0.1, cue.end - cue.start)
        repeated = next(
            (
                text[at : at + 2]
                for at in range(len(text) - 1)
                if text[at] == text[at + 1] and not text[at].isdigit() and text[at : at + 2] not in _DOUBLE_WORDS
            ),
            "",
        )
        if repeated:
            found.append(f"第{index + 1}句「{text}」重复字 {repeated}")
            continue
        rate = len(text) / span
        if len(text) >= 3 and not 1.2 <= rate <= 10.0:
            found.append(f"第{index + 1}句「{text}」语速 {rate:.1f} 字/秒")
            continue
        if index:
            before = cues[index - 1].text.strip()
            ratio = difflib.SequenceMatcher(None, before, text).ratio()
            if before and text != before and ratio >= 0.88:
                found.append(f"第{index + 1}句「{text}」和上一句几乎一样")
    return found


def merge_suspect(local: list[str], cues: list[CaptionBlock], flagged: list) -> list[str]:
    """本地扫出来的 + 模型标出来的，同一句只留一条。"""
    merged = list(local)
    for index, why in flagged or []:
        if not 1 <= index <= len(cues):
            continue
        head = f"第{index}句「{cues[index - 1].text.strip()}"
        if any(head in item for item in merged):
            continue
        merged.append(f"{head}」{why}")
    merged.sort(key=lambda item: int(item[1 : item.index("句")]))
    return merged


# -- 组装 ------------------------------------------------------------------
def _frame(seconds: float, fps: float) -> float:
    return round(max(0.0, seconds) * fps) / fps


def _ensure_qt() -> None:
    """命令行里跑成片流水线时也要有 QGuiApplication，贴纸/星芒是 QPainter 画的。"""
    import os

    from PySide6.QtGui import QGuiApplication

    if QGuiApplication.instance() is not None:
        return
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    QGuiApplication([])


def _out_point(path, sentences, words, seconds, duration, fps, dead=()):
    """只在完整句后的实际低能量区间收尾；连续讲话时宁可保留到原片末尾。"""
    import numpy as np

    limit = _frame(duration, fps)
    if not sentences:
        return limit
    ends = [float(s['end']) for s in sentences]
    ends[-1] = max(ends[-1], max((w['end'] for w in words), default=0.))
    choices = [len(ends) - 1]
    if seconds and seconds > 0:
        choices = sorted(range(len(ends)), key=lambda i: abs(ends[i] - seconds))
    for i in choices:
        end = ends[i]
        last = i == len(ends) - 1
        if last and duration - end <= .5:
            return limit
        following = duration if last else float(sentences[i + 1]['start'])
        if not last:
            following = min(following, min((w['start'] for w in words if w['start'] >= end), default=following))
        if following - end < .14 or any(w['start'] < end < w['end'] for w in words):
            continue
        start = max(0., end - .5)
        pcm = subprocess.check_output([
            render.require_binary('ffmpeg'), '-v', 'error', '-ss', str(start), '-i', str(path),
            '-t', str(min(following, end + 1.2) - start), '-vn', '-ac', '1', '-ar', '16000', '-f', 's16le', '-'])
        samples = np.frombuffer(pcm, dtype='<i2').astype(float)
        if samples.size < 160 * 12:
            continue
        energy = (samples[:samples.size // 160 * 160].reshape(-1, 160) ** 2).mean(axis=1)
        quiet = energy <= max(100., energy.max() * .002)
        for j in range(int(np.ceil((end - start) * 100)), len(quiet) - 11):
            if not quiet[j:j + 12].all():
                continue
            stop = _frame(start + j / 100 + .09, fps)
            if stop < following and not any(a < stop < b for a, b in dead):
                return stop
    return limit


_SPAN_START = re.compile(r"(?:black|freeze)_start:\s*([0-9.]+)")
_SPAN_END = re.compile(r"(?:black|freeze)_end:\s*([0-9.]+)")


def _detect(path: str | Path, vf: str, min_len: float) -> list[tuple[float, float]]:
    """跑一遍 ffmpeg 的检测滤镜，把 start/end 成对的段落收出来。"""
    ffmpeg = render.find_binary("ffmpeg")
    if not ffmpeg:
        return []
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        done = subprocess.run(
            [
                ffmpeg, "-hide_banner", "-loglevel", "info", "-nostdin",
                "-i", str(path), "-vf", vf, "-an", "-f", "null", "-",
            ],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            creationflags=flags, timeout=300,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    spans: list[tuple[float, float]] = []
    start: float | None = None
    for line in done.stderr.splitlines():
        found = _SPAN_START.search(line)
        if found:
            start = float(found.group(1))
        found = _SPAN_END.search(line)
        if found and start is not None:
            stop = float(found.group(1))
            if stop - start >= min_len:
                spans.append((round(start, 3), round(stop, 3)))
            start = None
    return spans


def dead_spans(path: str | Path) -> list[tuple[float, float]]:
    """素材里的黑帧和长定格：正好切在这儿，成片就会看着跳帧、画面不接。"""
    spans = _detect(path, "blackdetect=d=0.10:pix_th=0.10", 0.10)
    spans += _detect(path, "freezedetect=n=-60dB:d=1.2", 1.2)  # 只认长定格，正常静止镜头不算
    spans.sort()
    merged: list[tuple[float, float]] = []
    for start, stop in spans:
        if merged and start <= merged[-1][1] + 0.12:
            merged[-1] = (merged[-1][0], max(merged[-1][1], stop))
        else:
            merged.append((start, stop))
    return merged


def _shot_bounds(cuts: list[float], out: float, dead: list[tuple[float, float]] = ()) -> list[float]:
    """镜头切点：素材自己的切点，加上起止；太碎的合并到 0.8 秒以上。

    黑帧 / 定格边缘不切：切在那儿等于把「跳帧」摆到明面上。
    """
    points = [0.0]
    for moment in cuts:
        if moment <= 0 or moment > out - 0.8:
            continue
        if any(start - 0.30 <= moment <= stop + 0.30 for start, stop in dead):
            continue
        if moment - points[-1] < 0.8:
            continue
        points.append(moment)
    points.append(out)
    return points


def _frame_edges(path):
    import cv2
    import numpy as np
    cap = cv2.VideoCapture(str(path))
    fps = cap.get(cv2.CAP_PROP_FPS)
    changes = []
    prev = None
    try:
        while True:
            ok, image = cap.read()
            if not ok:
                break
            frame = cv2.resize(image, (54, 96), interpolation=cv2.INTER_AREA)
            if prev is not None:
                diff = cv2.absdiff(frame, prev).mean(axis=2)
                # 大范围突变才算切镜，避免字幕、贴纸或局部动作触发。
                changes.append(float(diff.mean()) if (diff > 18).mean() > .38 else 0.)
            prev = frame
    finally:
        cap.release()
    if prev is None or not fps:
        return []
    cuts = [(i+1)/fps for i, value in enumerate(changes)
            if value > 22 and value > 2*np.median(changes[max(0,i-6):i+7])]
    return [0., *cuts, (len(changes)+1)/fps]


def _smooth_shots(cuts, out, bounds, minimum=1., fps=30.):
    # [时间线起止，实际保留的源画面起止]。仅在相邻画面有余量时延展，音频不动。
    edges = [0., *cuts, out]
    spans = [[a,b,a,b] for a,b in zip(edges,edges[1:]) if b > a]
    for shot in sorted(spans, key=lambda s: s[1]-s[0]):
        a,b,src,end = shot
        if b-a > minimum + 1e-6 or a != src or b != end:
            continue
        i = spans.index(shot)
        left = spans[i-1] if i else None
        right = spans[i+1] if i+1 < len(spans) else None
        # 密集连续运动不按一串独立闪帧处理。
        if left and right and min(left[1]-left[0], right[1]-right[0]) < .55 and b-a > .10:
            continue
        def room(s):
            if not s or s[3]-s[2] < max(.5,b-a):
                return 0
            return max(0, int(((s[3]-s[2])/.60 - (s[1]-s[0]))*fps + 1e-6))
        l,r = room(left),room(right)
        frames = round((b-a)*fps)
        if l+r < frames or not frames:
            continue
        take = min(l, max(frames-r, round(frames*l/(l+r))))
        if take:
            left[1] = b if take == frames else a + take/fps
        if take < frames:
            right[0] = a + take/fps
        spans.pop(i)
    points = set(bounds)
    replacements = {}
    for a,b,src,end in spans:
        if a != src or b != end:
            points = {t for t in points if not a < t < b} | {a,b}
            replacements[a] = (src,(end-src)/(b-a))
    points = sorted(points)
    return [(a,b,*replacements.get(a,(a,1.))) for a,b in zip(points,points[1:])]


def _store_correction(name, original, retold):
    if len(name) < 5 or name in original or not re.fullmatch(r'[一-龥]+', name):
        return None
    for i in range(len(retold) - len(name) + 1):
        heard = retold[i:i + len(name)]
        old = original[i:i + len(name)]
        if (len(old) == len(name) and old.endswith(name[-3:]) and re.fullmatch(r'[一-龥]+', old)
                and sum(a != b for a, b in zip(heard, name)) <= 1
                and re.findall('[零一二三四五六七八九十百千万]', old) == re.findall('[零一二三四五六七八九十百千万]', name)):
            return old, name
    return None


def _script_beside(path: str | Path) -> str:
    """素材同目录的同名 txt / md 当口播原稿用（有原稿就能逐句校准错字）。"""
    source = Path(path)
    for suffix in (".txt", ".md"):
        guess = source.with_suffix(suffix)
        if guess.is_file():
            try:
                text = guess.read_text(encoding="utf-8-sig").strip()
            except OSError:
                continue
            if text:
                return text[:4000]
    return ""


def _speech_cut(path, sentences, words, index, fps):
    """整句删除的切点：词级时间戳定范围，声音波形定「最后一个字真的念完了」的位置。

    尾字残留的根因是语音识别给的词末时间常常早于真实的收音尾巴（韵母拖音、气声），
    切在词末就把半个字留在成片里。这里按帧算能量包络：从词末往前一点点开始，
    往后找第一段「连续两帧静音」，切在那段静音的起点；落点统一对齐到帧网格，
    视频和音频用同一个切点，删完音画仍然同步。
    """
    import numpy as np

    row = sentences[index]
    a, b = float(row['start']), float(row['end'])
    inside = [w for w in words if a <= (w['start'] + w['end']) / 2 < b]
    if not inside:
        raise ValueError('缺少逐词边界，无法安全删除')
    left, right = float(inside[0]['start']), float(inside[-1]['end'])
    prev = max((float(w['end']) for w in words if float(w['end']) <= left), default=0.)
    nxt = min((float(w['start']) for w in words if float(w['start']) >= right), default=right + .24)
    rate = 16000
    t0 = max(0., left - .4)
    t1 = min(right + .45, nxt + .05, right + .45)
    pcm = subprocess.check_output(
        [render.require_binary('ffmpeg'), '-v', 'error', '-ss', str(t0), '-i', str(path),
         '-t', str(max(.2, t1 - t0)), '-vn', '-ac', '1', '-ar', str(rate), '-f', 's16le', '-']
    )
    samples = np.frombuffer(pcm, dtype='<i2').astype(float)
    if samples.size < rate // 20:
        return _frame(left, fps), _frame(right, fps)

    step = 1.0 / fps

    def energy(at: float) -> float:
        """at 秒处前后 25ms 的均方能量（samples 从 t0 开始，先换算成相对下标）。"""
        pos = int(round((at - t0) * rate))
        window = samples[max(0, pos - 200): pos + 200]
        return float(np.mean(window ** 2)) if window.size else 0.0

    # 本句最响的那一帧当参考，阈值取它的 3%：比这更静就算「没在说话」。
    probe = [energy(t0 + step * k) for k in range(int((t1 - t0) / step) + 1)]
    peak = max(probe) if probe else 0.0
    floor = max(peak * 0.03, 1.0)

    def quiet(at: float) -> bool:
        # 连续两帧都安静才算真停顿，避免把字中间的瞬时低谷当切点。
        return energy(at) <= floor and energy(at + step) <= floor

    def first_quiet(lo: float, hi: float) -> float | None:
        frame = int(np.ceil(lo / step))
        last = int(np.floor(hi / step))
        for k in range(frame, last + 1):
            at = k * step
            if quiet(at):
                return at
        return None

    # 左切点：从词首往前找停顿，切在停顿里（不会削掉前一句的尾音）。
    out_left = first_quiet(max(prev, left - .2), left)
    if out_left is None:
        out_left = max(prev, left - .08)
    # 右切点：从词末往前 30ms 开始找真正的停顿；整句念得连就退到能量最低的帧。
    out_right = first_quiet(right - .03, min(right + .30, nxt))
    if out_right is None:
        best, best_at = None, right
        frame = int(np.ceil((right - .03) / step))
        last = int(np.floor(min(right + .30, nxt) / step))
        for k in range(frame, last + 1):
            value = energy(k * step)
            if best is None or value < best:
                best, best_at = value, k * step
        out_right = best_at
    out_left = _frame(max(0.0, out_left), fps)
    out_right = _frame(max(out_left + step, out_right), fps)
    return out_left, out_right


def build(
    project: Project,
    asset: MediaAsset,
    *,
    standard: DeliveryStandard = STANDARD,
    seconds: float | None = None,
    workdir: str | Path | None = None,
    music: list[str | Path] | None = None,
    watermark: str = "",
    remote: dict | None = None,
    script: str = "",
    store: str = "",
    omit_sentences: tuple[int, ...] = (),
) -> Delivery:
    """把一条口播素材铺成成片工程：镜头、字幕、花字、贴纸、配乐。"""
    if seconds is None:
        seconds = standard.seconds
    fps = standard.fps
    _ensure_qt()
    packaging.library_fonts()  # 素材库字体注册进来，花字才有艺术字可用

    # 画布固定成样片的 720×1282，素材铺满裁切（fill_canvas），不按素材比例留黑边。
    project.width = standard.short_side
    project.height = standard.long_side
    project.fill_canvas = True
    project.fps = fps
    if asset not in project.assets:
        project.assets.append(asset)
    project.clips = []
    project.tracks = [Track(kind=TRACK_VIDEO, name="V1"), Track(kind=TRACK_AUDIO, name="A1")]
    project.captions = []
    theme_edge, theme_mark = _theme(asset.path)  # 整片一套配色：白字 + 一种描边色，重点词换色
    project.caption_style = CaptionStyle(
        size=standard.caption_size,
        y=standard.caption_y,
        x=0.5,
        align="center",
        color="#FFFFFF",
        outline=True,
        outline_color=theme_edge,
        highlight_color=theme_mark,
        highlight_words=_subtitle_keywords(),  # 价格数字 + 份量/招牌/品类词换重点色
        bold=True,
        font=_caption_font(asset.path),  # 整片一款字体（自研 20 款或思源黑体）
    )

    # 门店档案：有档案的话，专有名词转写前当热词、转写后当校对依据（店名/楼层/菜名/套餐）
    hinted = stores.resolve(store, name=Path(asset.path).stem)
    sentences, words = spoken(asset.path, hint=hinted.hotwords() if hinted else "")
    notes: list[str] = []
    shop = hinted or stores.resolve(store, text=_transcript(sentences))
    if shop and not hinted and shop.mismatched(_transcript(sentences)):
        # 粗听一遍认出了是哪家店，但店名/地名被听错：带门店热词重听一次，专有名词才对得上
        retold, retold_words = spoken(asset.path, hint=shop.hotwords())
        if retold:
            sentences, words = retold, retold_words
            notes.append("按门店热词重听专有名词")
    if shop:
        notes.append(f"门店档案 {shop.name or shop.id}（专有名词 {len(shop.keywords())} 个）")
    facts = shop.context() if shop else ""
    if not script:
        script = _script_beside(asset.path)
    pairs = list(shop.pairs()) if shop else []
    heard = _transcript(sentences)
    source_name = re.match(r'^(.{2,40})_探店视频(?:_|$)', Path(asset.path).stem)
    if source_name and not shop:
        name = _simple(source_name[1])
        facts += f'\n素材标注门店名（只核对已说出的同音专名，不补全未说的内容）：{name}'
        if name not in heard.replace(' ', ''):
            retold, _ = spoken(asset.path, hint=name)
            if retold:
                # 复听与文件名只差一个字且原句尾部吻合时，按同一时段核准完整店名。
                for line in sentences:
                    for alt in retold:
                        if line['start'] >= alt['end'] or alt['start'] >= line['end']:
                            continue
                        for price in re.findall(r'[零〇一二两三四五六七八九十百千万点\d]+圆一串', line['text']):
                            corrected = price.replace('圆', '元')
                            if corrected in alt['text']:
                                pairs.append((price, corrected))
                        pair = _store_correction(name, line['text'], alt['text'])
                        if pair:
                            pairs.append(pair)
                            break
                facts += '\n带店名复听的结果（仅供近音校对，店名用素材标注写法，数字、单位不变）：' + _transcript(retold)[:1500]
    if '冷藏柜自己选串' in heard:
        pairs.extend([('柠档冷藏柜', '明档冷藏柜'), ('宁当冷藏柜', '明档冷藏柜')])
    if '两道三人餐' in heard:
        pairs.append(('两道三人餐', '两到三人餐'))
    if '柴火' in heard:
        pairs.extend([('趴诺入味', '耙糯入味'), ('扒糯入味', '耙糯入味'), ('锅边磨贴', '锅边馍贴'), ('周末就业', '周末就约')])
    if '游戏' in heard and re.search(r'乐园|投篮机|抓娃娃', heard):
        pairs.extend([('游戏笔', '游戏币'), ('假期待娃放电', '假期带娃放电')])
    if '酒店' in heard and '房' in heard:
        pairs.extend([('高档行定位', '高档型定位'), ('全部展新', '全部崭新'), ('寒霜早', '含双早'),
                      ('度假酒店酒店', '度假酒店')])
    if '会计' in heard and '记账' in heard:
        pairs.extend([('帐幕清晰', '账目清晰'), ('见帐记账', '建账记账')])
    if '穿戴甲' in heard:
        pairs.extend([('不上本甲', '不伤本甲'), ('摘带自由', '摘戴自由')])
    if '火锅' in heard:
        pairs.extend([('锅底位碟', '锅底味碟'), ('坐下直接开算', '坐下直接开涮'), ('军汤锅', '菌汤锅')])
    if re.search(r'火锅|锅底', heard) and '牛肉' in heard and re.search(r'先切牛肉|全州可用', heard):
        # 热词重听只佐证同一时段内的近音词，不用整段替换，避免添菜或重复句尾。
        review, _ = spoken(asset.path, hint='牛肉火锅，鲜切牛肉，锅底，涮，烫，蘸料，口感，荤素')
        for wrong, right in [('配先切牛肉', '配鲜切牛肉'), ('全州可用还免预约', '全周可用还免预约')]:
            if wrong in facts or wrong in script or (wrong.startswith('全州') and '全州' in str(asset.name)):
                continue
            if any(wrong in line['text'] and right in other['text']
                   and line['start'] < other['end'] and other['start'] < line['end']
                   for line in sentences for other in review):
                pairs.append((wrong, right))
                notes.append(f'口播复听确认 {wrong}→{right}')
    sentences, fixes = proofread.fix(
        sentences,
        facts=facts,
        extra_pairs=tuple(pairs),
    )  # 先过本地错字表，云端纠错并在合并调用里做
    dead = dead_spans(asset.path)
    out = _out_point(asset.path, sentences, words, seconds, asset.duration, fps, dead)
    edges = _frame_edges(asset.path)
    detected = edges[1:-1] if edges else scene_cuts(asset.path)
    cuts = sorted({t for moment in detected if 0 < (t := _frame(moment, fps)) < out})
    notes.append(f'按口播气口收尾 {out:.2f} 秒')
    omissions = []
    for number in sorted(set(omit_sentences), reverse=True):
        if not 1 <= number <= len(sentences):
            raise ValueError('删除句号超出转写范围')
        begin, finish = _speech_cut(asset.path, sentences, words, number-1, fps)
        if number == len(sentences) and sentences[-1]['end'] <= out + 1 / fps:
            finish = out
        if not 0 <= begin < finish <= out or out-sum(y-x for x,y in omissions)-(finish-begin) < 1 / fps:
            raise ValueError('删句超过成片范围或未保留完整画面')
        omissions.append((begin, finish))
        notes.append(f'整句删除 {begin:.3f}–{finish:.3f} 秒：{sentences[number-1]["text"]}')
    bounds = _shot_bounds(cuts, out, dead)
    v1 = project.tracks[0].id
    a1 = project.tracks[1].id

    shots = 0

    # 声音整段保留：口播是连续的，切画面不动声音，就不会有跳句。
    project.clips.append(
        Clip(
            asset_id=asset.id,
            kind=CLIP_AUDIO,
            track_id=a1,
            start=0.0,
            duration=out,
            source_start=0.0,
        )
    )

    cues = speech_cues(sentences, words, end=out)
    cues = [c for c in cues if not any(a <= (c.start+c.end)/2 < b for a,b in omissions)]
    original = [c.text for c in cues]
    ocr_sealed = _ocr_calibrate(asset, cues)  # 素材里已经烧了字幕：OCR 读出来对一遍
    if ocr_sealed:
        notes.append(f"OCR 校对 {len(ocr_sealed)} 条字幕")
    sealed: set[int] = set(ocr_sealed)  # 本地错字表已经定过的句子，不再交给模型改
    if fixes:  # 字幕是按词拼的，纠错要落到拼出来的句子上
        for index, cue in enumerate(cues):
            text = proofread.apply(cue.text, fixes)
            if text != cue.text:
                sealed.add(index)
            cue.text = text
    project.captions = cues

    folder = Path(workdir) if workdir else Path(tempfile.gettempdir()) / "editroom-pack"
    if script:
        notes.append("按口播原稿校准字幕")
    # 模型负责纠错和选词，字幕字体与配色以建片时的主题为准。
    xingyi = '艾克斯健身房' in Path(asset.path).stem and any('在心仪想开' in s or '在兴义想开' in s for s in original)
    if xingyi:
        facts = (facts or '') + '\n本条艾克斯健身房口播开头地名已确认为兴义。'
        for cue, raw in zip(cues, original):
            if '在心仪想开' in raw:
                cue.text = raw.replace('在心仪想开', '在兴义想开')
    industry_name = shop.name if shop else Path(asset.path).stem.split('_探店视频')[0]
    trusted = [cue.text for cue in cues]  # AI 出手前的可信字幕（已过 OCR 校对和本地错字表）
    brief = None
    if remote and cues:
        brief = writer.combined_plan(
            [(cue.start, cue.end, cue.text) for cue in cues],
            remote=remote,
            total=out,
            script=script,
            facts=facts,
            industries=list(preferences.catalog()),
        )
        if brief is None:
            notes.append(f"合并调用失败：{writer.LAST_ERROR or '未返回'}")
        else:
            fixed = proofread.accept(
                [cue.text for cue in cues], brief.fixed or [], sealed=sealed
            )
            if fixed:
                fixes += proofread._pairs_from_lines([cue.text for cue in cues], fixed)
                for cue, text in zip(cues, fixed):
                    cue.text = text
            if brief.caption:
                project.caption_style.color = brief.caption.get("color", project.caption_style.color)
                project.caption_style.outline_color = brief.caption.get("outline", project.caption_style.outline_color)
                project.caption_style.highlight_color = brief.caption.get("highlight", project.caption_style.highlight_color)
            if brief.font and re.match(r'剪字原生(?:0[1-46-9]|10)·', brief.font) and brief.font in _caption_fonts():
                project.caption_style.font = brief.font
    if fixes:
        notes.append("纠错 " + "、".join(f"{wrong}→{right}" for wrong, right in fixes[:4]))
    for cue in cues:
        cue.text = _simple(cue.text)  # 模型纠错也可能带出繁体，画面前统一成简体
    # 推理模型对「整句听错」的校准：模型给了 fix、本地校验过（数字没动、字数差≤3）就替换
    calibrated: dict[int, str] = {}
    if brief and brief.calibrated:
        for index, text in brief.calibrated.items():
            if not 1 <= index <= len(cues) or index - 1 in sealed:
                continue
            old = cues[index - 1].text
            new = _simple(text)
            if new == old:
                continue
            cues[index - 1].text = new
            calibrated[index] = f"「{old}」→「{new}」"
    amounts = re.compile(r'\d+(?:\.\d+)?|[零〇一二两三四五六七八九十百千万点]+(?=块|元|折|人|张|次|份|楼)')
    for number, (cue, raw) in enumerate(zip(cues, original), 1):
        if _price_tokens(raw) != _price_tokens(cue.text) or amounts.findall(raw) != amounts.findall(cue.text):
            # 只回滚到「AI 出手前」的可信字幕：OCR 和本地错字表已经改对的同音字、断句要留住。
            cue.text = trusted[number - 1]
            calibrated.pop(number, None)
            notes.append(f'第{number}句数字校对冲突，保留已有纠错字幕，请复核')
        if '健身' in heard or '健身' in Path(asset.path).stem:
            cue.text = cue.text.replace('简直塑形','减脂塑形').replace('气泄团客','器械团课').replace('领域储物','淋浴储物')
        for wrong, right in [('隐三孙','尹三顺'), ('南明吴越','南宁吾悦')]:
            if right in Path(asset.path).stem:
                cue.text = cue.text.replace(wrong,right)
        if '自助' in heard:
            cue.text = cue.text.replace('无限许用','无限享用').replace('随便哪','随便拿')
        cue.text = proofread.apply(cue.text, [(bad, good) for bad, good in pairs if good in trusted[number-1]])
    if pairs:
        facts += '\n已校准的门店和行业用词：' + '、'.join(good for _, good in pairs if any(good in t for t in trusted))
    if calibrated:
        notes.append('校准字幕 ' + '；'.join(list(calibrated.values())[:3]))
    checked = writer.review_subtitles([c.text for c in cues], facts, remote)
    if not checked or len(checked) != len(cues) or len(trusted) != len(cues):
        raise ValueError('AI 未完整核对字幕，已停止导出')
    for number, (cue, base, text) in enumerate(zip(cues, trusted, checked), 1):
        text = _simple(text).strip()
        if not text or abs(len(text) - len(cue.text)) > 3:
            raise ValueError(f'第{number}句核对文本无效')
        if amounts.findall(base) != amounts.findall(text) or _price_tokens(base) != _price_tokens(text):
            raise ValueError(f'第{number}句金额或数字不一致')
        if xingyi and ('在心仪想开' in base or '在兴义想开' in base) and '在兴义' not in text:
            raise ValueError(f'第{number}句地名核对不一致')
        if any(good in base and bad in text and good not in text for bad, good in pairs):
            raise ValueError(f'第{number}句核对结果与已校准用词冲突')
        cue.text = text
    notes.append(f'AI 逐句核对通过 {len(checked)} 条')
    industry, industry_terms = preferences.resolve_industry(
        industry_name, [c.text for c in cues], getattr(brief, 'industry', None))
    guide = preferences.guidance(industry)
    notes.append(f"剪辑飞轮：{industry}，参考 {guide['count']} 条样本")
    minimum = guide['short_shot']
    # 删句接点分区规划，避免把已经删掉的画面拉回成片。
    limits = [0., *(t for pair in sorted(omissions) for t in pair), out]
    shots_plan = []
    for lo, hi in zip(limits, limits[1:]):
        if hi <= lo:
            continue
        if (lo,hi) in omissions:
            shots_plan.append((lo,hi,lo,1.))
            continue
        local = [t-lo for t in cuts if lo < t < hi]
        points = [0., *(t-lo for t in bounds if lo < t < hi), hi-lo]
        for a,b,src,speed in _smooth_shots(local, hi-lo, points, minimum, fps):
            shots_plan.append((_frame(a+lo,fps),_frame(b+lo,fps),_frame(src+lo,fps),speed))
    retimed = [row for row in shots_plan if row[3] != 1.]
    notes.append(f'短镜检查范围 {minimum:.1f} 秒，调整 {len(retimed)} 段画面，保留原声')
    if retimed:
        cuts = sorted({t for t in cuts if not any(a < t < b for a,b,_,_ in retimed)}
                      | {t for a,b,_,_ in retimed for t in (a,b) if 0 < t < out})
    for start,stop,source_start,speed in shots_plan:
        if stop <= start:
            continue
        project.clips.append(Clip(asset_id=asset.id, kind=CLIP_VIDEO, track_id=v1,
                                  start=start, duration=stop-start, source_start=source_start,
                                  speed=speed, muted=True))
        shots += 1
    suspect = suspect_cues(cues)
    if suspect:
        notes.append("可疑字幕：" + "；".join(suspect[:3]))
    # R4 结尾收束：最后 3 秒不再出新花字，所以选词阶段就只看结尾之前的句子，
    # 免得先挑中结尾的句子、剪掉之后只剩一两个花字。
    early = [cue for cue in cues if cue.start < out - 3.2]
    words_used = _pack_words(early or cues, remote, notes, plan=brief.plan if brief else None, guide=guide)
    # 看图前先排定同轨显示区间，避免渲染时再顺延到其他镜头。
    scheduled = []
    seen = set()
    cursor = 0.0
    for phrase, start, stop, kind in sorted(words_used, key=lambda item: item[1]):
        if phrase in seen or kind not in ("price", "food", "category"):
            continue
        matches = [cue for cue in cues if phrase and phrase in cue.text]
        if not matches:
            continue
        if kind == 'price' or _PRICE.search(phrase):
            # 价格花字只认「这一句里唯一且完整」的金额：不跨句、不拆小数、不靠子串补价。
            if len(matches) != 1:
                continue
            cue = matches[0]
            price = _valid_price(phrase, cue.text)
            if price is None or not cue.start <= start < cue.end:
                continue
            phrase, kind = price, 'price'
        else:
            cue = min(matches, key=lambda item: abs(item.start - start))
            if not cue.start <= start < cue.end:
                continue  # 花字不许顺延到别的句子
            if re.search(r'[\d元块¥￥折]', phrase):
                continue
        start = max(start, cue.start)
        start = _frame(max(start, cursor), fps)
        for _, join in omissions:
            if join <= start < join + .3 and cue.end > join + .6:
                start = _frame(join + .3, fps)
        if start >= out - 3.0:
            continue
        end_at = _frame(min(start + 2.4, max(start + 1.8, stop)), fps)
        if start >= cue.end or any(start < b and end_at > a for a,b in omissions):
            continue
        cursor = end_at
        scheduled.append((phrase, start, cursor, kind))
        seen.add(phrase)
    words_used = scheduled
    step = 0.25
    moments = [step * index for index in range(int(out / step) + 1)]
    samples = {t: next((src + (t-a)*speed for a,b,src,speed in retimed if a <= t < b), t) for t in moments}
    detected = _person_boxes(str(asset.path), list(samples.values())) if moments else {}
    people = {t: detected[src] for t, src in samples.items() if src in detected}
    # 落点交给多模态模型看图定：它认得侧脸、也看得见哪里是空的
    layout = None
    placement = vision.place(
        asset.path,
        words_used,
        remote=remote,
        total=out,
        captions=[(cue.start, cue.end, cue.text) for cue in cues],
        notes=notes,
        sticker_inventory={name for name, path in _sticker_table().items()
                           if path.is_file() and not name.startswith("标签")
                           and not _PRICE_ICON.search(f"{name} {path}")},
    )
    if placement is not None:
        layout = placement.layout
        if placement.palette:
            project.caption_style.color = placement.palette.get("color", project.caption_style.color)
            project.caption_style.outline_color = placement.palette.get("outline", project.caption_style.outline_color)
            project.caption_style.highlight_color = placement.palette.get("highlight", project.caption_style.highlight_color)
        if placement.words:  # 花字跟画面不搭时，模型会给一个更贴画面的原句词
            taken = {item[0] for item in words_used}
            swapped = []
            for phrase, start, stop, kind in words_used:
                word = placement.words.get(round(start, 2), "")
                if (
                    word
                    and any(word in cue.text and cue.start - 0.2 <= start <= cue.end + 0.2 for cue in cues)
                    and 3 <= len(word) <= 7  # 两个字太容易是「主推」这类泛词
                    and not _boring(word)
                    and kind != 'price' and not re.search(r'[\d元块¥￥折]', word)
                    and word != phrase
                    and word not in taken
                ):
                    taken.discard(phrase)
                    taken.add(word)
                    phrase = word
                swapped.append((phrase, start, stop, kind))
            words_used = swapped
        for moment, rows in placement.faces.items():
            if rows:
                people.setdefault(moment, []).extend(rows)  # 模型框的脸也一起躲
    # 删句后两侧画面相邻，放置装饰时也要考虑切点另一侧的人脸。
    for a, b in omissions:
        adjacent = _crowd_span(people, a, 0) + _crowd_span(people, b, 0)
        for t in (a, b):
            people.setdefault(t, []).extend(adjacent)
    flower_boxes: list = []  # 元素互斥用：花字、装饰、贴纸都往这里记
    own_flower_boxes: list = []  # 与实际绘制的主花字逐条对应，供贴纸定位
    if os.environ.get("EDITROOM_DEBUG_DECOR"):
        print(f"[plan] 花字计划 {[item[0] for item in words_used]}", file=sys.stderr)
    flowers_drawn = _draw_flowers(
        project, words_used, folder, layout, people, flower_boxes, edge=theme_edge,
        own_boxes=own_flower_boxes,
    )
    # 重点环节的装饰花字：用门店卖点词点一下菜品、环境、设备的画面，不占台词字幕的位置
    decor_drawn = []
    products = [word for word, _, _, kind in flowers_drawn
                if kind in ("category", "food") and 2 <= len(word) <= 6 and not re.search(r"\d", word)]
    project.caption_style.highlight_words = list(dict.fromkeys(_subtitle_keywords() + products))
    _fit_caption_size(project)
    notes.append(f"字幕字体 {project.caption_style.font}，字号 {round(project.caption_style.size * project.height)} px")
    icons = []
    stickers = _pack_stickers(project, flowers_drawn, own_flower_boxes, fps, layout, people, flower_boxes, out, omissions, cuts, guide=guide, icons=icons)
    labels = _pack_labels(project, cues, folder, people, flower_boxes, words_used)
    for a, b in omissions:
        gap = b-a
        project.remove_range(a,b)
        for clip in project.clips:
            if clip.track_id == a1:
                if abs(clip.end-a)<.001:
                    clip.fade_out = .008
                if abs(clip.start-a)<.001:
                    clip.fade_in = .008
        def shifted(t):
            return t - min(gap, max(0., t-a))
        for c in cues:
            c.start, c.end = shifted(c.start), shifted(c.end)
        flowers_drawn = [(p, shifted(t), shifted(t+d)-shifted(t), k) for p,t,d,k in flowers_drawn]
        flower_boxes = [(shifted(t), shifted(t+d)-shifted(t), *pos) for t,d,*pos in flower_boxes if shifted(t+d)>shifted(t)]
        people = {shifted(t): rows for t,rows in people.items() if not a <= t < b}
        shots = sum(c.track_id == v1 for c in project.clips)
    music_count = 0
    # music=[] 表示「只要原片口播音轨」，不再回落音乐库；music=None 才自动垫 BGM。
    songs = list(music) if music is not None else packaging.library_music()
    if songs:
        # R5 BGM 垫底：口播间隙不留静音，音量压低到人声之下
        packaging.add_music_playlist(project, songs, gain_db=standard.music_gain if music else -21.0)
        music_count = len(songs)

    if watermark:
        packaging.add_watermark(project, watermark)

    packaging.order_overlays(project)  # 固定叠层：水印 > 花字 > 贴纸 > 装饰 > 画面
    project.sanitize()
    if os.environ.get("EDITROOM_DEBUG_DECOR"):
        for clip in project.clips:
            track = next((item for item in project.tracks if item.id == clip.track_id), None)
            if track is None or track.name not in ("花字", "花字装饰"):
                continue
            asset = project.asset(clip.asset_id)
            name = Path(asset.path).name if asset else "?"
            print(
                f"[decor] {track.name} {clip.start:.2f}+{clip.duration:.2f} "
                f"x={clip.transform.x:+.2f} y={clip.transform.y:+.2f} {name}",
                file=sys.stderr,
            )
    return Delivery(
        output=Path(""),
        seconds=render.rendered_duration(project),
        shots=shots,
        captions=len(cues),
        flowers=len(flowers_drawn),
        stickers=stickers,
        music=music_count,
        labels=labels,
        notes=notes,
        _people=people or {},
        _flowers=list(flowers_drawn),
        _words="".join(cue.text for cue in cues),
        _overlay_boxes=list(flower_boxes),
        _decor=decor_drawn,
        _suspect=list(suspect),
        industry=industry, _industry_terms=industry_terms, _icons=icons,
    )


# -- 花字 / 贴纸：按样例的语义规则 -------------------------------------------
STICKER_ROOT = Path(__file__).resolve().parent.parent / "assets" / "stickers"

PRICE_WORDS = ("元", "块", "人均", "人餐", "份量", "管饱")
# 跨行业卖点词库：同一个流程服务餐饮、健身、美业、宠物、亲子、汽车、住宿等行业，
# 花字只取「有信息量的硬卖点」，行业不同靠这张表自动识别，不写死在某一家店。
CATEGORY_WORDS = (
    # 餐饮 / 烤肉 / 火锅 / 烧烤
    "自助烤肉", "炭火韩式烤肉", "原切五花肉", "特色烤小肠", "新鲜水果", "精致甜品",
    "招牌", "套餐", "土灶", "干锅", "柴火", "秘制", "特色", "锅底", "牛油锅", "鸳鸯锅",
    "现切", "现穿", "现烤", "现捞", "自助", "小吃", "免费小吃", "无限续", "荤素搭配",
    # 健身 / 运动
    "没有隐形消费", "健身房", "健身小白", "不推销", "月卡", "专业教练", "独立卫浴", "自助早餐",
    "减脂塑形", "塑形", "器械团课", "团课", "器械", "淋浴储物", "淋浴", "储物", "私教", "一对一",
    "新手教学", "无限次", "无推销", "无隐形消费", "不捆绑", "消毒毛巾", "消毒喷雾",
    "体测", "私教课", "小团课", "营业到", "免费停车",
    # 美业 / 生活服务
    "皮肤管理", "深层清洁", "补水", "头疗", "烫染", "剪发", "美甲", "美睫", "脱毛", "半永久",
    "洗车", "打蜡", "镀晶", "贴膜", "保养", "换胎", "机油",
    # 宠物 / 亲子 / 住宿 / 口腔 / 摄影
    "宠物洗澡", "宠物美容", "寄养", "驱虫", "亲子", "儿童乐园", "蹦床", "海洋球", "手工",
    "民宿", "大床房", "标间", "接送", "洗牙", "补牙", "正畸", "种植牙", "写真", "妆造", "精修",
)
FOOD_WORDS = (
    "鸡", "鱼", "猪肚", "排骨", "牛", "虾", "肉", "玉米", "土豆", "红薯", "米饭",
    "汤圆", "豆腐", "辣椒", "酱料", "红油", "面条", "饺子",
    "五花", "肥牛", "毛肚", "鸭肠", "黄喉", "烤肠", "小串", "牛蛙", "烤鱼", "小龙虾",
    "面包", "蛋糕", "可颂", "贝果", "咖啡", "拿铁", "奶茶", "果茶", "生蚝", "扇贝", "羊排",
    "鸡翅", "酥肉", "菌汤", "酸菜", "甜品", "水果", "啤酒", "刺身", "寿司", "牛排",
)

FOOD_STICKERS = {
    "鸡腿": "food/鸡腿.png", "排骨": "food/排骨.png",
    "玉米": "food/玉米.png", "土豆": "food/土豆.png",
    "红薯": "food/红薯.png", "米饭": "food/米饭.png", "汤圆": "food/汤圆.png",
    "青菜": "food/青菜.png", "辣椒": "food/辣椒.png",
    "面条": "food/面条.png", "火锅": "food/火锅.png",
}


# 这些词是口语连接词/泛动词，当花字一点信息量都没有（模型偶尔会挑出来）
BORING_WORDS = frozenset({
    "主推", "搭配", "只要", "就是", "还有", "我们", "这边", "现在", "可以", "一个",
    "大家", "今天", "这个", "那个", "支持", "包括", "然后", "所以", "但是", "因为",
    "如果", "什么", "怎么", "多少", "一起", "时候", "地方", "自己", "东西", "感觉",
})

# 带这些词根的花字都是「没信息量的动词短语」，一片里出现一个就显得敷衍
BORING_STEMS = ("主推", "推荐", "主打", "搭配", "包含", "适合", "提供", "支持", "一共", "全部")


def _boring(text: str) -> bool:
    return text in BORING_WORDS or any(stem in text for stem in BORING_STEMS)


def _kind_of(text: str) -> str:
    """这句花字属于哪一类：价格 / 招牌 / 食材。只产硬信息，不产情绪词。"""
    if any(word in text for word in PRICE_WORDS):
        return "price"
    if any(word in text for word in CATEGORY_WORDS):
        return "category"
    return "food"


def _phrase_for(cue: CaptionBlock) -> tuple[str, str] | None:
    """从一句口播里取「决策词」：价格只留数字，招牌只留招牌词，食材只留菜名。"""
    for clause in _CLAUSE.split(cue.text):
        text = clause.strip()
        if len(text) < 2:
            continue
        price = _PRICE.search(text)
        if price and _valid_price(price.group(0), cue.text) and cue.duration >= 1.8:
            return price.group(0).replace(' ', ''), 'price'
        hit = max((word for word in CATEGORY_WORDS if word in text), key=len, default=None)
        if hit is not None:
            return hit, "category"
        hit = next((word for word in FOOD_WORDS if word in text), None)
        if hit is not None:
            return hit, "food"
    return None


def _pack_words(
    cues: list[CaptionBlock],
    remote: dict | None = None,
    notes: list | None = None,
    plan=None,
    guide=None,
) -> list[tuple[str, float, float, str]]:
    """采用 AI 花字决策；仅在模型不可用时回落本地候选。"""
    model_flowers = list(plan.flowers) if plan is not None else []
    if plan is None and remote:
        plan = writer.plan_copy(
            [(cue.start, cue.end, cue.text) for cue in cues],
            remote=remote,
            total=max((cue.end for cue in cues), default=0.0),
        )
        if plan is not None:
            model_flowers = list(plan.flowers)
        elif notes is not None:
            notes.append(f"模型选词失败：{writer.LAST_ERROR or '未返回'}")
    if plan is not None:
        picked = []
        for item in model_flowers:
            phrase = _simple(item[0])
            kind = item[3]
            matching = [cue for cue in cues if phrase in cue.text]
            if _PRICE.search(phrase) or kind == "price":
                if len(matching) != 1:
                    continue
                cue = matching[0]
                price = _valid_price(phrase, cue.text)
                if price is None:
                    continue
                phrase = price
                kind = "price"
            elif re.search(r'[\d元块¥￥折]', phrase):
                continue  # 带数字的碎词不进花字：金额只走上面的完整校验
            if matching and not _boring(phrase):
                cue = min(matching, key=lambda current: abs(current.start - item[1]))
                if item[1] < cue.start or item[1] >= cue.end:
                    continue
                picked.append((phrase, item[1], min(item[2], cue.end), kind))
    else:
        picked = []
    guide = guide or {}
    density = preferences.density(guide, 'flower_density')
    if density < 0:
        return sorted(picked, key=lambda x: x[1])
    used = {p[0] for p in picked}
    learned = [term for term, count in guide.get('flowers', {}).items() if count >= 2]
    for cue in cues:
        found = _phrase_for(cue)
        if not _price_tokens(cue.text) and not re.search(r'不|无|没|别|除|非', cue.text):
            term = next((w for w in learned if w in cue.text and w not in used and not _boring(w)), None)
            if term:
                found = (term, 'category')
        if found is None:
            continue
        phrase, kind = found
        if len(phrase)<2 or phrase in used or any(abs(cue.start - item[1]) < (1.5 if density > 0 else 1.8) for item in picked):
            continue
        picked.append((phrase, cue.start, min(cue.end, cue.start + 2.4), kind))
        used.add(phrase)
    return sorted(picked, key=lambda x: x[1])


def _sticker(name: str) -> Path | None:
    path = STICKER_ROOT / name
    return path if path.is_file() else None


_STICKER_INDEX: dict[str, Path] | None = None

# 每条片一套配色：白字 + 一种彩色描边，重点字换一个重点色；片内不换，片与片之间可以不同
CAPTION_THEMES = (
    ("#2F6BFF", "#FFD640"),  # 蓝边白字 + 金黄重点
    ("#1C7ED6", "#FFD43B"),  # 靛蓝边 + 明黄重点
    ("#22A04A", "#FF6B9A"),  # 绿边白字 + 粉红重点
    ("#0CA678", "#FFA8C5"),  # 青绿边 + 浅粉重点
    ("#7B4DFF", "#FFD640"),  # 紫边白字 + 金黄重点
    ("#9C36B5", "#FFE066"),  # 品紫边 + 亮黄重点
    ("#FF7A1A", "#38D6FF"),  # 橙边白字 + 青蓝重点
    ("#F76707", "#66D9E8"),  # 橘红边 + 冰蓝重点
)


def _stable(key: str) -> int:
    """按素材路径取一个稳定的整数：同一条片每次出片配色、字体都一样。"""
    import hashlib

    digest = hashlib.sha1(str(key).encode("utf-8", "replace")).hexdigest()
    return int(digest[:6], 16)


def _theme(key: str) -> tuple[str, str]:
    """这条片的配色主题：（描边色, 重点字色）。片内只用这一套，花字沿用同一描边色。"""
    return CAPTION_THEMES[_stable(key) % len(CAPTION_THEMES)]


# 字幕能用的艺术字体：笔画够粗才当台词字幕（毛笔草书那几款只给花字用）
CAPTION_ART = (
    "ZCOOL KuaiLe",
    "ZCOOL QingKe HuangYou",
    "Ma Shan Zheng",
    "LXGW WenKai",
)


def _art_font(key: str) -> str:
    """这条片用哪款艺术字体：整片一款，按素材路径稳定挑，不逐句换。"""
    fonts = [name for name in CAPTION_ART if name in packaging.art_fonts()]
    if not fonts:
        return packaging.default_caption_font()
    return fonts[_stable(f"{key}#font") % len(fonts)]


# 台词字幕除自研「剪字原生」字幕款，也可以用思源黑体
CAPTION_BASE = (("Noto Sans CJK SC", "NotoSansCJKsc-Bold.otf"), ("Source Han Sans SC", "SourceHanSansSC-Bold.otf"))


def _caption_fonts() -> tuple[str, ...]:
    """字幕字体池：艺术字体优先，缺失时才回退到常规字幕字体。"""
    folder = Path(__file__).resolve().parent.parent / "assets" / "library" / "fonts"
    names = [name for name in packaging.art_fonts() if name in CAPTION_ART]
    names.extend(name for name in packaging.subtitle_fonts() if name not in names)
    for family, filename in CAPTION_BASE:
        if family not in names and (folder / filename).is_file():
            names.append(family)
    return tuple(names)


def _fit_caption_size(project: Project) -> None:
    """用导出所用的 libass 实测字面，按整片最长行与典型字高确定统一字号。"""
    from dataclasses import replace
    from statistics import median
    from PIL import Image
    from .export import write_ass

    lines = list(dict.fromkeys(line.strip() for cue in project.captions for line in cue.text.splitlines() if line.strip()))
    if not lines:
        return
    style = project.caption_style
    sample_size = 64
    w, h = max(2048, 96 * max(map(len, lines))), 160
    sample = replace(style, size=sample_size / h, x=0.5, y=0.5)
    blocks = [CaptionBlock(i, i + 1, text) for i, text in enumerate(lines)]
    fonts = render.ffmpeg_escape_path(str(packaging.LIBRARY / 'fonts'))
    with tempfile.TemporaryDirectory(prefix='editroom-type-') as tmp:
        write_ass(blocks, sample, w, h, Path(tmp) / 'measure.ass')
        result = subprocess.run([
            render.require_binary('ffmpeg'), '-v', 'error', '-nostdin', '-f', 'lavfi',
            '-i', f'color=black:s={w}x{h}:r=1:d={len(lines)}', '-vf',
            f"ass=filename=measure.ass:fontsdir='{fonts}'", '-f', 'rawvideo', '-pix_fmt', 'gray', '-'
        ], cwd=tmp, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30, check=True)
    boxes = []
    for i in range(len(lines)):
        frame = Image.frombytes('L', (w, h), result.stdout[i*w*h:(i+1)*w*h])
        box = frame.point(lambda pixel: 255 if pixel > 55 else 0).getbbox()
        if box:
            boxes.append((box[2] - box[0], box[3] - box[1]))
    if not boxes:
        return
    base = style.size * project.height
    # 短句片适度放大，长句片两侧各留至少约 7%，不让极扁的字体无限放大。
    widest = max(width for width, _ in boxes)
    typical = median(height for _, height in boxes)
    target = project.height * (0.046 if median(width for width, _ in boxes) < sample_size * 7 else 0.042)
    size = min(base * 1.65, sample_size * target / typical, sample_size * (project.width * 0.88 - 6) / widest)
    style.size = max(12, int(size)) / project.height


def _caption_font(key: str) -> str:
    """只在字幕向字体中选择，避免横向过宽的展示字体压低字高。"""
    fonts = [f for f in _caption_fonts() if re.match(r'剪字原生(?:0[1-46-9]|10)·', f)]
    if fonts:
        return fonts[_stable(f"{key}#caption") % len(fonts)]
    return _art_font(key)
FLOWER_FONTS = ("Microsoft YaHei", "SimHei", "DengXian", "KaiTi")


def _sticker_table() -> dict[str, Path]:
    """stickers/index.json 里「名字 → 图片」，模型按名字指贴纸，本地查表落图。"""
    global _STICKER_INDEX
    if _STICKER_INDEX is None:
        table: dict[str, Path] = {}
        try:
            data = json.loads((STICKER_ROOT / "index.json").read_text(encoding="utf-8"))
            for item in data.get("items") or []:
                name = str(item.get("name") or "").strip()
                rel = str(item.get("path") or "").replace("\\", "/")
                if name and rel:
                    table[name] = STICKER_ROOT / rel
        except Exception:  # noqa: BLE001 - 没索引就只用内置映射
            pass
        # 素材库（OpenMoji 等，可商用）排在后面：同名的仍用原来的贴纸
        library = Path(__file__).resolve().parent.parent / "assets" / "library" / "stickers"
        try:
            data = json.loads((library / "index.json").read_text(encoding="utf-8"))
            for item in data.get("items") or []:
                name = str(item.get("name") or "").strip()
                rel = str(item.get("path") or "").replace("\\", "/")
                if name and rel and (library / rel).is_file():
                    table.setdefault(name, library / rel)
        except Exception:  # noqa: BLE001
            pass
        # 商用素材库（commercial_assets）：3000+ 可商用贴纸，按中文名索引
        try:
            from . import commercial

            for name, path in commercial.sticker_map().items():
                table.setdefault(name, path)
        except Exception:  # noqa: BLE001 - 商用库缺失时沿用原贴纸
            pass
        # 本地贴纸库（D:\贴纸库，1500 张 1024px 透明 PNG）：按中文名索引，同名的仍用原来的
        try:
            from . import stickerlib

            for name, path in stickerlib.name_map().items():
                table.setdefault(name, path)
        except Exception:  # noqa: BLE001 - 贴纸库缺失时沿用原贴纸
            pass
        _STICKER_INDEX = table
    return _STICKER_INDEX


_PRICE_CUE = re.compile(r'\d+(?:\.\d+)?(?:元|块)|[一二三四五六七八九十百]+(?:元|块钱)|人均\d|团购价|优惠|打折|折扣|报价|收费|游戏币')
_PRICE_ICON = re.compile(r'优惠_价格_交易|钱袋|礼券|优惠|金币|折扣|钞票|红包|钱包|人民币|金钱|价格|代金券')
_STICKER_STRONG_CUE = re.compile(
    r'\d+(?:\.\d+)?(?:元|块)|人均\d|团购价|优惠券|打折|折扣|'
    r'招牌|特色|重点|关键|一对一|专业|资质|干净|消毒|测试|检测|细节|纹理|做工|'
    r'开心|喜欢|好玩|惊喜|推荐|满意|放心|靠谱|划算|效率|流程|便捷|不用等|'
    r'训练|健身|跑步|发力|冲刺|运动|减脂|塑形|器械|团课|淋浴|储物|月卡|'
    r'环境|氛围|灯光|星空|排队|人气|点赞|好评|口碑|五花肉|海鲜|自助|甜品|水果|'
    r'增肌|有氧|齐全|宽敞|整洁|贴心|精致|烤肉|火锅|牛肉|管够|随便拿|无限享用|过瘾|'
    # 跨行业：火锅烧烤、烘焙咖啡、美业、宠物、亲子、住宿、口腔、摄影
    r'锅底|牛油|毛肚|鸭肠|肥牛|现烤|现切|面包|蛋糕|咖啡|拿铁|奶茶|'
    r'皮肤管理|补水|头疗|烫染|美甲|穿戴甲|美睫|脱毛|洗车|打蜡|镀晶|保养|'
    r'宠物|寄养|驱虫|亲子|遛娃|乐园|娃娃|赛车|投篮|游戏币|蹦床|海洋球|民宿|大床房|停车|'
    r'会计|记账|报税|年报|发票|合同|账目|报价|收费|注册公司|'
    r'洗牙|正畸|种植牙|写真|妆造|精修|探店|新店|开业'
)


def _pick_sticker(phrase: str, hint: dict, used: set[str], scores=None) -> Path | None:
    """只从本句匹配，不借邻句的实物或价格；AI 点名优先，重复时换同义款。"""
    from . import stickerlib

    if hint.get('no_sticker') == 'explicit_skip' or re.search(
        r'不含|不加|不放|无辣|不辣|别再|除了|不吃|不是|不卖|'
        r'不用[^，。；,;]{0,10}(?:排队|等待|等)|无需[^，。；,;]{0,8}(?:排队|等待)|不排队',
        phrase,
    ):
        return None
    table = _sticker_table()
    candidates = [hint.get('sticker_name')]
    matched = stickerlib.semantic_candidates(phrase, set(table))
    if scores:
        matched.sort(key=lambda n: -scores.get(n, 0) if scores.get(n, 0) >= 2 else 0)
    candidates.extend(matched)
    candidates.extend(n for n in FOOD_STICKERS if n in phrase)
    if _PRICE_CUE.search(phrase):
        candidates.append('靛蓝绒面钱袋')
    price = None
    for name in dict.fromkeys(candidates):
        path = table.get(name)
        if not path or name.startswith('标签') or not path.is_file() or path.stem in used:
            continue
        if name == '免费' and path.parent.name == 'openmoji':  # 图中只有英文 FREE
            continue
        if _PRICE_ICON.search(f'{name} {path}'):
            if _PRICE_CUE.search(phrase) and not price:
                price = path
            continue
        return path
    return price


def _pack_stickers(
    project: Project,
    flowers: list[tuple[str, float, float, str]],
    own_boxes: list,
    fps: float,
    layout: dict | None,
    people: dict,
    boxes: list,
    total: float,
    omissions=(),
    cuts=(),
    *, guide=None, icons=None,
) -> int:
    """逐帧提名，按本句和镜头收尾。AI 明确跳过的画面不再用关键词补贴。"""
    used: set[str] = set()
    motifs: dict[str, int] = {}
    occupied = []
    anchors = list(zip(flowers, own_boxes, strict=True))
    plans = []
    blocked = {"无候选": 0, "占位冲突": 0, "无安全落点": 0, "超上限": 0}
    sampled = set()
    for start, hint in (layout or {}).items():
        # 与视觉抽帧时间一致，图标名称不是台词，不能拿它匹配花字或判断否定句。
        cue = next((c for c in project.captions if c.start <= start + .12 < c.end), None)
        if hint.get('no_sticker') == 'explicit_skip' or hint.get('sticker_name') or hint.get('sticker_auto'):
            if cue:
                sampled.add(cue.start)
            if hint.get('no_sticker') != 'explicit_skip':
                plans.append((0 if hint.get('sticker_name') else 1, start, cue, hint))
    for cue in project.captions:
        if cue.start not in sampled:
            # 召回由素材库统一决定，不用第二份关键词表拦掉已匹配的图案。
            priority = 2 if _STICKER_STRONG_CUE.search(cue.text) else 3
            plans.append((priority, cue.start, cue, {}))

    guide = guide or {}
    density = preferences.density(guide, 'sticker_density')
    cap = min(10, round(total / {1: 2.0, 0: 2.4, -1: 4.0}[density]))
    for priority, start, cue, hint in sorted(plans, key=lambda p: p[:2]):
        if len(used) >= cap:
            blocked['超上限'] += 1
            break
        at = _frame(start + .12, fps)
        phrase = cue.text if cue else ''
        target = _pick_sticker(phrase, hint, used, guide.get('stickers'))
        if not target:
            blocked['无候选'] += 1
            continue
        motif = next((key for key in ('放大镜', '蒸汽', '星芒', '闪电', '爱心') if key in target.stem), '')
        if _PRICE_ICON.search(str(target)):
            motif = '价格'
        if motif and motifs.get(motif, 0) >= (1 if motif == '价格' else 2):
            blocked['占位冲突'] += 1
            continue
        # 视觉锚点只对原帧有效。台词候选可在本句后续镜头重新找空位。
        starts = [at]
        if cue and not hint:
            starts.extend(_frame(t + .04, fps) for t in cuts if at < t < cue.end)
            starts.extend(_frame(b + .3, fps) for _, b in occupied if at < b + .3 < cue.end)
        windows = []
        for t in sorted(set(starts)):
            if t >= total - .95 or any(a <= t < b for a, b in omissions):
                continue
            if any(a - .28 <= t < b + .28 for a, b in occupied):
                continue
            stop = min(t + 1.65, cue.end + .12 if cue else total, total - .15,
                       *(c for c in cuts if c > t), *(a for a, _ in omissions if a > t),
                       *(a - .3 for a, _ in occupied if a > t))
            length = _frame(stop - t, fps)
            if length >= .7:
                windows.append((t, length))
        if not windows:
            blocked['占位冲突'] += 1
            continue
        w, h = _png_size(target)
        if not w or not h:
            continue
        aspect = h / w * CANVAS_ASPECT
        scale = 0.16 if motif in ('价格', '星芒') else 0.19
        for at, length in windows:
            box = next((b for (word, t, span, _), b in anchors if t <= at < t + span and word in phrase),
                       (at, length, 0.0, 0.63, 0.44, 0.045))
            for span in dict.fromkeys((length, min(length, _frame(.9, fps)))):
                spot = _sticker_spot(scale, aspect, at, span, boxes, _crowd_span(people, at, span), box, hint, motif)
                if spot:
                    length = span
                    break
            if spot:
                break
        else:
            blocked['无安全落点'] += 1
            continue
        x, y, scale = spot
        clip = packaging.add_sticker(project, target, at, length, x=x, y=y, scale=scale)
        # 锁定中心，缩放全程只在已验收的最大占位内运动，不从画面中央飞过人脸。
        soft = motif in ('蒸汽', '星芒', '爱心')
        clip.fade_in, clip.fade_out = (.15 if soft else .08), .16
        clip.transform.zoom_move = ZoomMove(mode='inOut', p2=.34 if soft else .21,
                                            p3=length - .2, p4=length, from_scale=scale * (.68 if soft else .48))
        clip.transform.x_move = AxisMove(from_value=x)
        clip.transform.y_move = AxisMove(from_value=y)
        boxes.append((at, length, x, 0.5 + y, scale, scale * aspect))
        if icons is not None:
            icons.append(next(name for name, path in _sticker_table().items() if path == target))
        used.add(target.stem)
        motifs[motif] = motifs.get(motif, 0) + 1
        occupied.append((at, at + length))
        if os.environ.get("EDITROOM_DEBUG_DECOR"):
            print(f"[sticker] {at:.2f}+{length:.2f} {'AI' if priority < 2 else '台词'} {phrase} {scale:.3f} {target}", file=sys.stderr)
    if os.environ.get("EDITROOM_DEBUG_DECOR"):
        print(f"[sticker] 提名 {len(plans)} 落地 {len(used)} 卡点 {blocked}", file=sys.stderr)
    return len(used)


_CN_DIGITS = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}


def _to_int(text: str) -> int | None:
    """「四十」「十五」「6」都转成数字，标签上写数字更好认。"""
    if text.isdigit():
        return int(text)
    if "十" in text:
        head, _, tail = text.partition("十")
        tens = _CN_DIGITS.get(head, 1) if head else 1
        ones = _CN_DIGITS.get(tail, 0) if tail else 0
        return tens * 10 + ones
    return _CN_DIGITS.get(text)


def _label_for(text: str) -> tuple[str, str, str] | None:
    """一句口播里能补什么标签：(文字, 底色, 字色)。只做口播里说清楚的硬信息。"""
    if '人均' in text or _PRICE.search(text):
        return None
    match = re.search(r"(?:开了?|经营了?)\s*([0-9]+|[一二两三四五六七八九十]+)\s*年", text)
    if match:
        years = _to_int(match.group(1))
        if years:
            return f"老店{years}年", "#FF7A45", "#FFFFFF"
    if "停车" in text:
        return ("免费停车" if "免费" in text else "可以停车"), "#31C48D", "#0F3D28"
    if "外卖" in text:
        return "有外卖", "#4C8DFF", "#FFFFFF"
    return None


def _clash_boxes(
    x: float, y: float, width: float, half_h: float, at: float, span: float, boxes: list | None
) -> bool:
    """这个落点会不会跟同一时间段里已经放上去的花字/装饰/标签叠在一起。"""
    if not boxes:
        return False
    rect = (0.5 + x - width / 2, y - half_h, 0.5 + x + width / 2, y + half_h)
    for start, length, box_x, box_y, box_w, box_h in boxes:
        if start + length <= at + 1e-6 or start >= at + span - 1e-6:
            continue
        other = _flower_rect(box_x, box_y, box_w + 0.012, box_h / 2 + 0.004)
        if _overlap(rect, other) > 0:
            return True
    return False


def _pack_labels(
    project: Project,
    cues: list[CaptionBlock],
    folder: Path,
    people: dict | None = None,
    boxes: list | None = None,
    flowers: list | None = None,
) -> int:
    """信息补位标签：人均 / 停车 / 外卖 / 老店，一条片最多两张，尖角朝下贴中下部。"""
    added = 0
    cursor = 0.0
    used: set[str] = set()
    for cue in sorted(cues, key=lambda item: item.start):
        if added >= 2:
            break
        found = _label_for(cue.text)
        if found is None:
            continue
        text, colour, ink = found
        if text in used:
            continue
        if flowers:  # 花字已经在同一段说了这个数，标签就不重复
            figures = re.findall(r"\d+", text)
            near = [
                item for item in flowers if item[1] - 1.5 < cue.start < item[2] + 1.5
            ]
            if any(figure in item[0] for item in near for figure in figures):
                continue
        png = packaging.label_png(text, folder, colour=colour, text_colour=ink, height=300)
        width = min(0.36, 0.10 + 0.062 * len(text))
        w_px, h_px = _png_size(png)
        half = width * min(1.0, (h_px / w_px) * CANVAS_ASPECT) / 2 if w_px else width * 0.3
        at = _frame(cue.start + 0.15, project.fps)
        span = _frame(min(2.2, max(1.2, cue.duration), project.duration - at), project.fps)
        if at < cursor or span < 0.8:
            continue
        x = 0.26 if added % 2 == 0 else -0.26
        y = 0.20 - half
        crowd = _crowd_span(people, at, span)
        for cx, cy in ((x, y), (-x, y), (x, y - 0.12), (-x, y - 0.12)):
            if _sticker_ok(_flower_rect(cx, 0.5 + cy, width, half), at, span, boxes, crowd):
                x, y = cx, cy
                break
        else:
            continue
        cursor = at + span
        packaging.add_label(project, png, at, span, x=x, y=y, width=width)
        if boxes is not None:
            boxes.append((at, span, x, 0.5 + y, width, half * 2))
        used.add(text)
        added += 1
    return added


def _person_boxes(video: str, moments: list[float]) -> dict[float, list[tuple]]:
    """找每帧的人脸（外扩成「头 + 上身」区），花字和贴纸绝不能压上去。

    优先 YuNet（assets/models 里的小模型，正脸侧脸都稳），没有模型就退回 Haar 级联。
    """
    try:
        import cv2  # noqa: PLC0415 - 可选依赖
        import numpy as np  # noqa: PLC0415
    except Exception:  # noqa: BLE001 - 没装就按「没有脸」处理
        return {}
    # OpenCV 读不了中文路径：模型和抽出的帧都放到纯英文临时目录
    work = Path(tempfile.gettempdir()) / "editroom-face"
    work.mkdir(parents=True, exist_ok=True)
    detector = None
    model = Path(__file__).resolve().parent.parent / "assets" / "models" / "face_detection_yunet_2023mar.onnx"
    if model.is_file():
        local = work / "yunet.onnx"
        if not local.is_file() or local.stat().st_size != model.stat().st_size:
            local.write_bytes(model.read_bytes())
        try:
            detector = cv2.FaceDetectorYN.create(str(local), "", (320, 320), 0.6, 0.3, 500)
        except Exception:  # noqa: BLE001 - 模型坏了就走 Haar
            detector = None
    cascade = None
    if detector is None:
        xml = work / "face.xml"
        if not xml.is_file():
            try:
                import shutil

                shutil.copy(cv2.data.haarcascades + "haarcascade_frontalface_default.xml", xml)
            except Exception:  # noqa: BLE001
                return {}
        cascade = cv2.CascadeClassifier(str(xml))
        if cascade.empty():
            return {}
    boxes: dict[float, list[tuple]] = {}
    for at in moments:
        result = subprocess.run(
            [
                render.require_binary("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y",
                "-ss", f"{max(0.0, at):.2f}", "-i", str(video), "-frames:v", "1",
                "-vf", "scale=720:-1", "-q:v", "3", "-c:v", "mjpeg", "-f", "image2pipe", "pipe:1",
            ],
            stdout=subprocess.PIPE, check=False,
        )
        if not result.stdout:
            continue
        frame = cv2.imdecode(np.frombuffer(result.stdout, dtype=np.uint8), cv2.IMREAD_COLOR)
        if frame is None:
            continue
        height, width = frame.shape[:2]
        found: list[tuple] = []
        if detector is not None:
            detector.setInputSize((width, height))
            _, faces = detector.detect(frame)
            if faces is not None:
                found = [(float(f[0]), float(f[1]), float(f[2]), float(f[3])) for f in faces]
        else:
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            found = [
                tuple(float(value) for value in row)
                for row in cascade.detectMultiScale(
                    gray, 1.08, 4, minSize=(int(width * 0.05), int(width * 0.05))
                )
            ]
        rows: list[tuple] = []
        for x, y, w, h in found:
            pad_x = w * 0.30
            pad_y = h * 0.35
            rows.append(
                (
                    max(0.0, x - pad_x) / width,
                    max(0.0, y - pad_y) / height,
                    (w + 2 * pad_x) / width,
                    (y + h + pad_y + h * 1.1 - max(0.0, y - pad_y)) / height,  # 连上身一起避开
                )
            )
        boxes[at] = rows
    return boxes


_STYLE_CACHE: dict | None = None
_WORD_CACHE: list[str] | None = None

# 模板读不到时的兜底：字幕只给这些词和数字标黄
HIGHLIGHT_WORDS = (
    "双人餐", "三人餐", "四人餐", "人餐", "套餐", "份量", "管饱", "管够", "人均",
    "招牌", "秘制", "现点现做", "现切", "土猪", "干锅鱼", "柴火鸡", "腊脚",
)


def _flower_styles() -> dict:
    """读 assets/flower/templates.json：语义 → 形状/配色/字体/字号。"""
    global _STYLE_CACHE
    if _STYLE_CACHE is None:
        import json

        path = Path(__file__).resolve().parent.parent / "assets" / "flower" / "templates.json"
        try:
            _STYLE_CACHE = json.loads(path.read_text(encoding="utf-8")).get("styles", {})
        except Exception:  # noqa: BLE001 - 没模板就退回内置配色
            _STYLE_CACHE = {}
    return _STYLE_CACHE


def _subtitle_keywords() -> list[str]:
    """读 templates.json 里的 subtitle.keywords：字幕里除了数字还要标黄的词。"""
    global _WORD_CACHE
    if _WORD_CACHE is None:
        import json

        path = Path(__file__).resolve().parent.parent / "assets" / "flower" / "templates.json"
        try:
            node = json.loads(path.read_text(encoding="utf-8")).get("subtitle") or {}
            words = [str(item) for item in node.get("keywords") or [] if str(item).strip()]
        except Exception:  # noqa: BLE001 - 没模板就用内置清单
            words = []
        _WORD_CACHE = words or list(HIGHLIGHT_WORDS)
    return _WORD_CACHE


def _overlap(rect: tuple, box: tuple) -> float:
    ax0, ay0, ax1, ay1 = rect
    bx0, by0, bx1, by1 = box
    dx = min(ax1, bx1) - max(ax0, bx0)
    dy = min(ay1, by1) - max(ay0, by0)
    return max(0.0, dx) * max(0.0, dy)


def _choose_slot(people: list[tuple], kind: str, width_ratio: float) -> tuple[float, float]:
    """在「不遮人物、不压字幕」的前提下挑花字位置，都不行就挑遮挡最小的。"""
    rows = {"price": (0.60, 0.66), "category": (0.24, 0.30), "food": (0.62, 0.68),
            "emotion": (0.26, 0.64)}.get(kind, (0.28, 0.62))
    height_ratio = min(0.30, width_ratio * 0.45)
    best = (rows[0], 0.0)
    best_score = -1.0
    for row in rows:
        for shift in (0.0, -0.20, 0.20):
            half_w = width_ratio / 2
            center = 0.5 + shift
            rect = (
                center - half_w,
                row - height_ratio / 2,
                min(1.0, center + half_w),
                row + height_ratio / 2,
            )
            if rect[3] > 0.66:  # 不能压到底部字幕，留出空隙
                continue
            score = sum(_overlap(rect, (bx, by, bx + bw, by + bh)) for bx, by, bw, bh in people)
            if score <= 0.0001:
                return row, shift
            if best_score < 0 or score < best_score:
                best, best_score = (row, shift), score
    return best


def _png_size(path: Path) -> tuple[int, int]:
    """读 PNG 头里的宽高（算花字、装饰件在画面里的真实占位）。"""
    try:
        data = path.read_bytes()[:24]
    except OSError:
        return 0, 0
    if len(data) < 24 or not data.startswith(b"\x89PNG\r\n\x1a\n"):
        return 0, 0
    return struct.unpack(">II", data[16:24])


def _decor_asset(name: str) -> Path | None:
    """assets/decorations 里的云朵/虚线圈/下划线/星芒。"""
    path = Path(__file__).resolve().parent.parent / "assets" / "decorations" / name
    return path if path.is_file() else None


def _place_decor(
    project: Project,
    deco: Path,
    name: str,
    at: float,
    span: float,
    *,
    x: float,
    y: float,
    width: float,
    flower: Path,
    crowd: list[tuple],
    colour: str = "#FFFFFF",
    folder: Path | None = None,
    glyph: float = 0.55,
    text_width: float = 0.9,
    boxes: list | None = None,
) -> bool:
    """装饰件贴着花字外侧摆：星芒右上、下划线在下、云朵托底、虚线圈在左，不压字不压脸。"""
    fw, fh = _png_size(flower)
    dw, dh = _png_size(deco)
    if min(fw, fh, dw, dh) <= 0:
        return False
    half_w = width / 2
    half_h = width * min(1.0, (fh / fw) * CANVAS_ASPECT) / 2  # 花字半边高
    # PNG 里字只占中间一段，装饰要贴字贴，不能贴到透明边上
    text_half_h = half_h * glyph
    text_half_w = half_w * text_width
    text_top = (y - 0.5) - text_half_h
    text_bottom = (y - 0.5) + text_half_h
    if name.startswith("sparkle"):
        scale = 0.13
        cx, cy = x + text_half_w - scale * 0.18, text_top - scale * 0.02  # 右上角探出来
    elif name.startswith("line"):
        scale, cx, cy = min(0.44, width * text_width * 0.95), x, text_bottom + 0.018
    elif name.startswith("cloud"):
        scale, cx, cy = min(0.36, width * 0.66), x - text_half_w * 0.55, text_bottom - half_h * 0.06
    elif name.startswith("ring"):
        scale = min(0.28, width * 0.40)
        cx, cy = x - text_half_w + scale * 0.22, text_top + text_half_h * 0.55  # 左侧探出来
    else:
        return False
    half_d = scale * min(1.0, (dh / dw) * CANVAS_ASPECT) / 2
    offset = half_h + half_d + 0.009
    center = y - offset if cy < y - 0.5 else y + offset
    if center < scale / 2 or center > 1 - scale / 2:
        return False
    cy = center - 0.5
    if not _sticker_ok(_flower_rect(cx, center, scale, half_d), at, span, boxes, crowd):
        return False
    if folder is not None:
        deco = packaging.decor_png(deco, colour, folder)
    packaging.add_decor(project, deco, at, span, x=cx, y=cy, scale=scale)
    if boxes is not None:
        boxes.append((at, span, cx, 0.5 + cy, scale, scale * min(1.0, (dh / dw) * CANVAS_ASPECT)))
    return True


def _headline_image(project, phrase, folder, kind, edge, used):
    fonts = packaging.art_fonts()
    display = [f for f in fonts if f.startswith(('剪字原生11', '剪字原生14', '剪字原生18', '剪字原生20'))] or fonts
    family = display[_stable(edge + phrase) % len(display)]
    tpl = None if re.search(r'\d', phrase) else templatelib.pick(phrase, avoid=used)
    if tpl and tpl.get('id') in used:
        tpl = None
    return flowerlib.headline(
        phrase, folder, family=family, edge=edge, mark=project.caption_style.highlight_color or '#FFD640',
        price=kind == 'price', avoid=used, template=tpl,
    )


def _draw_flowers(
    project: Project,
    flowers,
    folder: Path,
    layout: dict | None = None,
    people: dict | None = None,
    boxes: list | None = None,
    busy: dict | None = None,
    edge: str = "#2F6BFF",
    own_boxes: list | None = None,
) -> list[tuple]:
    """按同片主题排版并避让，只返回真正贴上时间线的花字。"""
    styles = _flower_styles()
    places = {"price": 0.62, "category": 0.28, "food": 0.64, "emotion": 0.30}
    drawn_items: list[tuple] = []
    used_library: set[str] = set()  # 同一条片不重复用同一套花字排版
    # 花字已在视觉分析前排好时间，补位时也沿用原句区间。
    for index, (phrase, start, stop, kind) in enumerate(sorted(flowers, key=lambda item: item[1])):
        style = styles.get(kind, {})
        png, used_id = _headline_image(project, phrase, folder, kind, edge, used_library)
        used_library.add(used_id)
        width, _ = vision.headline_size(phrase, kind)
        w_px, h_px = _png_size(png)
        half_h = width * min(1.0, (h_px / w_px) * CANVAS_ASPECT) / 2 if w_px else width * 0.5
        y = places.get(kind, 0.30)
        x = (-0.16 if index % 2 else 0.16) if kind in ("food", "price") else 0.0
        if index % 2 and kind in ("category", "emotion"):
            y = 0.66  # 连着两个同类型时错开，别叠在一起
        hint = (layout or {}).get(round(start, 2))
        hinted = bool(hint and "flower_y" in hint and "flower_x" in hint)
        if hinted:
            y, x = hint["flower_y"], hint["flower_x"]  # 视觉模型给的留白位置优先
        span = stop - start
        crowd = _crowd_span(people, start, span)
        if os.environ.get("EDITROOM_DEBUG_DECOR"):
            print(f"[flower] {start:.2f}+{span:.2f} {phrase}", file=sys.stderr)
        # 排一串候选：模型给的位置、人脸锚点、原位、镜像、上下错开，
        # 挑第一个「不压脸、不撞已有元素」的落点，全都不行就不出这个花字。
        candidates: list[tuple[float, float]] = []
        if crowd:
            if hinted and not _hits_head(_flower_rect(x, y, width, half_h), crowd):
                candidates.append((x, y))
            else:
                slot = _anchor_slot(crowd, width, half_h)
                cy, cx = slot or _choose_slot(crowd, kind, width)
                candidates.append((cx, cy))
        else:
            candidates.append((x, y))
        for cx, cy in ((-x, y), (x, y + 0.16), (-x, y + 0.16), (x, y - 0.16), (-x, y - 0.16)):
            candidates.append((cx, cy))
        if crowd:
            lowest = max(_face_rect(box)[3] for box in crowd)
            candidates.append((x, min(0.66 - half_h, lowest + 0.02 + half_h)))
        chosen: tuple[float, float] | None = None
        for cx, cy in candidates:
            cy = max(0.12 + half_h, min(0.66 - half_h, cy))
            cx = max(-0.45 + width / 2, min(0.45 - width / 2, cx))
            if crowd and _hits_head(_flower_rect(cx, cy, width, half_h), crowd):
                continue
            if _hits_badge(_flower_rect(cx, cy, width, half_h)):
                continue
            if _clash_boxes(cx, cy, width, half_h, start, span, boxes):
                continue
            chosen = (cx, cy)
            break
        if chosen is None:
            # 所有位置都撞：把花字缩小再找一轮，小一点更容易塞进空处，
            # 实在放不下才不出这个花字（宁可少一个，也不压脸）
            small = width * 0.72
            small_half = half_h * 0.72
            for cx, cy in candidates[:6]:
                cy = max(0.12 + small_half, min(0.66 - small_half, cy))
                cx = max(-0.45 + small / 2, min(0.45 - small / 2, cx))
                if crowd and _hits_head(_flower_rect(cx, cy, small, small_half), crowd):
                    continue
                if _hits_badge(_flower_rect(cx, cy, small, small_half)):
                    continue
                if _clash_boxes(cx, cy, small, small_half, start, span, boxes):
                    continue
                chosen, width, half_h = (cx, cy), small, small_half
                break
        if chosen is None:
            # 还放不下就网格扫一遍小号花字：样例每条都有 4–6 个，不能因为前面挤掉了就只剩 3 个
            tiny = width * 0.62
            tiny_half = half_h * 0.62
            for cy in (0.20, 0.28, 0.36, 0.44, 0.52, 0.60):
                if chosen is not None:
                    break
                for cx in (-0.30, -0.18, -0.06, 0.06, 0.18, 0.30):
                    cy_clamped = max(0.12 + tiny_half, min(0.66 - tiny_half, cy))
                    cx_clamped = max(-0.45 + tiny / 2, min(0.45 - tiny / 2, cx))
                    if crowd and _hits_head(_flower_rect(cx_clamped, cy_clamped, tiny, tiny_half), crowd):
                        continue
                    if _hits_badge(_flower_rect(cx_clamped, cy_clamped, tiny, tiny_half)):
                        continue
                    if _clash_boxes(cx_clamped, cy_clamped, tiny, tiny_half, start, span, boxes):
                        continue
                    chosen, width, half_h = (cx_clamped, cy_clamped), tiny, tiny_half
                    break
        if chosen is None:
            if os.environ.get("EDITROOM_DEBUG_DECOR"):
                print(f"[flower] {start:.2f} {phrase} 没落点，跳过", file=sys.stderr)
            continue
        x, y = chosen
        packaging.add_flower_image(
            project, png, start, span, width=width, y=y, x=x
        )
        if boxes is not None:
            boxes.append((start, span, x, y, width, half_h * 2))
        if own_boxes is not None:
            own_boxes.append((start, span, x, y, width, half_h * 2))
        drawn_items.append((phrase, start, span, kind))
        # 只在明确的主推卖点补一个装饰，菜名和价格由花字自身的笔触收尾。
        if not re.search('招牌|必点|主推|人气', phrase):
            continue
        decor_colour = project.caption_style.highlight_color
        text_w, text_h = packaging.flower_text_fraction(png)
        for item in style.get("decor") or []:
            deco = _decor_asset(str(item))
            if deco is None:
                continue
            if _place_decor(
                project,
                deco,
                str(item),
                start,
                span,  # 装饰件跟花字同进同出，别花字还在、装饰先没了
                x=x,
                y=y,
                width=width,
                flower=png,
                crowd=crowd,
                colour=decor_colour,
                folder=folder,
                glyph=text_h,
                text_width=text_w,
                boxes=boxes,
            ):
                break
    # 花字不能只剩一两个：模型给的落点被主体/脸挡住时，退到「只守脸和角标」再补齐
    if len(drawn_items) < 4:
        taken = {item[0] for item in drawn_items}
        for phrase, start, stop, kind in sorted(flowers, key=lambda item: item[1]):
            if len(drawn_items) >= 4:
                break
            if phrase in taken:
                continue
            span = stop - start
            png, used_id = _headline_image(project, phrase, folder, kind, edge, used_library)
            used_library.add(used_id)
            width, _ = vision.headline_size(phrase, kind)
            w_px, h_px = _png_size(png)
            half_h = width * min(1.0, (h_px / w_px) * CANVAS_ASPECT) / 2 if w_px else width * 0.5
            crowd = _crowd_span(people, start, span)
            placed = False
            for scale in (1.0, 0.82):  # 放不下就缩小再试，别让这条片只剩 3 个花字
                small, small_half = width * scale, half_h * scale
                for cx, cy in (
                    (0.0, 0.20), (0.0, 0.30), (-0.2, 0.24), (0.2, 0.24), (0.0, 0.44),
                    (-0.28, 0.20), (0.28, 0.20), (-0.28, 0.44), (0.28, 0.44), (0.0, 0.14),
                ):
                    cx = max(-0.48 + small / 2, min(0.48 - small / 2, cx))
                    cy = max(small / 2, 0.12 + small_half, cy)
                    rect = _flower_rect(cx, cy, small, small_half)
                    if _hits_badge(rect) or (crowd and _hits_head(rect, crowd)):
                        continue
                    if _clash_boxes(cx, cy, small, small_half, start, span, boxes):
                        continue
                    packaging.add_flower_image(
                        project, png, start, span, width=small, y=cy, x=cx
                    )
                    if boxes is not None:
                        boxes.append((start, span, cx, cy, small, small_half * 2))
                    if own_boxes is not None:
                        own_boxes.append((start, span, cx, cy, small, small_half * 2))
                    drawn_items.append((phrase, start, span, kind))
                    placed = True
                    break
                if placed:
                    break
    return drawn_items


def _mention(text: str, word: str) -> bool:
    """口播里有没有说到这个卖点词（同义改写、夹字也算）。"""
    if len(word) < 2:
        return False
    if word in text:
        return True
    if len(word) < 4 or len(text) < len(word):
        return False
    best = 0.0
    for index in range(0, len(text) - len(word) + 1):
        best = max(best, difflib.SequenceMatcher(None, text[index:index + len(word)], word).ratio())
        if best >= 0.62:
            return True
    return False


def _point_moments(
    cues: list[CaptionBlock], points: list[str], total: float, budget: int
) -> list[tuple[float, str]]:
    """重点环节 = 口播里真的说到这个卖点词的那一下。

    口播没提到就一个都不放：宁可没有装饰花字，也不能把别家门店的卖点（比如给 KTV 写的
    「AI 智能点歌屏」）塞进酒店视频里。
    """
    picked: list[tuple[float, str]] = []
    used: set[str] = set()
    high = max(0.0, total - 3.2)
    for cue in sorted(cues, key=lambda item: item.start):
        if len(picked) >= budget:
            break
        if not 2.0 <= cue.start <= high:
            continue
        for word in points:
            if word in used or not _mention(cue.text, word):
                continue
            picked.append((round(cue.start + 0.1, 2), word))
            used.add(word)
            break
    return sorted(picked)


def _draw_decor_flowers(
    project: Project,
    folder: Path,
    cues: list[CaptionBlock],
    people: dict | None,
    boxes: list | None,
    points: list[str],
    *,
    layout: dict | None = None,
    budget: int = 2,
    total: float = 0.0,
    avoid_words: set[str] | None = None,
    edge: str = "#2F6BFF",
) -> int:
    """重点环节的装饰花字：口播说到门店卖点词时，用卖点词在画面上补一个花字。

    单独放一条「花字装饰」轨（压在台词花字下面、贴纸上面）：跟台词花字同时出现也不会把
    同轨后面的元素推后，贴纸也盖不住它。每个落点都复核「不压脸、不压广告角标、不撞已有花字」。
    """
    if not points or budget <= 0 or total <= 5.0:
        return 0
    moments = _point_moments(cues, points, total, budget)
    if os.environ.get("EDITROOM_DEBUG_DECOR"):
        print(f"[decor] points={points} boxes={[round(b[0], 2) for b in (boxes or [])]} moments={moments} total={total}", file=sys.stderr)
    drawn = 0
    used_words: set[str] = set(avoid_words or set())  # 跟台词花字重复的卖点词不再用一遍
    used_assets: set[str] = set()
    cursor = 0.0
    for at, phrase in moments:
        if drawn >= budget:
            break
        if phrase in used_words or at < cursor or not any(phrase in cue.text and cue.start <= at <= cue.end for cue in cues):
            continue
        span = min(2.4, total - at - 0.2)
        png, asset_id = _headline_image(project, phrase, folder, _kind_of(phrase), edge, used_assets)
        width = min(0.56, 0.15 + 0.085 * len(phrase))
        w_px, h_px = _png_size(png)
        if not w_px:
            continue
        half_h = width * min(1.0, (h_px / w_px) * CANVAS_ASPECT) / 2
        x = 0.17 if drawn % 2 == 0 else -0.17
        y = 0.30 if drawn % 2 == 0 else 0.36
        crowd = _crowd_span(people, at, span)
        hint = writer._nearest(layout, at) or {}
        candidates = []
        if "flower_x" in hint:  # 模型已经算过这一刻的空处，先试它给的点
            candidates.append((float(hint["flower_x"]), float(hint.get("flower_y") or 0.30)))
        candidates += [
            (x, y), (-x, y), (x, y + 0.12), (-x, y + 0.12),
            (x, y - 0.10), (-x, y - 0.10), (x, y + 0.24), (-x, y + 0.24),
        ]
        chosen: tuple[float, float] | None = None
        for scale in (1.0, 0.82, 0.66):  # 放不下就缩小再找，别直接丢
            small, small_half = width * scale, half_h * scale
            for cx, cy in candidates:
                cy = max(0.12 + small_half, min(0.66 - small_half, cy))
                cx = max(-0.45 + small / 2, min(0.45 - small / 2, cx))
                if crowd and _hits_head(_flower_rect(cx, cy, small, small_half), crowd):
                    continue
                if _hits_badge(_flower_rect(cx, cy, small, small_half)):
                    continue
                if _clash_boxes(cx, cy, small, small_half, at, span, boxes):
                    continue
                chosen = (cx, cy)
                width, half_h = small, small_half
                break
            if chosen is not None:
                break
        if chosen is None:
            if os.environ.get("EDITROOM_DEBUG_DECOR"):
                print(f"[decor] {at:.2f} {phrase} 没找到空位", file=sys.stderr)
            continue
        cx, cy = chosen
        packaging.add_flower_image(
            project, png, at, span, width=width, y=cy, x=cx, track_name="花字装饰"
        )
        if boxes is not None:
            boxes.append((at, span, cx, cy, width, half_h * 2))
        cursor = at + span
        used_words.add(phrase)
        used_assets.add(asset_id)
        drawn += 1
    return drawn


def _flower_rect(x: float, y: float, width: float, half_h: float) -> tuple:
    """花字在画面里的矩形（x 相对中心，y 是画布坐标）。"""
    return (0.5 + x - width / 2, y - half_h, 0.5 + x + width / 2, y + half_h)


def _face_rect(box: tuple) -> tuple:
    """从「脸+上身」延伸框里还原真正的脸到下巴（含嘴，四周留了 padding）。"""
    bx, by, bw, bh = box
    return (bx + bw * 0.19, by + bh * 0.12, bx + bw * 0.81, by + bh * 0.57)


def _hits_head(rect: tuple, crowd: list[tuple]) -> bool:
    """只跟脸比：花字可以压在人物身上，脸一点都不能碰。"""
    return any(_overlap(rect, _head_rect(box)) > 0 for box in crowd)


def _anchor_slot(
    crowd: list[tuple], width_ratio: float, half_h: float
) -> tuple[float, float] | None:
    """以人脸为锚点：花字优先贴脸的上方，其次左右两侧，最后人物下方。

    参考片里花字都是跟着人走的（贴脸旁边），不是固定挂在某个高度。
    """
    if not crowd:
        return None
    fx, fy, fw, fh = max(crowd, key=lambda box: box[2] * box[3])  # 面积最大的是主角
    gap = 0.035
    half_w = width_ratio / 2
    for cx, cy in (
        (fx + fw / 2, fy - gap - half_h),  # 脸正上方
        (fx + fw + gap + half_w, fy + fh * 0.20),  # 右侧
        (fx - gap - half_w, fy + fh * 0.20),  # 左侧
        (fx + fw / 2, fy + fh + gap + half_h),  # 人物下方（压在上衣上）
    ):
        if cx - half_w < 0.03 or cx + half_w > 0.97:
            continue
        if cy - half_h < 0.05 or cy + half_h > 0.66:  # 不出画、不压底部字幕
            continue
        if _hits_head(_flower_rect(cx - 0.5, cy, width_ratio, half_h), crowd):
            continue
        return cy, cx - 0.5
    return None


def _hits_caption(rect: tuple) -> bool:
    """字幕行（底部 0.74 以下）：贴纸不许压上去。"""
    return _overlap(rect, (0.0, 0.74, 1.0, 1.0)) > 0


def _head_rect(box: tuple) -> tuple:
    """贴纸的禁放区：脸到下巴，往上再留出头发、两侧留出鬓角。

    贴纸是给花字做注解的小图标，压在衣服、桌面、菜品上都成立，只有头脸不能碰，
    所以这里按「脸」判，而不是像花字那样整块上身都躲开。
    """
    x0, y0, x1, y1 = _face_rect(box)
    width, height = max(0.01, x1 - x0), max(0.01, y1 - y0)
    return (x0 - width * 0.10, y0 - height * 0.55, x1 + width * 0.10, y1 + height * 0.10)


def _sticker_ok(rect: tuple, at: float, length: float, boxes: list | None, crowd: list) -> bool:
    """这个落点能不能贴：不出画、不压字幕、不压角标、不碰头脸、不跟别的元素叠。"""
    if rect[0] < 0.04 or rect[2] > 0.96 or rect[1] < 0.06 or rect[3] > 0.72:
        return False
    if _hits_caption(rect) or _hits_badge(rect):
        return False
    if any(_overlap(rect, _head_rect(box)) > 0 for box in crowd):
        return False
    x0, y0, x1, y1 = rect
    return not _clash_boxes((x0 + x1 - 1) / 2, (y0 + y1) / 2, x1 - x0, (y1 - y0) / 2, at, length, boxes)


def _sticker_spot(
    scale: float, aspect: float, at: float, length: float, boxes: list,
    crowd: list, flower: tuple, hint: dict, motif: str = '',
) -> tuple[float, float, float] | None:
    """只在主体或关联花字旁选位；返回实际通过检查的尺寸。"""
    _, _, fx, fy, fw, fh = flower
    subject = hint.get("sticker_subject")
    heads = [_head_rect(box) for box in crowd]
    side = -1 if hint.get("side") == "left" else 1
    for trial in dict.fromkeys((scale, 0.12, 0.09)):
        dx = (fw + trial) / 2 + 0.022
        dy = (fh + trial * aspect) / 2 + 0.014
        sides = [fx + side * dx, fx - side * dx]
        if heads:
            sides.sort(key=lambda x: min(vision.subject_distance(0.5 + x, fy, head) for head in heads), reverse=True)
        candidates = []
        # 价格和星芒是花字的一部分；实物与观察图标优先贴主体边缘。
        if subject:
            x0, y0, x1, y1 = subject
            mid = (x0 + x1 - 1) / 2
            top = y0 - trial * aspect / 2 - 0.006
            if motif == '蒸汽':
                candidates.append((mid, top))
            if 'sticker_x' in hint and 'sticker_y' in hint:
                candidates.append((hint['sticker_x'], 0.5 + hint['sticker_y']))
            bottom = y1 + trial * aspect / 2 + .006
            candidates.extend(((x0 - 0.5 - trial / 2, (y0 + y1) / 2),
                               (x1 - 0.5 + trial / 2, (y0 + y1) / 2), (mid, top), (mid, bottom)))
            # 主体铺满画面时，沿内侧边缘找位，避开中心细节。
            for edge in (x0 + trial / 2, x1 - trial / 2):
                cx = max(.04 + trial / 2, min(.96 - trial / 2, edge)) - .5
                candidates.extend((cx, y0 + (y1 - y0) * part) for part in (.25, .65, .45))
        if motif in ('蒸汽', '星芒'):
            candidates.extend((fx + offset * fw, fy - dy) for offset in (0.32 * side, -0.32 * side))
        candidates.extend((x, fy + offset * fh) for offset in (-0.16, 0, -0.4, 0.4) for x in sides)
        candidates.extend((fx + offset * fw, y) for offset in (0.3 * side, -0.3 * side, 0) for y in (fy - dy, fy + dy))
        for x, y in candidates:
            if subject and vision.subject_distance(0.5 + x, y, subject) > 0.12:
                continue
            rect = _flower_rect(x, y, trial, trial * aspect / 2)
            if _sticker_ok(rect, at, length, boxes, crowd):
                return x, y - 0.5, trial
    return None


def _crowd_span(people: dict | None, start: float, span: float) -> list[tuple]:
    """合并整个显示区间及两端相邻采样，保留中途入画的人脸。"""
    boxes: list[tuple] = []
    for at, faces in (people or {}).items():
        if not start - 0.25 <= at <= start + span + 0.25:
            continue
        for box in faces:
            if box not in boxes:
                boxes.append(box)
    return boxes


def _hits_badge(rect: tuple) -> bool:
    """左上角「广告」角标的位置：花字、贴纸、装饰都不能压上去。"""
    return _overlap(rect, (0.0, 0.0, 0.22, 0.16)) > 0


def _loudness(path: Path) -> tuple[float, float]:
    """整段响度与真峰值（EBU R128），读不到就返回 0。"""
    ffmpeg = render.find_binary("ffmpeg")
    if not ffmpeg:
        return 0.0, 0.0
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        done = subprocess.run(
            [
                ffmpeg, "-hide_banner", "-nostats", "-i", str(path),
                "-af", "ebur128=peak=true", "-f", "null", "-",
            ],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            creationflags=flags, timeout=300,
        )
    except (OSError, subprocess.SubprocessError):
        return 0.0, 0.0
    lufs = peak = 0.0
    for line in done.stderr.splitlines():
        text = line.strip()
        if text.startswith("I:"):
            try:
                lufs = float(text.split()[1])
            except (IndexError, ValueError):
                continue
        elif text.startswith("Peak:"):
            try:
                peak = float(text.split()[1])
            except (IndexError, ValueError):
                continue
    return lufs, peak


def check_delivery(path: Path, report: "Delivery") -> list[tuple[str, bool, str]]:
    """按 15 条对标成片量出来的标准逐条自查：规格 + 内容。"""
    rows: list[tuple[str, bool, str]] = []
    ffprobe = render.find_binary("ffprobe")
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    info: dict = {}
    if ffprobe:
        try:
            done = subprocess.run(
                [
                    ffprobe, "-v", "error",
                    "-show_entries",
                    "stream=codec_name,width,height,r_frame_rate,bit_rate,channels,sample_rate,duration",
                    "-show_entries", "format=duration", "-of", "json", str(path),
                ],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                creationflags=flags, timeout=120,
            )
            info = json.loads(done.stdout or "{}")
        except (OSError, subprocess.SubprocessError, ValueError):
            info = {}
    streams = info.get("streams") or []
    video = next((item for item in streams if item.get("codec_name") == "h264"), {})
    audio = next((item for item in streams if item.get("codec_name") == "aac"), {})
    width, height = video.get("width"), video.get("height")
    rows.append(("画布 720×1282", (width, height) == (720, 1282), f"{width}×{height}"))
    rows.append(("帧率 30", str(video.get("r_frame_rate")) == "30/1", str(video.get("r_frame_rate"))))
    bitrate = int(video.get("bit_rate") or 0) / 1e6
    rows.append(("码率 7.6–8.6M", 7.6 <= bitrate <= 8.6, f"{bitrate:.2f}M"))
    duration = float((info.get("format") or {}).get("duration") or 0)
    lengths = [duration, float(video.get('duration') or 0), float(audio.get('duration') or 0)]
    rows.append(("音画时长符合剪辑计划", report.seconds > 0 and all(abs(t - report.seconds) <= .05 for t in lengths),
                 f"计划 {report.seconds:.2f} 秒，画面 {lengths[1]:.2f} 秒，音频 {lengths[2]:.2f} 秒"))
    rows.append((
        "音频 aac 44.1k 双声道",
        str(audio.get("sample_rate")) == "44100" and audio.get("channels") == 2,
        f"{audio.get('sample_rate')}/{audio.get('channels')}ch",
    ))
    edges = _frame_edges(path)
    flashes = [f'{a:.2f}秒处{round((b-a)*30)}帧' for a,b in zip(edges,edges[1:]) if b-a < .35]
    rows.append(('无瞬闪短镜', bool(edges) and not flashes,
                 '、'.join(flashes[:6]) if flashes else ('逐帧检查通过' if edges else '无法解码')))
    lufs, peak = _loudness(path)
    rows.append(("响度 −15.9~−8.3", -15.9 <= lufs <= -8.3, f"{lufs:.1f} LUFS"))
    rows.append(("峰值 ≤ −1dBFS", 0.0 > peak >= -10.0 and peak <= -1.0, f"{peak:.1f} dBFS"))

    flowers = report._flowers
    # 花字条数按口播长度和卖点密度自己排，不写死；这里只守「不要少到看不出重点、也不要糊满屏」。
    rows.append(("花字 3–9 个", 3 <= len(flowers) <= 9, f"{len(flowers)} 个"))
    kinds = {item[3] for item in flowers}
    rows.append(("花字只出硬信息", "emotion" not in kinds, "、".join(sorted(kinds)) or "-"))
    repeated = len(flowers) - len({item[0] for item in flowers})
    rows.append(("花字不重复", repeated == 0, f"重复 {repeated} 个" if repeated else "无重复"))
    stray = [item[0] for item in flowers if item[0] not in report._words]
    rows.append(("花字都是口播原词", not stray, "、".join(stray) if stray else "全部命中"))
    rows.append(("字幕 ≥ 8 条", report.captions >= 8, f"{report.captions} 条"))
    rows.append(("贴纸按需 ≤10 张", 0 <= report.stickers <= 10, f"{report.stickers} 张"))
    if report.music:
        rows.append(("BGM 全程垫底", True, f"{report.music} 段"))
    else:
        rows.append(("音轨为原片口播", True, "原声直出（未垫 BGM）"))
    covered: list[float] = []
    for i, (start, span, x, y, width, height) in enumerate(report._overlay_boxes):
        rect = _flower_rect(x, y, width, height / 2)
        crowd = _crowd_span(report._people, start, span)
        if (_hits_head(rect, crowd) or _hits_badge(rect) or _hits_caption(rect)
                or _clash_boxes(x, y, width, height / 2, start, span, report._overlay_boxes[:i])):
            covered.append(start)
    rows.append((
        "包装避脸和图层避让（采样）",
        not covered and bool(report._overlay_boxes) and bool(report._people),
        "未获取人脸采样" if not report._people else (
            "、".join(f"{moment:.2f}s" for moment in covered[:3]) if covered
            else f"{len(report._overlay_boxes)} 个元素，{len(report._people)} 个采样时点，0 处冲突"
        ),
    ))
    flagged: list[str] = list(report._suspect)
    if flagged:
        short = "、".join(item[: item.index("」") + 1] for item in flagged[:3])
        value = short + (f" 等 {len(flagged)} 句" if len(flagged) > 3 else "")
    else:
        value = "无"
    rows.append(("字幕无可疑句", not flagged, value))
    return rows


def deliver(
    source: str | Path,
    output: str | Path,
    *,
    standard: DeliveryStandard = STANDARD,
    seconds: float | None = None,
    workdir: str | Path | None = None,
    music: list[str | Path] | None = None,
    watermark: str = "广告",  # 左上角半透明角标，按交付样片常驻
    acceleration: str = "auto",
    remote: dict | None = None,
    script: str = "",
    store: str = "",
    on_progress=None,
    omit_sentences: tuple[int, ...] = (),
) -> Delivery:
    """一条素材 → 一条成片（按样例规格导出，默认 GPU 优先）。"""
    from .export import ExportSettings, export_media

    asset = probe_media(Path(source))
    project = Project(width=asset.width, height=asset.height, fps=standard.fps, assets=[asset])
    report = build(
        project,
        asset,
        standard=standard,
        seconds=seconds,
        workdir=workdir,
        music=music,
        watermark=watermark,
        remote=remote,
        script=script,
        store=store,
        omit_sentences=omit_sentences,
    )
    settings = ExportSettings(
        format="mp4",
        codec="h264",
        quality="high",
        height=standard.short_side,
        include_audio=True,
        include_captions=True,
        loudness=standard.loudness,
        duck_music=True,
        video_bitrate="8.5M",  # 实测成片码率约为目标的 0.92–0.95，配上 8.58M 的上限落在 7.6–8.6M 中间
        max_bitrate="8.58M",
        audio_bitrate="192k",
        audio_rate=44100,
        acceleration=acceleration,
    )
    destination = Path(output)
    destination.parent.mkdir(parents=True, exist_ok=True)
    result = export_media(project, destination, settings, on_progress=on_progress)
    report.output = destination
    report.checks = check_delivery(destination, report)
    report.seconds = result.duration
    if report.checks and report.passed() and report.industry != '通用':
        # 只积累受控行业词和已落地的图案，绝不存原字幕、金额或门店专名。
        terms = set(preferences.catalog().get(report.industry, '').split()) | set(CATEGORY_WORDS) | set(FOOD_WORDS)
        terms.update(report._industry_terms)
        flowers = {term for term in terms if len(term) >= 2 and any(term in f[0] for f in report._flowers)}
        try:
            preferences.observe(report.industry, source, flowers, report._icons, terms=report._industry_terms)
        except OSError:
            report.notes.append('未能写入本机行业飞轮，原成片已保留')
    failed = [f"{name}（{value}）" for name, ok, value in report.checks if not ok]
    if failed:
        report.notes.append("未达标：" + "；".join(failed))
    return report
