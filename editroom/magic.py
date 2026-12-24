"""Magic: a local, offline planner that turns a sentence into edit actions.

Port of Editroom/Magic (MagicPlan + AutoPlanner) without Apple Intelligence:
the same structured edits, decided by deterministic rules on Windows, and every
plan is applied as a single undoable step.
"""

from __future__ import annotations

import json
import re
import urllib.request
from dataclasses import dataclass, field

from . import actions
from .model import CLIP_AUDIO, CLIP_TEXT, Clip, Project

NUMBER = re.compile(r"(\d+(?:\.\d+)?)")
TITLE = re.compile(r"标题(?:叫|是|写|用)?\s*[「“\"]?([^，,。；;\s」”\"]+)")
ONLY = re.compile(r"只用\s*([^，,。；;\s]+)")
SKIP = re.compile(r"(?:去掉|排除|不要|别用)\s*([^，,。；;\s]+)")
MENTION = re.compile(r"@([^\s,，。;；]+)")

SPEED_WORDS = ("倍速", "速度", "加速", "减速", "speed", "slow", "fast")
STRIP_WORDS = ("变慢", "慢动作", "快动作")


@dataclass
class Plan:
    steps: list[tuple[str, dict]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    reply: str = ""

    @property
    def empty(self) -> bool:
        return not self.steps


def _first_number(text: str, default: float | None = None) -> float | None:
    match = NUMBER.search(text)
    if match is None:
        return default
    try:
        return float(match.group(1))
    except ValueError:
        return default


def _seconds_from(text: str, default: float | None = None) -> float | None:
    """把「5 分钟」「90 秒」读成秒；没有数字就用默认值。"""
    numbers = NUMBER.findall(text)
    if not numbers:
        return default
    value = float(numbers[0])
    if "分" in text and "秒" not in text:
        value *= 60
    return value


def _mentions(text: str) -> list[str]:
    return [value.strip() for value in MENTION.findall(text) if value.strip()]


def _search_clips(project: Project, term: str) -> list[Clip]:
    if term in ("playhead", "光标"):
        return []
    needle = term.lower()
    found: list[Clip] = []
    for clip in project.clips:
        asset = project.asset(clip.asset_id)
        haystack = " ".join(
            filter(
                None,
                [
                    clip.id,
                    asset.name if asset else "",
                    clip.text.text if clip.kind == CLIP_TEXT else "",
                ],
            )
        ).lower()
        if needle in haystack:
            found.append(clip)
    return found


def targets(project: Project, text: str, playhead: float = 0.0) -> list[Clip]:
    """The clips a request is about: @mentions, the playhead, or everything."""
    picked: list[Clip] = []
    for term in _mentions(text):
        if term in ("playhead", "光标"):
            hit = project.clip_at(playhead)
            if hit is not None:
                picked.append(hit)
        else:
            picked.extend(_search_clips(project, term))
    chosen = [clip for clip in picked if clip is not None]
    if chosen:
        return list({clip.id: clip for clip in chosen}.values())
    return [clip for clip in project.clips if clip.kind not in (CLIP_TEXT,)]


CONNECTORS = re.compile(r"(?:然后|接着|再然后|再把|再给|再|并且|同时|顺便|[，,；;、])")


def plan(project: Project, text: str, playhead: float = 0.0) -> Plan:
    """一句话里可以有多件事：拆开各自出步骤，再合成一个计划（Mac 的 LocalCombined）。"""
    request = (text or "").strip()
    if "@" in request:
        return _plan_one(project, request, playhead)
    parts = [piece for piece in (p.strip(" 。.") for p in CONNECTORS.split(request)) if piece]
    if len(parts) <= 1:
        return _plan_one(project, request, playhead)
    combined = Plan()
    matched = 0
    for part in parts:
        piece = _plan_one(project, part, playhead)
        if not piece.steps:
            continue
        matched += 1
        combined.steps.extend(piece.steps)
        combined.notes.extend(piece.notes or [piece.reply])
    if not matched:
        return _plan_one(project, request, playhead)
    # 「改进一下，收紧到 8 秒」这种被逗号拆开的同一件事，合成一步（后面的参数补上）。
    merged: list[tuple[str, dict]] = []
    for name, args in combined.steps:
        if name in ("auto_edit", "improve_edit") and merged and merged[-1][0] == name:
            merged[-1][1].update({key: value for key, value in args.items() if value not in (None, "", False)})
        else:
            merged.append((name, dict(args)))
    combined.steps = merged
    combined.reply = "；".join(combined.notes)
    return combined


def _plan_one(project: Project, request: str, playhead: float = 0.0) -> Plan:
    """单个意图：把一句话变成步骤，认不出时返回空计划。"""
    lowered = request.lower()
    result = Plan()

    if any(word in lowered for word in ("生成字幕", "自动字幕", "识别语音", "识别台词", "语音转文字", "转写")):
        if not project.assets:
            result.reply = "素材库还是空的，先导入带声音的视频。"
            return result
        result.steps.append(("transcribe", {}))
        result.notes.append("自动生成字幕")
        result.reply = "正在识别语音，转写完成后字幕会直接上时间线。"
        return result

    if any(
        word in lowered
        for word in ("改进", "优化", "整理", "修剪一下", "收紧", "精简", "去重", "清理时间线", "去掉", "排除")
    ):
        if not project.video_tracks() or not project.clips_on(project.video_tracks()[0].id):
            result.reply = "时间线还是空的：先说「自动成片」生成一版，再让我改进。"
            return result
        seconds = _seconds_from(request)
        args: dict = {"seconds": seconds} if seconds and seconds >= 3 else {}
        title = TITLE.findall(request)
        if title:
            args["title"] = title[0].strip()
        only = ONLY.findall(request)
        if only:
            args["only"] = [only[0].strip()]
        skip = SKIP.findall(request)
        if skip:
            args["skip"] = [skip[0].strip()]
        result.steps.append(("improve_edit", args))
        result.notes.append("改进现有剪辑")
        scope = ""
        if args.get("only"):
            scope = f"只用「{args['only'][0]}」"
        elif args.get("skip"):
            scope = f"排除「{args['skip'][0]}」"
        result.reply = (
            f"保留你的顺序和音乐{'，' + scope if scope else ''}，把成品收紧到约 {args['seconds']:.0f} 秒。"
            if args.get("seconds")
            else f"保留你的顺序和音乐{'，' + scope if scope else ''}，去重、删弱镜头、补空隙、按拍对齐。"
        )
        return result

    if any(
        word in lowered
        for word in ("交付标准", "交付成片", "标准成片", "按标准剪", "成片交付", "按成片")
    ):
        if not project.assets:
            result.reply = "素材库还是空的，先导入视频或图片。"
            return result
        seconds = _seconds_from(request)
        args = {"seconds": seconds} if seconds and seconds >= 5 else {}
        result.steps.append(("delivery_edit", args))
        result.notes.append("按交付标准出成片")
        span = f"约 {seconds:.0f} 秒" if args.get("seconds") else "约 20 秒"
        result.reply = (
            f"按样例标准出一条{span}竖屏成片：约 2 秒一个镜头、口播字幕、花字、贴纸、配乐躲避人声。"
        )
        return result

    if any(
        word in lowered
        for word in (
            "自动成片",
            "自动剪辑",
            "一键成片",
            "整片重剪",
            "帮我剪个",
            "剪个片子",
            "剪一个片子",
            "剪成",
            "剪一条",
            "剪一段",
            "剪一版",
            "做成一条",
        )
    ):
        if not project.assets:
            result.reply = "素材库还是空的，先导入视频或图片。"
            return result
        seconds = _seconds_from(request)
        args = {"seconds": seconds} if seconds and seconds >= 3 else {}
        if any(word in lowered for word in ("竖屏", "9:16", "纵向")):
            args["portrait"] = True
        if any(word in lowered for word in ("横屏", "16:9")):
            args["portrait"] = False
        if any(word in lowered for word in ("快一点", "快节奏", "有冲击", "燃")):
            args["pace"] = "fast"
        elif any(word in lowered for word in ("慢一点", "舒缓", "安静", "唯美")):
            args["pace"] = "calm"
        title = TITLE.findall(request)
        if title:
            args["title"] = title[0].strip()
        result.steps.append(("auto_edit", args))
        result.notes.append("自动成片")
        if args.get("seconds"):
            result.reply = f"从素材库挑最佳镜头，剪成约 {args['seconds']:.0f} 秒"
        else:
            result.reply = "从素材库挑最佳镜头，有音乐就卡在节拍上"
        if args.get("title"):
            result.reply += f"，标题「{args['title']}」"
        result.reply += "。"
        return result

    pool = targets(project, request, playhead)
    if not pool:
        result.reply = "时间线上还没有可编辑的片段。"
        return result

    if any(word in lowered for word in ("节拍", "beat")):
        result.steps.append(("cut_to_beats", {}))
        result.notes.append("按音乐节拍切割")
        result.reply = "正在按节拍切割视频片段。"
        return result

    if any(word in lowered for word in ("竖屏", "9:16", "纵向")) and any(
        word in lowered for word in ("导出", "改", "设", "变", "做成", "转")
    ):
        result.steps.append(("set_canvas", {"width": 1080, "height": 1920}))
        result.notes.append("画布改为 1080×1920 竖屏")
        result.reply = "画布已改为竖屏 9:16。"
        return result

    if any(word in lowered for word in ("方形", "1:1", "正方形")):
        result.steps.append(("set_canvas", {"width": 1080, "height": 1080}))
        result.notes.append("画布改为 1080×1080 方形")
        result.reply = "画布已改为 1:1 方形。"
        return result

    if any(word in lowered for word in ("横屏", "16:9")):
        result.steps.append(("set_canvas", {"width": 1920, "height": 1080}))
        result.notes.append("画布改为 1920×1080")
        result.reply = "画布已改为 16:9 横屏。"
        return result

    if any(word in lowered for word in ("去掉", "删除", "删掉")):
        if any(word in lowered for word in ("前", "开头")) and _mentions(request):
            seconds = _first_number(lowered, 1.0) or 1.0
            for clip in pool:
                result.steps.append(
                    ("trim_clip", {"clip_id": clip.id, "start": round(clip.start + seconds, 3)})
                )
            result.notes.append(f"每段开头去掉 {seconds:g} 秒")
            result.reply = f"已去掉每段开头 {seconds:g} 秒。"
            return result
        if any(word in lowered for word in ("片段", "clip")) or _mentions(request):
            ids = [clip.id for clip in pool]
            result.steps.append(("delete_clips", {"clip_ids": ids, "ripple": True}))
            result.notes.append(f"删除 {len(ids)} 个片段")
            result.reply = f"已删除 {len(ids)} 个片段。"
            return result

    if any(word in lowered for word in ("切成", "分割成", "切一刀", "split")) or (
        "每" in lowered and "秒" in lowered
    ):
        seconds = _first_number(lowered, 0.0) or 0.0
        if 0.1 <= seconds <= 600:
            result.steps.append(("split_every", {"seconds": seconds, "clip_ids": [c.id for c in pool]}))
            result.notes.append(f"每 {seconds:g} 秒切一刀")
            result.reply = f"已每 {seconds:g} 秒切一刀。"
            return result

    if any(word in lowered for word in ("变速曲线", "曲线变速", "缓入", "缓出", "ramp")):
        start = 0.5
        end = 2.0
        numbers = [float(value) for value in NUMBER.findall(lowered)]
        if len(numbers) >= 2:
            start, end = numbers[0], numbers[1]
        for clip in pool:
            result.steps.append(
                ("set_speed_ramp", {"clip_id": clip.id, "start_speed": start, "end_speed": end})
            )
        result.notes.append(f"变速曲线 {start:g}x → {end:g}x")
        result.reply = f"已加变速曲线：开头 {start:g}x，结尾 {end:g}x。"
        return result

    if any(word in lowered for word in SPEED_WORDS):
        speed = _first_number(lowered, 1.0) or 1.0
        if 0.05 <= speed <= 10:
            for clip in pool:
                result.steps.append(("set_speed", {"clip_id": clip.id, "speed": speed}))
            result.notes.append(f"速度 {speed:g}x")
            result.reply = f"已把速度设为 {speed:g}x。"
            return result

    if any(word in lowered for word in ("叠化", "转场", "溶解", "transition", "dissolve")):
        duration = _first_number(lowered, 0.5) or 0.5
        duration = max(0.1, min(duration, 3.0))
        made = 0
        for track in project.video_tracks():
            pool_on_track = project.clips_on(track.id)
            for clip in pool_on_track[1:]:
                result.steps.append(
                    ("set_transition", {"clip_id": clip.id, "kind": "dissolve", "duration": duration})
                )
                made += 1
        result.notes.append(f"{made} 处叠化转场")
        result.reply = f"已在 {made} 个衔接处加叠化转场（{duration:g} 秒）。"
        return result

    if any(word in lowered for word in ("黑白", "去饱和", "灰色", "black and white", "desaturate")):
        for clip in pool:
            result.steps.append(("set_grade", {"clip_id": clip.id, "saturation": 0.0}))
        result.notes.append("去饱和（黑白）")
        result.reply = "已把画面调成黑白。"
        return result

    if any(word in lowered for word in ("调亮", "变亮", "亮一点", "brighter")):
        for clip in pool:
            result.steps.append(
                ("set_grade", {"clip_id": clip.id, "exposure": min(2.0, clip.grade.exposure + 0.3)})
            )
        result.notes.append("整体提亮")
        result.reply = "已整体提亮。"
        return result

    if any(word in lowered for word in ("调暗", "变暗", "暗一点", "darker")):
        for clip in pool:
            result.steps.append(
                ("set_grade", {"clip_id": clip.id, "exposure": max(-2.0, clip.grade.exposure - 0.3)})
            )
        result.notes.append("整体压暗")
        result.reply = "已整体压暗。"
        return result

    if any(word in lowered for word in ("暖色", "偏暖", "warm")):
        for clip in pool:
            result.steps.append(("set_grade", {"clip_id": clip.id, "temperature": 0.35}))
        result.reply = "已把画面调暖。"
        return result

    if any(word in lowered for word in ("冷色", "偏冷", "cool")):
        for clip in pool:
            result.steps.append(("set_grade", {"clip_id": clip.id, "temperature": -0.35}))
        result.reply = "已把画面调冷。"
        return result

    if any(word in lowered for word in ("人声隔离", "去背景音", "人声增强", "voice isolation")):
        for clip in pool:
            result.steps.append(("set_audio", {"clip_id": clip.id, "enhance": "voice"}))
        result.reply = "已开启人声隔离。"
        return result

    if any(word in lowered for word in ("降噪", "去噪", "噪音", "denoise")):
        for clip in pool:
            result.steps.append(("set_audio", {"clip_id": clip.id, "enhance": "denoise"}))
        result.reply = "已开启降噪。"
        return result

    if any(word in lowered for word in ("静音", "mute")):
        for clip in pool:
            result.steps.append(("set_audio", {"clip_id": clip.id, "muted": True}))
        result.reply = "已把选中的片段静音。"
        return result

    if any(word in lowered for word in ("音量", "增益", "volume", "gain")):
        number = _first_number(lowered, -6.0) or -6.0
        gain = -abs(number) if any(word in lowered for word in ("降", "小", "低", "down")) else number
        for clip in pool:
            result.steps.append(("set_audio", {"clip_id": clip.id, "gain_db": gain}))
        result.reply = f"音量已设为 {gain:g} dB。"
        return result

    if any(word in lowered for word in ("推近", "拉远", "镜头运动", "ken burns", "zoom")):
        for clip in pool:
            result.steps.append(("set_transform", {"clip_id": clip.id, "zoom_move": "in"}))
        result.reply = "已给片段加推近的镜头运动。"
        return result

    if any(word in lowered for word in ("倒放", "反过来放", "反向播放")):
        for clip in pool:
            if clip.kind in ("video", "audio"):
                result.steps.append(("reverse_clip", {"clip_id": clip.id}))
        if result.steps:
            result.notes.append("倒放")
            result.reply = "把选中的片段倒过来放了，再来一次可以恢复。"
            return result

    if any(word in lowered for word in ("变速曲线", "速度斜坡", "速度渐变", "慢进快出", "快进慢出", "先慢后快", "先快后慢")):
        slow_first = any(word in lowered for word in ("慢进", "先慢"))
        start_speed, end_speed = (0.5, 2.0) if slow_first else (2.0, 0.5)
        for clip in pool:
            result.steps.append(
                ("set_speed_ramp", {"clip_id": clip.id, "start_speed": start_speed, "end_speed": end_speed})
            )
        result.notes.append("加变速曲线")
        result.reply = f"给选中的片段加了从 {start_speed:g} 倍到 {end_speed:g} 倍的速度曲线。"
        return result

    if any(word in lowered for word in ("标记", "marker")):
        result.steps.append(("add_marker", {"time": round(playhead, 3)}))
        result.reply = "已在播放头位置加标记。"
        return result

    quoted = re.search(r"[“\"「](.+?)[”\"」]", request)
    if quoted and any(word in lowered for word in ("文字", "字幕", "标题", "title", "text")):
        result.steps.append(
            (
                "add_text",
                {"text": quoted.group(1), "start": round(playhead, 3), "duration": 3.0},
            )
        )
        result.reply = f"已在播放头位置添加文字「{quoted.group(1)}」。"
        return result

    result.reply = (
        "没听懂这句。可以试试：每 3 秒切一刀、给最后一段加变速曲线 0.5 2、"
        "全部加叠化、调亮一点、人声隔离、按节拍剪辑、竖屏。"
    )
    return result


REMOTE_STEPS = {
    "set_grade",
    "set_audio",
    "set_speed",
    "set_speed_ramp",
    "set_transform",
    "set_transition",
    "set_canvas",
    "delete_clips",
    "split_every",
    "trim_clip",
    "add_marker",
    "add_text",
    "cut_to_beats",
}

REMOTE_PROMPT = (
    "你是视频剪辑助手。把用户的中文请求翻译成 JSON，只输出这个结构："
    '{"steps":[{"tool":"set_grade","args":{"clip_id":"…","exposure":0.3}}],"reply":"一句话说明"}。'
    "tool 只能是：set_grade(曝光/对比度/饱和度/色温/色调/阴影/高光)、set_audio(增益/静音/降噪/人声隔离)、"
    "set_speed、set_speed_ramp、set_transform(推近/拉远)、set_transition、set_canvas、delete_clips、"
    "split_every、trim_clip、add_marker、add_text、cut_to_beats。clip_id 必须来自给出的片段列表。"
)


def _clip_brief(project: Project) -> str:
    lines = []
    for clip in project.ordered_clips()[:40]:
        asset = project.asset(clip.asset_id)
        name = asset.name if asset is not None else "—"
        lines.append(
            f"{clip.id} | {clip.kind} | {name} | 起点 {clip.start:.2f}s | 时长 {clip.duration:.2f}s"
        )
    return "\n".join(lines)


def plan_remote(
    project: Project,
    text: str,
    playhead: float = 0.0,
    base_url: str = "",
    api_key: str = "",
    model: str = "",
    timeout: float = 20.0,
) -> Plan | None:
    """在线大模型出计划（OpenAI 兼容）；地址或 key 缺失、网络失败都返回 None 以便回落。"""
    address = (base_url or "").strip().rstrip("/")
    if not address or not (api_key or "").strip():
        return None
    url = address if address.endswith("/chat/completions") else address + "/chat/completions"
    body = json.dumps(
        {
            "model": (model or "gpt-4o-mini").strip(),
            "temperature": 0.2,
            "messages": [
                {"role": "system", "content": REMOTE_PROMPT},
                {
                    "role": "user",
                    "content": f"播放头 {playhead:.2f}s\n片段：\n{_clip_brief(project)}\n\n请求：{text}",
                },
            ],
        }
    ).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key.strip()}"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - 用户填写的地址
            payload = json.loads(response.read(400_000).decode("utf-8", "replace"))
        content = payload["choices"][0]["message"]["content"]
    except Exception:  # noqa: BLE001 - 任何失败都退回本地规则
        return None
    start = content.find("{")
    end = content.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(content[start : end + 1])
    except ValueError:
        return None
    result = Plan()
    known = {clip.id for clip in project.clips}
    for step in data.get("steps") or []:
        if not isinstance(step, dict):
            continue
        tool = str(step.get("tool") or "").strip()
        args = step.get("args") if isinstance(step.get("args"), dict) else {}
        if tool not in REMOTE_STEPS:
            continue
        clip_id = args.get("clip_id")
        if clip_id is not None and clip_id not in known:
            continue
        result.steps.append((tool, args))
        result.notes.append(tool)
    if not result.steps:
        return None
    result.reply = str(data.get("reply") or "已按在线模型给出的计划执行。")
    return result


def plan_best(
    project: Project, text: str, playhead: float = 0.0, remote: dict | None = None
) -> Plan:
    """先看本地规则；配置了在线模型且本地没听懂时，交给大模型。"""
    local = plan(project, text, playhead)
    if local.steps or not remote:
        return local
    chosen = plan_remote(
        project,
        text,
        playhead,
        base_url=str(remote.get("base_url") or ""),
        api_key=str(remote.get("api_key") or ""),
        model=str(remote.get("model") or ""),
    )
    return chosen or local


def split_every(project: Project, seconds: float, clip_ids: list[str] | None = None) -> int:
    """Cut every selected clip into pieces no longer than `seconds`."""
    if seconds <= 0.1:
        return 0
    wanted = set(clip_ids or [])
    made = 0
    for track in project.video_tracks():
        clips = [
            clip
            for clip in project.clips_on(track.id)
            if clip.kind not in (CLIP_TEXT,) and (not wanted or clip.id in wanted)
        ]
        for clip in clips:
            end = clip.end
            moment = clip.start + seconds
            while moment < end - 0.05:
                current = project.clip_at(moment, track.id)
                if current is None:
                    break
                made += len(project.split({current.id}, moment))
                moment += seconds
    return made


def apply(project: Project, result: Plan) -> list[str]:
    """Run a plan's steps in order; returns one note per step."""
    notes: list[str] = []
    for name, args in result.steps:
        if name == "split_every":
            made = split_every(project, float(args.get("seconds") or 0.0), args.get("clip_ids"))
            notes.append(f"切割 {made} 次")
            continue
        outcome = actions.call_tool(project, name, args)
        notes.append(f"{name}: {outcome}")
    project.sanitize()
    return notes
