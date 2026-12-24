"""Project persistence: JSON save/load with relative media paths.

Port of the save/restore behaviour in Editroom/Model/Project.swift.
"""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path

from .model import (
    AxisMove,
    CaptionBlock,
    CaptionStyle,
    ChromaKey,
    Clip,
    ClipBlend,
    ClipMask,
    Equalizer,
    FilmGrain,
    Grade,
    HueSaturation,
    HueShift,
    Levels,
    MediaAsset,
    Project,
    Shadow,
    SpeedRamp,
    TextSpec,
    Track,
    Transform,
    Transition,
    ZoomMove,
)

VERSION = 5


def project_to_dict(project: Project) -> dict:
    return {
        "version": VERSION,
        "name": project.name,
        "canvas": {"width": project.width, "height": project.height, "fps": project.fps, "hdr": project.hdr},
        "tracks": [asdict(track) for track in project.tracks],
        "clips": [asdict(clip) for clip in project.clips],
        "assets": [asdict(asset) for asset in project.assets],
        "markers": list(project.markers),
        "in_point": project.in_point,
        "out_point": project.out_point,
        "captions": [asdict(block) for block in project.captions],
        "caption_style": asdict(project.caption_style),
        "captions_hidden": project.captions_hidden,
        "media_folders": list(project.media_folders),
    }


def save_project(project: Project, path: str | Path) -> Path:
    destination = Path(path)
    root = destination.parent
    for asset in project.assets:
        try:
            asset.relative_path = Path(asset.path).resolve().relative_to(root.resolve()).as_posix()
        except ValueError:
            asset.relative_path = None
    destination.write_text(
        json.dumps(project_to_dict(project), ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return destination


def load_project(path: str | Path) -> Project:
    source = Path(path)
    data = json.loads(source.read_text(encoding="utf-8"))
    canvas = data.get("canvas", {})
    project = Project(
        width=int(canvas.get("width") or 1920),
        height=int(canvas.get("height") or 1080),
        fps=float(canvas.get("fps") or 30.0),
        hdr=bool(canvas.get("hdr")),
        name=data.get("name") or source.stem,
    )
    project.tracks = [_track_from(item) for item in data.get("tracks", [])] or [
        Track(kind="video", name="V1")
    ]
    project.assets = [_asset_from(item, source.parent) for item in data.get("assets", [])]
    project.clips = [_clip_from(item) for item in data.get("clips", [])]
    project.markers = [float(value) for value in data.get("markers", [])]
    project.in_point = data.get("in_point")
    project.out_point = data.get("out_point")
    project.captions = [
        CaptionBlock(
            start=float(item.get("start") or 0.0),
            end=float(item.get("end") or 0.0),
            text=str(item.get("text") or ""),
        )
        for item in data.get("captions", [])
    ]
    style = data.get("caption_style") or {}
    project.caption_style = CaptionStyle(
        **{key: value for key, value in style.items() if key in CaptionStyle.__dataclass_fields__}
    )
    project.captions_hidden = bool(data.get("captions_hidden"))
    project.media_folders = [str(item) for item in data.get("media_folders", [])]
    project.sanitize()
    return project


def missing_assets(project: Project) -> list[MediaAsset]:
    return [asset for asset in project.assets if not Path(asset.path).is_file()]


def relocate_asset(project: Project, asset_id: str, new_path: str | Path) -> bool:
    asset = project.asset(asset_id)
    if asset is None:
        return False
    candidate = Path(new_path)
    if not candidate.is_file():
        return False
    asset.path = str(candidate.resolve())
    return True


def _resolve_media(item: dict, root: Path) -> str:
    relative = item.get("relative_path")
    if relative:
        candidate = (root / relative).resolve()
        if candidate.is_file():
            return str(candidate)
    return str(item.get("path", ""))


def _asset_from(item: dict, root: Path) -> MediaAsset:
    return MediaAsset(
        id=item.get("id") or MediaAsset.__dataclass_fields__["id"].default_factory(),
        path=_resolve_media(item, root),
        name=item.get("name") or Path(item.get("path", "")).name,
        duration=float(item.get("duration") or 0.0),
        width=int(item.get("width") or 1920),
        height=int(item.get("height") or 1080),
        fps=float(item.get("fps") or 30.0),
        has_audio=bool(item.get("has_audio")),
        kind=item.get("kind") or "video",
        relative_path=item.get("relative_path"),
        transfer=item.get("transfer") or "bt709",
        primaries=item.get("primaries") or "bt709",
        bit_depth=int(item.get("bit_depth") or 8),
    )


def _track_from(item: dict) -> Track:
    return Track(
        id=item.get("id"),
        kind=item.get("kind") or "video",
        name=item.get("name") or "",
        hidden=bool(item.get("hidden")),
        muted=bool(item.get("muted")),
        gain_db=float(item.get("gain_db") or 0.0),
        solo=bool(item.get("solo")),
        locked=bool(item.get("locked")),
    )


def _clip_from(item: dict) -> Clip:
    transition = item.get("transition_in")
    clip = Clip(
        id=item.get("id"),
        asset_id=item.get("asset_id") or "",
        start=float(item.get("start") or 0.0),
        duration=float(item.get("duration") or 0.0),
        source_start=float(item.get("source_start") or 0.0),
        speed=float(item.get("speed") or 1.0),
        fade_in=float(item.get("fade_in") or 0.0),
        fade_out=float(item.get("fade_out") or 0.0),
        fade_in_curve=item.get("fade_in_curve") or "linear",
        fade_out_curve=item.get("fade_out_curve") or "linear",
        gain_db=float(item.get("gain_db") or 0.0),
        muted=bool(item.get("muted")),
        kind=item.get("kind") or "video",
        track_id=item.get("track_id") or "",
        reversed=bool(item.get("reversed")),
        freeze=bool(item.get("freeze")),
        ramp=_ramp_from(item.get("ramp")),
        enhance=item.get("enhance") or "off",
        transition_in=Transition(**transition) if transition else None,
        link_id=item.get("link_id"),
        transform=_transform_from(item.get("transform")),
        grade=Grade(**{k: v for k, v in (item.get("grade") or {}).items() if k in Grade.__dataclass_fields__}),
        eq=Equalizer(**{k: v for k, v in (item.get("eq") or {}).items() if k in Equalizer.__dataclass_fields__}),
        text=TextSpec(**{k: v for k, v in (item.get("text") or {}).items() if k in TextSpec.__dataclass_fields__}),
        color=item.get("color") or "#000000",
        mask=_mask_from(item.get("mask")),
        green_screen=_simple_from(ChromaKey, item.get("green_screen")),
        drop_shadow=_simple_from(Shadow, item.get("drop_shadow")),
        hue_saturation=_hue_saturation_from(item.get("hue_saturation")),
        levels=_simple_from(Levels, item.get("levels")),
        grain=_simple_from(FilmGrain, item.get("grain")),
        blend=_simple_from(ClipBlend, item.get("blend")),
    )
    return clip


def _simple_from(kind, item: dict | None):
    """Read one effect field by field, leaving out keys a newer save added."""
    if not item:
        return None
    data = {key: value for key, value in item.items() if key in kind.__dataclass_fields__}
    try:
        return kind(**data)
    except TypeError:
        return None


def _mask_from(item: dict | None) -> ClipMask | None:
    return _simple_from(ClipMask, item)


def _hue_saturation_from(item: dict | None) -> HueSaturation | None:
    if not item:
        return None
    shifts: dict[str, HueShift] = {}
    for name, value in (item.get("shifts") or {}).items():
        if not isinstance(value, dict):
            continue
        shift = _simple_from(HueShift, value)
        if shift is not None:
            shifts[name] = shift
    return HueSaturation(on=bool(item.get("on", True)), shifts=shifts)


def _ramp_from(item: dict | None) -> SpeedRamp | None:
    if not item:
        return None
    return SpeedRamp(
        **{key: float(value) for key, value in item.items() if key in SpeedRamp.__dataclass_fields__}
    )


def _move_from(item: dict | None, kind: str):
    if not item:
        return None
    fields = ZoomMove.__dataclass_fields__ if kind == "zoom" else AxisMove.__dataclass_fields__
    data = {key: value for key, value in item.items() if key in fields}
    if kind == "zoom":
        data["from_scale"] = float(data.get("from_scale", 1.0))
        return ZoomMove(**data)
    data["from_value"] = float(data.get("from_value", 0.0))
    return AxisMove(**data)


def _transform_from(item: dict | None) -> Transform:
    data = item or {}
    return Transform(
        scale=float(data.get("scale", 1.0)),
        x=float(data.get("x", 0.0)),
        y=float(data.get("y", 0.0)),
        zoom=float(data.get("zoom", 1.0)),
        zoom_move=_move_from(data.get("zoom_move"), "zoom"),
        x_move=_move_from(data.get("x_move"), "axis"),
        y_move=_move_from(data.get("y_move"), "axis"),
    )
