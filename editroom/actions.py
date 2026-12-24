"""Editing actions shared by Magic (local planner) and the MCP agent bridge.

Port of Editroom/MCP/MCPTools.swift: every action is a tool an agent can call,
described by a JSON schema, and applying it is one undoable step.
"""

from __future__ import annotations

import copy
import datetime
import os
import tempfile
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from . import analysis as analysis_tools
from . import auto
from . import beats as beat_tools
from . import media
from . import transcripts
from .captions import CaptionError
from .media import MediaError, media_files_in, probe_media
from .model import (
    BLEND_MODES,
    CLIP_AUDIO,
    CLIP_IMAGE,
    CLIP_SOLID,
    CLIP_TEXT,
    CLIP_VIDEO,
    HUE_RANGES,
    TRACK_AUDIO,
    TRACK_VIDEO,
    CaptionBlock,
    ChromaKey,
    Clip,
    ClipBlend,
    ClipMask,
    Equalizer,
    FilmGrain,
    HueSaturation,
    Levels,
    MediaAsset,
    Project,
    TextSpec,
    Transition,
    clamp,
    starter_axis,
    starter_zoom,
)


class ToolError(ValueError):
    """A tool call the project cannot honour (bad id, impossible value)."""


@dataclass
class Tool:
    name: str
    description: str
    schema: dict
    run: Callable[[Project, dict], dict]
    write: bool = True

    def spec(self) -> dict:
        return {"name": self.name, "description": self.description, "inputSchema": self.schema}


def _schema(properties: dict, required: list[str] | None = None) -> dict:
    return {
        "type": "object",
        "properties": properties,
        "required": required or [],
        "additionalProperties": False,
    }


NUMBER = {"type": "number"}
STRING = {"type": "string"}
BOOLEAN = {"type": "boolean"}
IDS = {"type": "array", "items": {"type": "string"}}


def _clip(project: Project, args: dict) -> Clip:
    clip_id = str(args.get("clip_id") or "")
    clip = project.clip(clip_id)
    if clip is None:
        raise ToolError(f"找不到片段 {clip_id or '（缺少 clip_id）'}")
    return clip


def _asset(project: Project, args: dict):
    asset_id = str(args.get("asset_id") or "")
    asset = project.asset(asset_id)
    if asset is None:
        raise ToolError(f"找不到素材 {asset_id or '（缺少 asset_id）'}")
    return asset


def _target_track(project: Project, args: dict, video: bool = True):
    track_id = args.get("track_id")
    if track_id:
        track = project.track(str(track_id))
        if track is None:
            raise ToolError(f"找不到轨道 {track_id}")
        return track
    pool = project.video_tracks() if video else project.audio_tracks()
    if not pool and video:
        return project.add_track("video")
    if not pool:
        return project.add_track("audio")
    return pool[0]


def _grade_summary(clip: Clip) -> dict:
    grade = clip.grade
    if grade.is_neutral:
        return {}
    return {
        "exposure": grade.exposure,
        "contrast": grade.contrast,
        "saturation": grade.saturation,
        "temperature": grade.temperature,
        "tint": grade.tint,
        "shadows": grade.shadows,
        "highlights": grade.highlights,
        "lut": grade.lut_path,
    }


def clip_summary(project: Project, clip: Clip) -> dict:
    asset = project.asset(clip.asset_id)
    track = project.track(clip.track_id)
    data = {
        "id": clip.id,
        "kind": clip.kind,
        "track": track.name if track else clip.track_id,
        "start": round(clip.start, 3),
        "duration": round(clip.duration, 3),
        "source_start": round(clip.source_start, 3),
        "speed": clip.speed,
        "label": (asset.name if asset else clip.text.text) if clip.kind == CLIP_TEXT else (
            asset.name if asset else clip.kind
        ),
    }
    if clip.ramp is not None:
        data["ramp"] = {
            "start_speed": clip.ramp.start_speed,
            "end_speed": clip.ramp.end_speed,
        }
    if clip.reversed:
        data["reversed"] = True
    if clip.freeze:
        data["freeze"] = True
    if clip.transition_in is not None:
        data["transition"] = {"kind": clip.transition_in.kind, "duration": clip.transition_in.duration}
    grade = _grade_summary(clip)
    if grade:
        data["grade"] = grade
    if clip.transform.animated or not clip.transform.is_identity:
        data["transform"] = {
            "scale": clip.transform.scale,
            "x": clip.transform.x,
            "y": clip.transform.y,
            "zoom_move": clip.transform.zoom_move.mode if clip.transform.zoom_move else None,
            "pan_move": clip.transform.x_move.mode if clip.transform.x_move else None,
        }
    if abs(clip.gain_db) > 0.01 or clip.muted or clip.enhance != "off":
        data["audio"] = {"gain_db": clip.gain_db, "muted": clip.muted, "enhance": clip.enhance}
    if clip.kind == CLIP_SOLID:
        data["color"] = clip.color
    effects = _effects_summary(clip)
    if effects:
        data["effects"] = effects
    return data


# -- read tools ------------------------------------------------------------
def _get_project(project: Project, args: dict) -> dict:
    tracks = []
    for track in project.tracks:
        tracks.append(
            {
                "id": track.id,
                "name": track.name,
                "kind": track.kind,
                "hidden": track.hidden,
                "muted": track.muted,
                "solo": track.solo,
                "gain_db": track.gain_db,
                "clips": [clip_summary(project, clip) for clip in project.clips_on(track.id)],
            }
        )
    return {
        "name": project.name,
        "canvas": {
            "width": project.width,
            "height": project.height,
            "fps": project.fps,
            "hdr": bool(project.hdr),
        },
        "duration": round(project.duration, 3),
        "tracks": tracks,
        "markers": [round(marker, 3) for marker in project.markers],
        "in": project.in_point,
        "out": project.out_point,
        "captions": len(project.captions),
        "assets": [
            {
                "id": asset.id,
                "name": asset.name,
                "duration": round(asset.duration, 3),
                "size": f"{asset.width}x{asset.height}",
                "has_audio": asset.has_audio,
            }
            for asset in project.assets
        ],
    }


def _list_media(project: Project, args: dict) -> dict:
    assets = []
    for item in _get_project(project, {})["assets"]:
        note = media.media_note(item["id"])
        if note:
            item = {**item, "notes": note}
        assets.append(item)
    return {"assets": assets}


def _find_moments(project: Project, args: dict) -> dict:
    """Clips a moment belongs to — the agent's own cursor can land anywhere."""
    time = float(args.get("time") or 0.0)
    found = [clip_summary(project, clip) for clip in project.clips if clip.start <= time < clip.end]
    return {"time": time, "clips": found}


# -- write tools -----------------------------------------------------------
def _add_clip(project: Project, args: dict) -> dict:
    asset = _asset(project, args)
    track = _target_track(project, args, video=asset.kind != CLIP_AUDIO)
    start = max(0.0, float(args.get("start") if args.get("start") is not None else project.duration))
    duration = float(args.get("duration") or min(asset.duration, max(1.0, project.duration or 5.0)))
    source_start = max(0.0, float(args.get("source_start") or 0.0))
    duration = min(duration, max(0.2, asset.duration - source_start))
    clip = Clip(
        asset_id=asset.id,
        start=start,
        duration=duration,
        source_start=source_start,
        kind=CLIP_AUDIO if asset.kind == CLIP_AUDIO else asset.kind,
        track_id=track.id,
    )
    project.clips.append(clip)
    project.sanitize()
    return {"clip_id": clip.id, "track": track.name, "start": clip.start, "duration": clip.duration}


def _move_clip(project: Project, args: dict) -> dict:
    clip = _clip(project, args)
    start = float(args.get("start") if args.get("start") is not None else clip.start)
    project.move(clip.id, start, args.get("track_id"))
    return {"clip_id": clip.id, "start": clip.start, "track": clip.track_id}


def _trim_clip(project: Project, args: dict) -> dict:
    clip = _clip(project, args)
    if args.get("start") is not None:
        clip.trim_head(max(0.0, float(args["start"])))
    if args.get("source_start") is not None:
        clip.source_start = max(0.0, float(args["source_start"]))
    if args.get("duration") is not None:
        clip.trim_tail(clip.start + max(0.02, float(args["duration"])))
    project.sanitize()
    return {"clip_id": clip.id, "start": clip.start, "duration": clip.duration}


def _split_clip(project: Project, args: dict) -> dict:
    clip = _clip(project, args)
    at = float(args.get("at") if args.get("at") is not None else project.duration / 2)
    created = project.split({clip.id}, at)
    return {"created": sorted(created)}


def _delete_clips(project: Project, args: dict) -> dict:
    ids = {str(value) for value in (args.get("clip_ids") or [])}
    if not ids:
        raise ToolError("clip_ids 不能为空")
    known = {clip.id for clip in project.clips if clip.id in ids}
    if not known:
        raise ToolError("没有匹配的片段")
    project.remove(known, ripple=bool(args.get("ripple", True)))
    return {"removed": len(known)}


def _set_speed(project: Project, args: dict) -> dict:
    clip = _clip(project, args)
    project.set_speed(clip.id, float(args.get("speed") or 1.0))
    return {"clip_id": clip.id, "speed": clip.speed, "duration": clip.duration}


def _set_speed_ramp(project: Project, args: dict) -> dict:
    clip = _clip(project, args)
    project.set_ramp(
        clip.id,
        float(args.get("start_speed") or 0.5),
        float(args.get("end_speed") or 2.0),
    )
    return {"clip_id": clip.id, "duration": clip.duration}


def _set_grade(project: Project, args: dict) -> dict:
    clip = _clip(project, args)
    grade = clip.grade
    for key in ("exposure", "contrast", "saturation", "temperature", "tint", "shadows", "highlights"):
        if args.get(key) is not None:
            setattr(grade, key, float(args[key]))
    if args.get("lut_path") is not None:
        grade.lut_path = str(args["lut_path"]) or None
    if args.get("reset"):
        clip.grade = type(grade)()
    project.sanitize()
    return {"clip_id": clip.id, "grade": _grade_summary(clip)}


def _set_transform(project: Project, args: dict) -> dict:
    clip = _clip(project, args)
    transform = clip.transform
    if args.get("scale") is not None:
        transform.scale = float(args["scale"])
    if args.get("x") is not None:
        transform.x = float(args["x"])
    if args.get("y") is not None:
        transform.y = float(args["y"])
    if args.get("zoom_move") is not None:
        mode = str(args["zoom_move"])
        transform.zoom_move = starter_zoom(mode, clip.duration) if mode in ("in", "out", "inOut") else None
    if args.get("pan_move") is not None:
        mode = str(args["pan_move"])
        transform.x_move = starter_axis(mode, 0.0, clip.duration) if mode in ("in", "out", "inOut") else None
    project.sanitize()
    return {"clip_id": clip.id, "transform": clip_summary(project, clip).get("transform", {})}


def _set_audio(project: Project, args: dict) -> dict:
    clip = _clip(project, args)
    if args.get("gain_db") is not None:
        clip.gain_db = float(args["gain_db"])
    if args.get("muted") is not None:
        clip.muted = bool(args["muted"])
    if args.get("enhance") is not None:
        clip.enhance = str(args["enhance"])
    if args.get("fade_in") is not None:
        clip.fade_in = max(0.0, float(args["fade_in"]))
    if args.get("fade_out") is not None:
        clip.fade_out = max(0.0, float(args["fade_out"]))
    project.sanitize()
    return {"clip_id": clip.id, "audio": clip_summary(project, clip).get("audio", {})}


def _set_transition(project: Project, args: dict) -> dict:
    clip = _clip(project, args)
    kind = str(args.get("kind") or "dissolve")
    duration = float(args.get("duration") or 0.5)
    project.set_transition(clip.id, kind, duration)
    return {
        "clip_id": clip.id,
        "transition": clip.transition_in.kind if clip.transition_in else None,
        "duration": clip.transition_in.duration if clip.transition_in else 0.0,
    }


def _add_text(project: Project, args: dict) -> dict:
    text = str(args.get("text") or "").strip()
    if not text:
        raise ToolError("text 不能为空")
    track = _target_track(project, args, video=True)
    start = max(0.0, float(args.get("start") or 0.0))
    duration = max(0.2, float(args.get("duration") or 2.0))
    clip = Clip(
        kind=CLIP_TEXT,
        start=start,
        duration=duration,
        track_id=track.id,
        text=TextSpec(
            text=text,
            size=float(args.get("size") or 0.07),
            color=str(args.get("color") or "#FFFFFF"),
            x=float(args.get("x") if args.get("x") is not None else 0.5),
            y=float(args.get("y") if args.get("y") is not None else 0.84),
            box=bool(args.get("box")),
        ),
    )
    project.clips.append(clip)
    project.sanitize()
    return {"clip_id": clip.id, "start": clip.start, "duration": clip.duration}


def _add_marker(project: Project, args: dict) -> dict:
    time = max(0.0, float(args.get("time") or 0.0))
    project.markers = sorted(set(project.markers) | {time})
    return {"markers": project.markers}


def _set_range(project: Project, args: dict) -> dict:
    start = float(args.get("start") or 0.0)
    end = float(args.get("end") or 0.0)
    if end <= start:
        raise ToolError("end 必须大于 start")
    project.in_point = max(0.0, start)
    project.out_point = end
    return {"in": project.in_point, "out": project.out_point}


def _add_captions(project: Project, args: dict) -> dict:
    cues = args.get("cues") or []
    if not cues:
        raise ToolError("cues 不能为空")
    blocks = []
    for cue in cues:
        text = str(cue.get("text") or "").strip()
        if not text:
            continue
        blocks.append(
            CaptionBlock(
                start=float(cue.get("start") or 0.0),
                end=float(cue.get("end") or 0.0),
                text=text,
            )
        )
    project.set_captions(blocks)
    return {"captions": len(project.captions)}


def _cut_to_beats(project: Project, args: dict) -> dict:
    clip = _clip(project, args) if args.get("clip_id") else None
    if clip is None:
        candidates = [item for item in project.clips if item.kind == CLIP_AUDIO]
        clip = candidates[0] if candidates else (project.clips[0] if project.clips else None)
    if clip is None:
        raise ToolError("时间线上没有可分析的音乐片段")
    moments = beat_tools.beats_of_clip(project, clip)
    if not moments:
        raise ToolError("没有检测到明显节拍")
    made = beat_tools.cut_to_beat(project, moments, limit=clip.end)
    return {"beats": len(moments), "cuts": made}


def _set_canvas(project: Project, args: dict) -> dict:
    width = int(args.get("width") or project.width)
    height = int(args.get("height") or project.height)
    if width < 2 or height < 2:
        raise ToolError("画布尺寸无效")
    project.width = width
    project.height = height
    return {"canvas": {"width": width, "height": height}}


def _duplicate_clip(project: Project, args: dict) -> dict:
    clip = _clip(project, args)
    clone = copy.deepcopy(clip)
    clone.id = Clip.__dataclass_fields__["id"].default_factory()
    clone.start = max(0.0, float(args.get("start") or (clip.end + 0.1)))
    project.clips.append(clone)
    project.sanitize()
    return {"clip_id": clone.id, "start": clone.start}


def _detach_audio(project: Project, args: dict) -> dict:
    clip = _clip(project, args)
    linked = project.link_audio(clip)
    return {"clip_id": linked.id, "track": linked.track_id}


# -- the agent tools mac has beyond the editing basics ----------------------
def _frame_time(project: Project, time: float) -> float:
    """Snap a time to the frame grid (port of Project.snapFrame)."""
    fps = max(project.fps, 1.0)
    return round(max(0.0, time) * fps) / fps


def _hex_colour(value, default: str | None = None) -> str:
    text = str(value or "").strip().lstrip("#")
    if len(text) == 3:
        text = "".join(char * 2 for char in text)
    if not text and default is not None:
        return default
    if len(text) != 6 or any(char not in "0123456789abcdefABCDEF" for char in text):
        raise ToolError("颜色用十六进制，例如 #FF4A1C。")
    return "#" + text.upper()


def _effects_summary(clip: Clip) -> dict:
    """What an agent needs to see about a clip's effects (port of clipsJSON)."""
    data: dict = {}
    if clip.mask is not None:
        mask = clip.mask
        data["mask"] = {
            "on": mask.on,
            "x": mask.x,
            "y": mask.y,
            "width": mask.width,
            "height": mask.height,
            "corners": mask.corners,
            "feather": mask.feather,
            "shadow": mask.shadow,
        }
    if clip.green_screen is not None:
        key = clip.green_screen
        data["green_screen"] = {
            "on": key.on,
            "screen": "blue" if key.blue else "green",
            "threshold": key.threshold,
            "feather": key.feather,
        }
    if clip.grain is not None:
        grain = clip.grain
        data["grain"] = {
            "on": grain.on,
            "amount": grain.amount,
            "size": grain.size,
            "roughness": grain.roughness,
            "chroma": grain.chroma,
        }
    if clip.blend is not None:
        blend = clip.blend
        data["blend"] = {"on": blend.on, "mode": blend.mode, "opacity": blend.opacity}
    if clip.hue_saturation is not None and not clip.hue_saturation.is_neutral:
        data["hue_saturation"] = {
            "on": clip.hue_saturation.on,
            "ranges": {
                name: {
                    "hue": shift.hue,
                    "saturation": shift.saturation,
                    "lightness": shift.lightness,
                }
                for name, shift in clip.hue_saturation.shifts.items()
            },
        }
    if clip.levels is not None and not clip.levels.is_neutral:
        levels = clip.levels
        data["levels"] = {
            "on": levels.on,
            "black": levels.black,
            "white": levels.white,
            "midtones": levels.mid_point,
        }
    if clip.eq.is_active:
        data["equalizer"] = {
            "bass": clip.eq.bass,
            "mid": clip.eq.mid,
            "treble": clip.eq.treble,
            "low_cut": clip.eq.highpass,
        }
    return data


def _import_media(project: Project, args: dict) -> dict:
    """Adds files (and whole folders) to the library — nothing goes on the timeline."""
    raw_paths = [str(value).strip() for value in (args.get("paths") or []) if str(value).strip()]
    if not raw_paths:
        raise ToolError("paths 不能为空")
    known = {str(Path(asset.path).resolve()).lower() for asset in project.assets if asset.path}
    added: list[MediaAsset] = []
    folders: list[str] = []
    skipped = 0
    for raw in raw_paths:
        candidate = Path(raw).expanduser()
        if candidate.is_dir():
            resolved = str(candidate.resolve())
            if resolved not in project.media_folders:
                project.media_folders.append(resolved)
            folders.append(resolved)
            files = media_files_in(resolved)
        elif candidate.is_file():
            files = [candidate]
        else:
            skipped += 1
            continue
        for path in files:
            key = str(path.resolve()).lower()
            if key in known:
                continue
            try:
                asset = probe_media(path)
            except (MediaError, OSError):
                skipped += 1
                continue
            known.add(key)
            project.assets.append(asset)
            added.append(asset)
    return {
        "added": [
            {
                "id": asset.id,
                "name": asset.name,
                "kind": asset.kind,
                "duration": round(asset.duration, 3),
            }
            for asset in added
        ],
        "folders": folders,
        "skipped": skipped,
    }


DOWNLOAD_TYPES = {".mp3", ".m4a", ".aac", ".wav", ".aif", ".aiff", ".caf", ".flac"}
DOWNLOAD_MAX_BYTES = 200 * 1024 * 1024
MUSIC_FOLDER = "Downloaded Music"
MIME_TYPES = {
    "audio/mpeg": ".mp3",
    "audio/mp3": ".mp3",
    "audio/mp4": ".m4a",
    "audio/x-m4a": ".m4a",
    "audio/aac": ".m4a",
    "audio/wav": ".wav",
    "audio/x-wav": ".wav",
    "audio/wave": ".wav",
    "audio/aiff": ".aiff",
    "audio/x-aiff": ".aiff",
    "audio/flac": ".flac",
    "audio/x-flac": ".flac",
}


def music_folder() -> Path:
    """下载的音乐放这儿：工程没有固定目录，就放在本机的 Editroom 数据里。"""
    base = os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()
    return Path(base) / "Editroom" / MUSIC_FOLDER


def _clean_name(text: str) -> str:
    bad = set('/\\:?%*|"<>')
    cleaned = "".join(" " if char in bad or ord(char) < 32 else char for char in text)
    return " ".join(cleaned.split())[:80] or "Music"


def _unused(target: Path) -> Path:
    """`name.ext`，被占了就 `name 2.ext`、`name 3.ext`…"""
    if not target.exists():
        return target
    number = 2
    while True:
        candidate = target.with_name(f"{target.stem} {number}{target.suffix}")
        if not candidate.exists():
            return candidate
        number += 1


def _download_suffix(link: str, content_type: str) -> str:
    suffix = Path(urllib.parse.urlparse(link).path).suffix.lower()
    if suffix in DOWNLOAD_TYPES:
        return suffix
    return MIME_TYPES.get(content_type.split(";")[0].strip(), ".mp3")


def _download_media(project: Project, args: dict) -> dict:
    """从 https 直链下载一首音乐放进 Downloaded Music：来源和许可写进 Sources.txt，再入库。"""
    link = str(args.get("url") or "").strip()
    if not link.lower().startswith("https://"):
        raise ToolError("只接受 https 直链（.mp3 / .m4a / .wav 这类音频文件地址，别给网页地址）。")
    request = urllib.request.Request(link, headers={"User-Agent": "Editroom"})
    try:
        with urllib.request.urlopen(request, timeout=120) as response:  # noqa: S310 - 用户给的地址
            header = response.headers.get("Content-Type") if response.headers else ""
            kind = str(header or "").lower()
            if kind.startswith("text/") or "html" in kind or "json" in kind:
                raise ToolError("这个链接是网页而不是音频文件，请给音频文件本身的直链。")
            data = response.read(DOWNLOAD_MAX_BYTES + 1)
    except ToolError:
        raise
    except Exception as exc:  # noqa: BLE001 - 网络层什么都可能抛
        raise ToolError(f"下载失败：{exc}") from exc
    if not data:
        raise ToolError("下载到的是空文件。")
    if len(data) > DOWNLOAD_MAX_BYTES:
        raise ToolError("文件超过 200 MB，不适合当背景音乐。")

    folder = music_folder()
    folder.mkdir(parents=True, exist_ok=True)
    stem = _clean_name(str(args.get("name") or Path(urllib.parse.urlparse(link).path).stem))
    target = _unused(folder / f"{stem}{_download_suffix(link, kind)}")
    try:
        target.write_bytes(data)
        asset = media.probe_audio(target)
    except (MediaError, OSError) as exc:
        target.unlink(missing_ok=True)
        raise ToolError(f"这个文件不是 Editroom 能播放的音频：{exc}") from exc
    if asset.duration < 1.0:
        target.unlink(missing_ok=True)
        raise ToolError("音频不到一秒，像是坏文件。")

    entry = (
        f"{target.name}\n"
        f"  下载于：{datetime.datetime.now().isoformat(timespec='seconds')}\n"
        f"  文件：{link}\n"
        f"  来源页：{str(args.get('page') or '').strip() or '未提供'}\n"
        f"  许可：{str(args.get('licence') or '').strip() or '未提供'}\n\n\n"
    )
    sources = folder / "Sources.txt"
    with open(sources, "a", encoding="utf-8") as handle:
        handle.write(entry)

    project.assets.append(asset)
    return {
        "asset_id": asset.id,
        "name": asset.name,
        "path": str(target),
        "duration": round(asset.duration, 3),
        "sources": str(sources),
    }


def _auto_edit(project: Project, args: dict) -> dict:
    """整库重剪：挑最佳镜头、卡音乐节拍、对亮度，铺成一条完整的时间线。"""
    pace = str(args.get("pace") or "normal").strip()
    if pace not in ("normal", "calm", "fast"):
        raise ToolError("pace 只能是 normal / calm / fast")
    seconds = args.get("seconds")
    shots = args.get("shots")
    recipe = auto.Recipe(
        seconds=float(seconds) if seconds else None,
        pace=pace,
        title=str(args["title"]) if "title" in args else None,
        title_at_end=bool(args.get("title_at_end")),
        shots=int(shots) if shots else None,
        every=bool(args.get("every")),
    )
    result = auto.plan_and_apply(project, recipe)
    if result is None:
        raise ToolError("素材不够：至少需要一个能读取的视频或图片（音乐可有可无）。")
    return result


def _search_media(project: Project, args: dict) -> dict:
    """Finds library items by name or by what a previous look saved about them."""
    shows = str(args.get("shows") or "").strip().lower()
    said = str(args.get("said") or "").strip()
    if not shows and not said:
        raise ToolError("give shows and/or said")
    words = [
        word
        for word in shows.split()
        if word not in ("a", "an", "the", "of", "in", "on", "at", "with")
    ]
    found = []
    for asset in project.assets:
        note = media.media_note(asset.id) or ""
        haystack = f"{asset.name} {note}".lower()
        if words and not all(word in haystack for word in words):
            continue
        hit: dict = {"asset_id": asset.id, "name": asset.name, "kind": asset.kind}
        if note:
            hit["notes"] = note
        found.append(hit)
    result: dict = {"found": found}
    if said:
        result["said"] = []
        result["note"] = "语音检索在 Windows 版还没有实现（mac 用系统语音识别）；先看 notes。"
    return result


def _note_media(project: Project, args: dict) -> dict:
    asset = _asset(project, args)
    notes = str(args.get("notes") or "").strip()
    media.save_note(asset.id, notes)
    return {"asset_id": asset.id, "notes": notes}


def _analyze_media(project: Project, args: dict) -> dict:
    """For pictures: best moments scored for focus, exposure, colour and steadiness.
    For sound: tempo, beats and where bars start. Cached on disk."""
    asset = _asset(project, args)
    info: dict = {
        "asset_id": asset.id,
        "name": asset.name,
        "kind": asset.kind,
        "duration": round(asset.duration, 3),
        "size": f"{asset.width}x{asset.height}",
    }
    if asset.kind == CLIP_AUDIO or not asset.path or asset.width <= 0:
        return _music_analysis(asset, info)
    found = analysis_tools.analyse(
        asset.path, asset.duration, is_image=asset.kind == CLIP_IMAGE
    )
    if found is None:
        raise ToolError(f"读不了 {asset.name} 的画面。")
    samples = found.get("samples") or []
    length = max(0.1, float(args.get("moment_length") or 2.0))
    info.update(
        {
            "duration": round(min(found.get("duration") or asset.duration, asset.duration), 3),
            "best_moments": analysis_tools.moments(found, asset.duration, length),
            "average_brightness": round(
                sum(sample["luma"] for sample in samples) / max(1, len(samples)), 3
            ),
            "has_faces": False,
            "features": analysis_tools.features(found),
            "note": (
                "人脸、物体标签和美学评分在 Windows 版没有对应能力（mac 用 Vision），"
                "所以 has_faces 恒为 false、画面分不含人脸项；features 是按亮度/色彩/运动算出的特征，"
                "不是物体识别。"
            ),
        }
    )
    return info


def _music_analysis(asset, info: dict) -> dict:
    """Tempo, beats and bar starts for anything with sound (port of MusicAnalysis)."""
    beats: list[float] = []
    if asset.has_audio:
        try:
            beats = beat_tools.detect_beats(asset.path, duration=min(asset.duration, 120.0))
        except Exception:  # noqa: BLE001 - analysis is best effort
            beats = []
    if not beats:
        info["bpm"] = None
        info["note"] = f"{asset.name} 里没听到可用的节拍。"
        return info
    gaps = sorted(later - earlier for earlier, later in zip(beats, beats[1:]) if later > earlier)
    period = gaps[len(gaps) // 2] if gaps else 0.0
    info.update(
        {
            "bpm": round(60.0 / period, 1) if period > 0 else None,
            "beat_length": round(period, 3),
            "beat_count": len(beats),
            "first_beat": round(beats[0], 3),
            "bar_starts": [round(moment, 3) for moment in beats[::4][:80]],
        }
    )
    return info


def _get_transcript(project: Project, args: dict) -> dict:
    """What's said in a video or sound file: its sentences, the pauses, and every word."""
    asset = _asset(project, args)
    if asset.kind == CLIP_IMAGE:
        raise ToolError("图片里没有说话。")
    if not asset.has_audio:
        return {"asset_id": asset.id, "status": "no_sound", "note": f"{asset.name} 没有声音。"}
    try:
        heard = transcripts.hear(asset.path, words=bool(args.get("words")))
    except (CaptionError, OSError) as error:
        return {"asset_id": asset.id, "status": "unavailable", "note": str(error)}
    if not heard.get("sentences"):
        return {
            "asset_id": asset.id,
            "status": "empty",
            "note": f"{asset.name} 里没听清任何话。",
            "sentences": [],
            "words": [],
            "pauses": [],
        }
    return {"asset_id": asset.id, "status": "ok", **heard}


def _look_at_media(project: Project, args: dict) -> dict:
    """A grid of frames from one library item, with their times burned in."""
    asset = _asset(project, args)
    if asset.kind == CLIP_AUDIO:
        raise ToolError(f"{asset.name} 只有声音，没有画面。")
    times = [float(value) for value in (args.get("times") or [])][:12]
    if not times:
        count = max(1, min(12, int(args.get("frames") or 6)))
        span = max(asset.duration, 0.1)
        times = [round(span * (index + 0.5) / count, 2) for index in range(count)]
    if asset.kind == CLIP_IMAGE:
        times = [0.0]
    times = [max(0.0, min(moment, max(asset.duration - 0.05, 0.0))) for moment in times]
    target = analysis_tools.look_at(asset.path, times)
    if target is None:
        raise ToolError(f"取不到 {asset.name} 的画面。")
    return {
        "__image__": str(target),
        "__text__": f"{asset.name}：" + "、".join(f"{moment:.1f}s" for moment in times),
    }


def _list_looks(project: Project, args: dict) -> dict:
    return {
        "looks": [],
        "note": "Windows 版没有内置 looks；set_grade 的 lut_path 接收 .cube 文件的绝对路径。",
    }


def _removes(value) -> bool:
    """set_effects' way of taking an effect off: false or {remove: true}."""
    if value is False:
        return True
    return isinstance(value, dict) and value.get("remove") is True


def _sound_targets(project: Project, clip: Clip) -> list[Clip]:
    """The clips that carry this clip's sound: itself, or the audio detached from it."""
    if clip.kind == CLIP_AUDIO:
        return [clip]
    if clip.kind in (CLIP_TEXT, CLIP_SOLID):
        return []
    if clip.link_id:
        linked = project.audio_clip_for(clip)
        if linked is not None:
            return [linked]
    asset = project.asset(clip.asset_id)
    return [clip] if asset is not None and asset.has_audio else []


EQ_PRESETS = {
    "clearer_voice": (-2.0, 1.5, 2.5, True),
    "background_music": (1.0, -4.0, 1.5, False),
    "phone_call": (-12.0, 4.0, -12.0, True),
    "fuller": (3.0, -1.0, -3.0, False),
    "crisper": (-1.0, 1.0, 4.0, False),
    "flat": (0.0, 0.0, 0.0, False),
}


def _blend_mode(name: str) -> str:
    key = str(name).strip()
    for mode in BLEND_MODES:
        if mode.lower() == key.replace("_", "").lower():
            return mode
    raise ToolError("混合模式是 " + "、".join(BLEND_MODES) + "。")


def _set_effects(project: Project, args: dict) -> dict:
    """Hue/saturation, levels, grain, blend, mask, green screen and voice isolation."""
    clip = _clip(project, args)
    if clip.kind == CLIP_TEXT:
        raise ToolError("文字有自己的样式：用 set_title_style。")
    for key in ("voice_isolation", "equalizer"):
        if args.get(key) is None:
            continue
        sounds = _sound_targets(project, clip)
        if not sounds:
            raise ToolError(f"{clip_summary(project, clip)['label']} 没有可处理的声音。")
        for sound in sounds:
            if key == "voice_isolation":
                if _removes(args[key]):
                    sound.enhance = "off"
                    continue
                option = args[key] if isinstance(args[key], dict) else {}
                if option.get("on") is False:
                    sound.enhance = "off"
                    continue
                amount = float(option.get("amount", 100))
                sound.enhance = "off" if amount <= 0 else ("voice" if amount >= 50 else "denoise")
                continue
            if _removes(args[key]):
                sound.eq = Equalizer()
                continue
            option = args[key] if isinstance(args[key], dict) else {}
            equalizer = sound.eq
            preset = option.get("preset")
            if preset is not None:
                values = EQ_PRESETS.get(str(preset))
                if values is None:
                    raise ToolError("preset 是 " + "、".join(EQ_PRESETS) + "。")
                equalizer = Equalizer(
                    bass=values[0],
                    mid=values[1],
                    treble=values[2],
                    highpass=80.0 if values[3] else 0.0,
                )
            if option.get("bass") is not None:
                equalizer.bass = float(option["bass"])
            if option.get("mid") is not None:
                equalizer.mid = float(option["mid"])
            if option.get("treble") is not None:
                equalizer.treble = float(option["treble"])
            if option.get("low_cut") is not None:
                equalizer.highpass = 80.0 if option["low_cut"] else 0.0
            sound.eq = equalizer
    if clip.kind == CLIP_AUDIO:
        if args.get("voice_isolation") is None and args.get("equalizer") is None:
            raise ToolError("声音只能加 voice_isolation 和 equalizer。")
        project.sanitize()
        return {"clip_id": clip.id, "effects": _effects_summary(clip)}
    if not clip.takes_layer_effects:
        raise ToolError("这个片段没有画面。")
    # Mask, green screen, grain and blend are for pictures.
    if _removes(args.get("blend")):
        clip.blend = None
    elif args.get("blend") is not None:
        option = args["blend"] if isinstance(args["blend"], dict) else {}
        blend = clip.blend or ClipBlend()
        blend.on = bool(option.get("on", True))
        if option.get("mode") is not None:
            blend.mode = _blend_mode(option["mode"])
        if option.get("opacity") is not None:
            blend.opacity = float(option["opacity"])
        clip.blend = blend
    if args.get("grain") is None:
        pass
    elif _removes(args["grain"]):
        clip.grain = None
    else:
        option = args["grain"] if isinstance(args["grain"], dict) else {}
        grain = clip.grain or FilmGrain()
        grain.on = bool(option.get("on", True))
        for key in ("amount", "size", "roughness", "chroma"):
            if option.get(key) is not None:
                setattr(grain, key, float(option[key]))
        clip.grain = grain
    if args.get("mask") is None:
        pass
    elif _removes(args["mask"]):
        clip.mask = None
    else:
        option = args["mask"] if isinstance(args["mask"], dict) else {}
        mask = clip.mask or ClipMask()
        mask.on = bool(option.get("on", True))
        for key in ("x", "y", "width", "height", "feather", "corners", "shadow"):
            if option.get(key) is not None:
                setattr(mask, key, float(option[key]))
        clip.mask = mask
    if args.get("green_screen") is None:
        pass
    elif _removes(args["green_screen"]):
        clip.green_screen = None
    else:
        if clip.kind == CLIP_SOLID:
            raise ToolError("色块没有可抠的绿幕。")
        option = args["green_screen"] if isinstance(args["green_screen"], dict) else {}
        key = clip.green_screen or ChromaKey()
        key.on = bool(option.get("on", True))
        if option.get("screen") is not None:
            key.blue = str(option["screen"]).lower() == "blue"
        if option.get("threshold") is not None:
            key.threshold = float(option["threshold"])
        if option.get("feather") is not None:
            key.feather = float(option["feather"])
        clip.green_screen = key
    footage = clip.kind in (CLIP_VIDEO, CLIP_IMAGE)
    if args.get("hue_saturation") is None:
        pass
    elif _removes(args["hue_saturation"]):
        clip.hue_saturation = None
    else:
        if not footage:
            raise ToolError("色相/饱和度只对视频和图片有效。")
        option = args["hue_saturation"] if isinstance(args["hue_saturation"], dict) else {}
        hue_sat = clip.hue_saturation or HueSaturation()
        hue_sat.on = bool(option.get("on", True))
        name = str(option.get("range") or "master").lower()
        if name not in HUE_RANGES:
            raise ToolError("range 是 " + "、".join(HUE_RANGES) + "。")
        shift = hue_sat.shift(name)
        for key in ("hue", "saturation", "lightness"):
            if option.get(key) is not None:
                setattr(shift, key, float(option[key]))
        hue_sat.set_shift(name, shift)
        clip.hue_saturation = hue_sat
    if args.get("levels") is None:
        pass
    elif _removes(args["levels"]):
        clip.levels = None
    else:
        if not footage:
            raise ToolError("色阶只对视频和图片有效。")
        option = args["levels"] if isinstance(args["levels"], dict) else {}
        levels = clip.levels or Levels()
        levels.on = bool(option.get("on", True))
        if option.get("black") is not None:
            levels.black = float(option["black"])
        if option.get("white") is not None:
            levels.white = float(option["white"])
        if option.get("midtones") is not None:
            levels.midtones = levels.midtones_at(float(option["midtones"]))
        clip.levels = levels
    project.sanitize()
    return {"clip_id": clip.id, "effects": _effects_summary(clip)}


def _set_title_style(project: Project, args: dict) -> dict:
    """A title's words and look (the fields this port draws: no font/outline/shadow)."""
    raw = [str(value) for value in (args.get("clip_ids") or [])] or [
        str(args.get("clip_id") or "")
    ]
    raw = [value for value in raw if value]
    if not raw:
        raise ToolError("需要 clip_id 或 clip_ids（见 get_project）。")
    for key in ("font", "outline", "outline_color", "outline_width", "shadow", "shadow_color",
                "shadow_opacity", "shadow_blur", "shadow_distance", "shadow_angle", "tracking"):
        if args.get(key) is not None:
            raise ToolError("Windows 版文字只有内容、字号、颜色、位置、加粗和背景框。")
    clips = []
    for clip_id in raw:
        clip = project.clip(clip_id)
        if clip is None:
            raise ToolError(f"找不到片段 {clip_id}")
        if clip.kind != CLIP_TEXT:
            raise ToolError("这个片段不是文字。")
        clips.append(clip)
    if not any(
        args.get(key) is not None
        for key in ("text", "size", "color", "x", "y", "bold", "box")
    ):
        raise ToolError("至少给 text、size、color、x、y、bold、box 之一。")
    for clip in clips:
        if args.get("text") is not None:
            clip.text.text = str(args["text"])
        if args.get("size") is not None:
            clip.text.size = float(args["size"]) / 1080.0
        if args.get("color") is not None:
            clip.text.color = _hex_colour(args["color"])
        if args.get("x") is not None:
            clip.text.x = float(args["x"])
        if args.get("y") is not None:
            clip.text.y = float(args["y"])
        if args.get("bold") is not None:
            clip.text.bold = bool(args["bold"])
        if args.get("box") is not None:
            clip.text.box = bool(args["box"])
    project.sanitize()
    return {"clips": [clip_summary(project, clip) for clip in clips]}


def _freeze_frame(project: Project, args: dict) -> dict:
    clip = _clip(project, args)
    if clip.kind != CLIP_VIDEO or clip.freeze:
        raise ToolError("冻结帧只能从视频片段做。")
    at = _frame_time(project, float(args.get("at") or (clip.start + clip.duration / 2)))
    if not (clip.start < at < clip.end):
        raise ToolError(f"at 要在片段内（{clip.start:.3f}…{clip.end:.3f}）。")
    hold = max(1.0 / max(project.fps, 1.0), float(args.get("seconds") or 2.0))
    source = clip.source_time(at)
    asset = project.asset(clip.asset_id)
    if clip.reversed and asset is not None:
        source = max(0.0, asset.duration - source - 0.001)
    group = {clip.id}
    if clip.link_id:
        group |= {other.id for other in project.clips if other.link_id == clip.link_id}
    project.split(group, at)
    tracks = {item.track_id for item in project.clips if item.id in group}
    for other in project.clips:
        if other.track_id in tracks and other.start >= at - 0.0001:
            other.start += hold
    frozen = Clip(
        asset_id=clip.asset_id,
        start=at,
        duration=hold,
        source_start=source,
        kind=CLIP_VIDEO,
        track_id=clip.track_id,
    )
    frozen.freeze = True
    frozen.grade = copy.deepcopy(clip.grade)
    frozen.transform = copy.deepcopy(clip.transform)
    project.clips.append(frozen)
    project.sanitize()
    return clip_summary(project, frozen)


def _reverse_clip(project: Project, args: dict) -> dict:
    clip = _clip(project, args)
    if clip.kind not in (CLIP_VIDEO, CLIP_AUDIO) or clip.freeze:
        raise ToolError("只有视频和声音可以倒放。")
    track = project.track(clip.track_id)
    if track is not None and track.locked:
        raise ToolError(f"轨道 {track.name} 已锁定。")
    group = [clip]
    if clip.link_id:
        group += [
            other
            for other in project.clips
            if other.link_id == clip.link_id and other.id != clip.id
        ]
    backwards = not clip.reversed
    for item in group:
        if item.freeze or item.kind in (CLIP_TEXT, CLIP_SOLID):
            continue
        asset = project.asset(item.asset_id)
        if asset is None:
            continue
        item.source_start = max(0.0, asset.duration - (item.source_start + item.source_length))
        item.reversed = backwards
    project.sanitize()
    return {"clips": [clip_summary(project, item) for item in group]}


def _add_track(project: Project, args: dict) -> dict:
    kind = str(args.get("kind") or TRACK_VIDEO)
    if kind not in (TRACK_VIDEO, TRACK_AUDIO):
        raise ToolError("kind 是 video 或 audio。")
    track = project.add_track(kind)
    return {"track_id": track.id, "track": track.name, "kind": track.kind}


def _find_track(project: Project, value: str):
    track = project.track(value)
    if track is not None:
        return track
    label = value.strip().upper()
    pool = project.video_tracks() if label.startswith("V") else project.audio_tracks()
    for track in project.tracks:
        if track.name.strip().upper() == label:
            return track
    if len(label) > 1 and label[0] in ("V", "A") and label[1:].isdigit():
        index = int(label[1:]) - 1
        if 0 <= index < len(pool):
            return pool[index]
    raise ToolError(f"没有 {value} 这条轨道。")


def _set_track(project: Project, args: dict) -> dict:
    name = str(args.get("track") or "").strip()
    if not name:
        raise ToolError("track 不能为空（V1、A1…）。")
    track = _find_track(project, name)
    fields = ("label", "hidden", "muted", "solo", "locked", "gain_db")
    if not any(args.get(key) is not None for key in fields):
        raise ToolError("至少给 label、hidden、muted、solo、locked、gain_db 之一。")
    if args.get("label") is not None:
        track.name = str(args["label"])
    for key in ("hidden", "muted", "solo", "locked"):
        if args.get(key) is not None:
            setattr(track, key, bool(args[key]))
    if args.get("gain_db") is not None:
        track.gain_db = clamp(float(args["gain_db"]), -60.0, 12.0)
    return {
        "track": track.name or name,
        "kind": track.kind,
        "hidden": track.hidden,
        "muted": track.muted,
        "solo": track.solo,
        "locked": track.locked,
        "gain_db": track.gain_db,
    }


def _add_solid(project: Project, args: dict) -> dict:
    colour = _hex_colour(args.get("color"), "#000000")
    start = _frame_time(project, float(args.get("start") or 0.0))
    duration = max(1.0 / max(project.fps, 1.0), float(args.get("duration") or 3.0))
    if args.get("track"):
        track = _target_track(project, args, video=True)
    else:
        track = next(
            (
                candidate
                for candidate in project.video_tracks()
                if not candidate.locked
                and not any(
                    clip.track_id == candidate.id
                    and clip.start < start + duration
                    and clip.end > start
                    for clip in project.clips
                )
            ),
            None,
        )
        if track is None:
            track = project.add_track(TRACK_VIDEO)
    clip = Clip(
        kind=CLIP_SOLID,
        start=start,
        duration=duration,
        track_id=track.id,
        color=colour,
    )
    project.clips.append(clip)
    project.sanitize()
    return clip_summary(project, clip)


def _set_solid_color(project: Project, args: dict) -> dict:
    clip = _clip(project, args)
    if clip.kind != CLIP_SOLID:
        raise ToolError("这个片段不是色块。")
    clip.color = _hex_colour(args.get("color"))
    return {"clip_id": clip.id, "color": clip.color}


def _delete_markers(project: Project, args: dict) -> dict:
    if args.get("all"):
        project.markers = []
        return {"markers": 0}
    times = [float(value) for value in (args.get("times") or [])]
    if not times:
        raise ToolError("给 times（标记所在的时间），或 all: true。")
    tolerance = 0.5 / max(project.fps, 1.0)
    kept = [
        marker
        for marker in project.markers
        if not any(abs(marker - time) <= tolerance for time in times)
    ]
    removed = len(project.markers) - len(kept)
    project.markers = kept
    return {"removed": removed, "markers": len(kept)}


def _remove_range(project: Project, args: dict) -> dict:
    start = float(args.get("start") or 0.0)
    end = float(args.get("end") or 0.0)
    if end <= start:
        raise ToolError("end 必须大于 start")
    tracks = None
    if args.get("tracks"):
        tracks = {_find_track(project, str(value)).id for value in args["tracks"]}
    before = len(project.clips)
    project.remove_range(start, end, tracks)
    for marker in list(project.markers):
        if start <= marker < end:
            project.markers.remove(marker)
    return {
        "removed": before - len(project.clips),
        "duration": round(project.duration, 3),
    }


TOOLS: dict[str, Tool] = {
    tool.name: tool
    for tool in (
        Tool("get_project", "读取整个工程：画布、轨道、片段、标记、字幕与素材。", _schema({}), _get_project, False),
        Tool("list_media", "列出素材库里的素材。", _schema({}), _list_media, False),
        Tool(
            "find_moments",
            "查找某个时间点上的片段（agent 自己的光标）。",
            _schema({"time": NUMBER}, ["time"]),
            _find_moments,
            False,
        ),
        Tool(
            "add_clip",
            "把素材放到时间线上。",
            _schema(
                {
                    "asset_id": STRING,
                    "track_id": STRING,
                    "start": NUMBER,
                    "duration": NUMBER,
                    "source_start": NUMBER,
                },
                ["asset_id"],
            ),
            _add_clip,
        ),
        Tool(
            "move_clip",
            "移动片段到新的时间/轨道。",
            _schema({"clip_id": STRING, "start": NUMBER, "track_id": STRING}, ["clip_id"]),
            _move_clip,
        ),
        Tool(
            "trim_clip",
            "裁剪片段：改起点、改源入点或改时长。",
            _schema(
                {"clip_id": STRING, "start": NUMBER, "duration": NUMBER, "source_start": NUMBER},
                ["clip_id"],
            ),
            _trim_clip,
        ),
        Tool(
            "split_clip",
            "在某个时间点分割片段。",
            _schema({"clip_id": STRING, "at": NUMBER}, ["clip_id", "at"]),
            _split_clip,
        ),
        Tool(
            "delete_clips",
            "删除片段，ripple 为真时自动合上空隙。",
            _schema({"clip_ids": IDS, "ripple": BOOLEAN}, ["clip_ids"]),
            _delete_clips,
        ),
        Tool(
            "set_speed",
            "设置片段的整体速度（0.05–10 倍）。",
            _schema({"clip_id": STRING, "speed": NUMBER}, ["clip_id", "speed"]),
            _set_speed,
        ),
        Tool(
            "set_speed_ramp",
            "给片段加变速曲线：开头缓入 start_speed、结尾缓出 end_speed。",
            _schema({"clip_id": STRING, "start_speed": NUMBER, "end_speed": NUMBER}, ["clip_id"]),
            _set_speed_ramp,
        ),
        Tool(
            "set_grade",
            "调色：曝光、对比度、饱和度、色温、色调、阴影、高光、LUT。",
            _schema(
                {
                    "clip_id": STRING,
                    "exposure": NUMBER,
                    "contrast": NUMBER,
                    "saturation": NUMBER,
                    "temperature": NUMBER,
                    "tint": NUMBER,
                    "shadows": NUMBER,
                    "highlights": NUMBER,
                    "lut_path": STRING,
                    "reset": BOOLEAN,
                },
                ["clip_id"],
            ),
            _set_grade,
        ),
        Tool(
            "set_transform",
            "画面变换：缩放、位移，以及推近/拉远/往返的镜头运动。",
            _schema(
                {
                    "clip_id": STRING,
                    "scale": NUMBER,
                    "x": NUMBER,
                    "y": NUMBER,
                    "zoom_move": STRING,
                    "pan_move": STRING,
                },
                ["clip_id"],
            ),
            _set_transform,
        ),
        Tool(
            "set_audio",
            "音频：增益、静音、淡入淡出、降噪或人声隔离。",
            _schema(
                {
                    "clip_id": STRING,
                    "gain_db": NUMBER,
                    "muted": BOOLEAN,
                    "enhance": STRING,
                    "fade_in": NUMBER,
                    "fade_out": NUMBER,
                },
                ["clip_id"],
            ),
            _set_audio,
        ),
        Tool(
            "set_transition",
            "给片段的片头加转场：dissolve / dipToBlack / wipe。",
            _schema({"clip_id": STRING, "kind": STRING, "duration": NUMBER}, ["clip_id"]),
            _set_transition,
        ),
        Tool(
            "add_text",
            "添加文字片段。",
            _schema(
                {
                    "text": STRING,
                    "start": NUMBER,
                    "duration": NUMBER,
                    "track_id": STRING,
                    "size": NUMBER,
                    "color": STRING,
                    "x": NUMBER,
                    "y": NUMBER,
                    "box": BOOLEAN,
                },
                ["text"],
            ),
            _add_text,
        ),
        Tool("add_marker", "在时间线上添加标记。", _schema({"time": NUMBER}, ["time"]), _add_marker),
        Tool(
            "set_range",
            "设置入点与出点（只导出这一段）。",
            _schema({"start": NUMBER, "end": NUMBER}, ["start", "end"]),
            _set_range,
        ),
        Tool(
            "add_captions",
            "整组替换字幕：cues 为 [{start, end, text}]。",
            _schema({"cues": {"type": "array", "items": {"type": "object"}}}, ["cues"]),
            _add_captions,
        ),
        Tool(
            "cut_to_beats",
            "按音乐节拍自动切割视频片段。",
            _schema({"clip_id": STRING}),
            _cut_to_beats,
        ),
        Tool(
            "auto_edit",
            "自动成片：从素材库挑最佳镜头，有歌就卡在节拍上、收在小节线上，再把整库重剪成一条时间线（一次可撤销）。",
            _schema(
                {
                    "seconds": NUMBER,
                    "pace": STRING,
                    "title": STRING,
                    "title_at_end": BOOLEAN,
                    "shots": NUMBER,
                    "every": BOOLEAN,
                }
            ),
            _auto_edit,
        ),
        Tool(
            "set_canvas",
            "改变画布尺寸（例如竖屏 1080x1920）。",
            _schema({"width": NUMBER, "height": NUMBER}),
            _set_canvas,
        ),
        Tool(
            "duplicate_clip",
            "复制片段，默认紧接在原片段之后。",
            _schema({"clip_id": STRING, "start": NUMBER}, ["clip_id"]),
            _duplicate_clip,
        ),
        Tool(
            "detach_audio",
            "把片段的声音分离到音频轨并保持同步。",
            _schema({"clip_id": STRING}, ["clip_id"]),
            _detach_audio,
        ),
        Tool(
            "import_media",
            "把文件或整个文件夹加入素材库（不会放到时间线上）；文件夹会被记住。",
            _schema({"paths": {"type": "array", "items": {"type": "string"}}}, ["paths"]),
            _import_media,
        ),
        Tool(
            "download_media",
            "从 https 直链下载一首音乐或音效到「Downloaded Music」，把来源和许可写进 Sources.txt，并放进素材库，可直接 add_clip。只用于可免费使用的音乐。",
            _schema({"url": STRING, "name": STRING, "page": STRING, "licence": STRING}, ["url"]),
            _download_media,
        ),
        Tool(
            "search_media",
            "在素材库里按文件名或之前记下的笔记查找素材。",
            _schema({"shows": STRING, "said": STRING}),
            _search_media,
            False,
        ),
        Tool(
            "note_media",
            "记下你在素材里看到了什么（带时间），供以后剪辑使用；list_media 会带出 notes。",
            _schema({"asset_id": STRING, "notes": STRING}, ["asset_id", "notes"]),
            _note_media,
        ),
        Tool(
            "analyze_media",
            "分析素材：视频/图片给最佳片段（按清晰度、曝光、色彩、稳定度打分）；声音给速度、节拍和小节。",
            _schema({"asset_id": STRING, "moment_length": NUMBER}, ["asset_id"]),
            _analyze_media,
            False,
        ),
        Tool(
            "get_transcript",
            "听出视频或声音里说了什么：句子和句间停顿的时间；words: true 时还给出每个词的时间。",
            _schema({"asset_id": STRING, "words": BOOLEAN}, ["asset_id"]),
            _get_transcript,
            False,
        ),
        Tool(
            "look_at_media",
            "看一眼素材：一张图，或视频里若干帧排成网格，每帧标着它在文件里的时间。",
            _schema(
                {
                    "asset_id": STRING,
                    "frames": NUMBER,
                    "times": {"type": "array", "items": {"type": "number"}},
                },
                ["asset_id"],
            ),
            _look_at_media,
            False,
        ),
        Tool("list_looks", "set_grade 可用的内置 looks。", _schema({}), _list_looks, False),
        Tool(
            "set_effects",
            "效果：色相/饱和度、色阶、颗粒、混合模式、蒙版、绿幕，以及声音的人声分离和均衡器。",
            _schema(
                {
                    "clip_id": STRING,
                    "hue_saturation": {"type": "object"},
                    "levels": {"type": "object"},
                    "mask": {"type": "object"},
                    "blend": {"type": "object"},
                    "grain": {"type": "object"},
                    "green_screen": {"type": "object"},
                    "voice_isolation": {"type": "object"},
                    "equalizer": {"type": "object"},
                },
                ["clip_id"],
            ),
            _set_effects,
        ),
        Tool(
            "set_title_style",
            "文字片段的内容与样式（一次可以改多个文字片段）。",
            _schema(
                {
                    "clip_id": STRING,
                    "clip_ids": IDS,
                    "text": STRING,
                    "size": NUMBER,
                    "color": STRING,
                    "x": NUMBER,
                    "y": NUMBER,
                    "bold": BOOLEAN,
                    "box": BOOLEAN,
                }
            ),
            _set_title_style,
        ),
        Tool(
            "freeze_frame",
            "冻结视频片段在某一点的一帧：在这一刀切开，插入定帧，后面的内容顺延。",
            _schema({"clip_id": STRING, "at": NUMBER, "seconds": NUMBER}, ["clip_id"]),
            _freeze_frame,
        ),
        Tool(
            "reverse_clip",
            "把片段（连同它的声音）倒放；再来一次恢复正放。",
            _schema({"clip_id": STRING}, ["clip_id"]),
            _reverse_clip,
        ),
        Tool(
            "add_track",
            "在同类轨道的上方新增一条空轨道。",
            _schema({"kind": STRING}, ["kind"]),
            _add_track,
        ),
        Tool(
            "set_track",
            "轨道的名字、开关和音量。",
            _schema(
                {
                    "track": STRING,
                    "label": STRING,
                    "hidden": BOOLEAN,
                    "muted": BOOLEAN,
                    "solo": BOOLEAN,
                    "locked": BOOLEAN,
                    "gain_db": NUMBER,
                },
                ["track"],
            ),
            _set_track,
        ),
        Tool(
            "add_solid",
            "加一个纯色片段（背景、闪白、色卡）。",
            _schema({"color": STRING, "start": NUMBER, "duration": NUMBER, "track": STRING}),
            _add_solid,
        ),
        Tool(
            "set_solid_color",
            "改色块的颜色。",
            _schema({"clip_id": STRING, "color": STRING}, ["clip_id", "color"]),
            _set_solid_color,
        ),
        Tool(
            "delete_markers",
            "删除标记：给 times（标记所在的时间），或 all: true 全部删掉。",
            _schema({"times": {"type": "array", "items": {"type": "number"}}, "all": BOOLEAN}),
            _delete_markers,
        ),
        Tool(
            "remove_range",
            "把 start 到 end 这一段从时间线上拿掉，并在所有轨道（或指定轨道）上合上空隙。",
            _schema(
                {"start": NUMBER, "end": NUMBER, "tracks": {"type": "array", "items": {"type": "string"}}},
                ["start", "end"],
            ),
            _remove_range,
        ),
    )
}


def tool_specs() -> list[dict]:
    return [tool.spec() for tool in TOOLS.values()]


def call_tool(project: Project, name: str, args: dict | None = None) -> dict:
    tool = TOOLS.get(name)
    if tool is None:
        raise ToolError(f"未知工具 {name}")
    return tool.run(project, args or {})


def is_write(name: str) -> bool:
    tool = TOOLS.get(name)
    return bool(tool and tool.write)
