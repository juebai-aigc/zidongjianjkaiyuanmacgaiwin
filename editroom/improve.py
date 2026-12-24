"""LocalImprover 的 Windows 移植（mac 的 Magic/LocalImprover.swift）。

和自动成片相反：不重剪，也不动用户已经排好的顺序，只做六件小事——
去掉重复段、删掉最弱的镜头、按目标时长收放、补空隙、卡节拍、统一曝光。
"""

from __future__ import annotations

import math

from .analysis import analyse, percentile
from .beats import music_analysis
from .model import (
    CLIP_AUDIO,
    CLIP_IMAGE,
    CLIP_TEXT,
    CLIP_VIDEO,
    Clip,
    Project,
    TextSpec,
    Transition,
)

OVERLAP = 0.4  # 同一素材、时间范围重合超过这么多秒，就当重复
SHORTEST = 1.2  # 一个镜头最少留这么久


def _limits(samples: list[dict]) -> dict:
    sharp = [math.log1p(float(sample.get("sharpness") or 0.0)) for sample in samples]
    low = percentile(sharp, 0.1)
    return {
        "s10": low,
        "s90": max(percentile(sharp, 0.9), low + 1e-6),
        "m90": max(percentile([float(sample.get("motion") or 0.0) for sample in samples], 0.9), 0.02),
        "c90": max(percentile([float(sample.get("color") or 0.0) for sample in samples], 0.9), 0.05),
    }


def _inside(clip: Clip, samples: list[dict]) -> list[dict]:
    start = clip.source_start
    end = start + clip.duration
    found = [sample for sample in samples if start - 0.05 <= float(sample.get("time") or 0.0) <= end + 0.05]
    return found or samples


def _quality(clip: Clip, analysis: dict | None) -> float:
    if not analysis:
        return 0.5
    samples = analysis.get("samples") or []
    if not samples:
        return 0.5
    limits = _limits(samples)
    aesthetic = analysis.get("aesthetic")
    values = []
    for sample in _inside(clip, samples):
        sharp = min(
            1.0,
            max(
                0.0,
                (math.log1p(float(sample.get("sharpness") or 0.0)) - limits["s10"])
                / (limits["s90"] - limits["s10"]),
            ),
        )
        exposure = 1.0 - min(1.0, abs(float(sample.get("luma") or 0.0) - 0.45) / 0.38)
        colour = min(1.0, float(sample.get("color") or 0.0) / limits["c90"])
        motion = float(sample.get("motion") or 0.0) / limits["m90"]
        value = 0.36 * sharp + 0.20 * exposure + 0.14 * colour
        if int(sample.get("faces") or 0) > 0:
            value += 0.16
        value += 0.26 * (float(aesthetic) + 1.0) / 2.0 if aesthetic is not None else 0.12
        if motion > 1.1:
            value -= min(0.3, (motion - 1.1) * 0.3)
        values.append(value)
    return sum(values) / len(values)


def _luma(clip: Clip, analysis: dict | None) -> float | None:
    if not analysis:
        return None
    samples = _inside(clip, analysis.get("samples") or [])
    values = [float(sample.get("luma") or 0.0) for sample in samples]
    return sum(values) / len(values) if values else None


def _music_clip(project: Project) -> Clip | None:
    """时间线 A3 上那条（没链接到画面的）音乐。"""
    tracks = project.audio_tracks()
    if len(tracks) < 3:
        return None
    for clip in project.clips_on(tracks[2].id):
        if clip.kind == CLIP_AUDIO and clip.duration >= 4:
            return clip
    return None


def _drop_duplicates(shots: list[Clip], quality: dict[str, float]) -> list[Clip]:
    kept: list[Clip] = []
    for clip in sorted(shots, key=lambda item: item.start):
        duplicate = False
        for other in kept:
            if other.asset_id != clip.asset_id:
                continue
            start = max(clip.source_start, other.source_start)
            end = min(clip.source_start + clip.duration, other.source_start + other.duration)
            if end - start > OVERLAP:
                duplicate = True
                break
        if not duplicate:
            kept.append(clip)
        else:
            # 留质量高的那条
            for index, other in enumerate(kept):
                if other.asset_id != clip.asset_id:
                    continue
                start = max(clip.source_start, other.source_start)
                end = min(clip.source_start + clip.duration, other.source_start + other.duration)
                if end - start > OVERLAP and quality.get(clip.id, 0.0) > quality.get(other.id, 0.0):
                    kept[index] = clip
                    break
    return kept


def _fit_length(project: Project, shots: list[Clip], quality: dict[str, float], target: float) -> list[Clip]:
    """按目标时长删弱镜头或拉长好镜头（不改顺序）。"""
    current = sum(clip.duration for clip in shots)
    if current > target * 1.06:
        while shots and sum(clip.duration for clip in shots) > target * 0.98 and len(shots) > 3:
            shots.remove(min(shots, key=lambda clip: quality.get(clip.id, 0.0)))
    elif current < target * 0.94:
        guard = 0
        while sum(clip.duration for clip in shots) < target * 0.98 and guard < 200:
            guard += 1
            extended = False
            for clip in sorted(shots, key=lambda item: quality.get(item.id, 0.0), reverse=True):
                asset = project.asset(clip.asset_id)
                if asset is None or asset.kind == CLIP_IMAGE:
                    continue
                room_end = max(0.0, asset.duration - (clip.source_start + clip.duration))
                if room_end > 0.15:
                    grow = min(0.6, room_end, target - sum(item.duration for item in shots) + clip.duration)
                    if grow > 0.05:
                        clip.duration += grow
                        extended = True
                        break
                if clip.source_start > 0.2:
                    back = min(0.6, clip.source_start)
                    clip.source_start -= back
                    clip.duration += back
                    extended = True
                    break
            if not extended:
                break
    return shots


def _reflow(project: Project, shots: list[Clip]) -> int:
    """按原顺序首尾相接，并把链接的同期声一起挪过去。返回补掉的空隙数。"""
    cursor = 0.0
    closed = 0
    for clip in sorted(shots, key=lambda item: item.start):
        if abs(clip.start - cursor) > 0.01:
            closed += 1
        clip.start = cursor
        if clip.link_id:
            for sound in project.clips:
                if sound.id == clip.id or sound.link_id != clip.link_id or sound.kind != CLIP_AUDIO:
                    continue
                sound.start = clip.start
                sound.duration = clip.duration
                sound.muted = clip.muted
        cursor += clip.duration
    return closed


def _snap_to_beats(project: Project, shots: list[Clip]) -> float | None:
    music = _music_clip(project)
    if music is None:
        return None
    asset = project.asset(music.asset_id)
    if asset is None:
        return None
    analysis = music_analysis(asset.path, asset.duration)
    if analysis is None:
        return None
    period = analysis.period
    for clip in shots:
        beats = max(1, round(clip.duration / period))
        wanted = beats * period
        if abs(wanted - clip.duration) <= period / 2 and wanted >= SHORTEST:
            clip.duration = round(wanted, 3)
    return analysis.bpm


def _even_exposure(project: Project, shots: list[Clip], analysis: dict[str, dict | None]) -> int:
    changed = 0
    for clip in shots:
        luma = _luma(clip, analysis.get(clip.id))
        if luma is None:
            continue
        wanted = max(-0.5, min(0.5, (0.45 - luma) * 1.6))
        wanted = round(wanted * 10) / 10
        if abs(wanted) >= 0.15 and abs(wanted - clip.grade.exposure) >= 0.05:
            clip.grade.exposure = wanted
            changed += 1
    return changed


def _named(asset, tokens: list[str] | None) -> bool:
    """素材名和用户说的名字沾一点就算命中（「探店3」对「探店3.mp4」）。"""
    if not tokens:
        return False
    name = getattr(asset, "name", "") or ""
    return any(token and (token in name or name in token) for token in tokens)


def _edges(shots: list[Clip]) -> int:
    """首尾长淡、中间短淡：让切换不生硬。返回改了几处。"""
    changed = 0
    last = len(shots) - 1
    for index, clip in enumerate(shots):
        fade_in = 0.5 if index == 0 else 0.12
        fade_out = 0.6 if index == last else 0.12
        if abs(clip.fade_in - fade_in) > 0.01:
            clip.fade_in = fade_in
            changed += 1
        if abs(clip.fade_out - fade_out) > 0.01:
            clip.fade_out = fade_out
            changed += 1
    return changed


def _transitions(shots: list[Clip], bpm: float | None) -> int:
    """每四段（有音乐就是每四小节）加一次 0.5 秒叠化，其余段落清掉多余转场。"""
    if len(shots) < 5:
        return 0
    changed = 0
    for index, clip in enumerate(shots):
        wanted = index > 0 and index % 4 == 0
        if wanted:
            if clip.transition_in is None or clip.transition_in.kind != "dissolve":
                clip.transition_in = Transition(kind="dissolve", duration=0.5)
                changed += 1
        elif clip.transition_in is not None and clip.transition_in.kind == "dissolve":
            clip.transition_in = None
            changed += 1
    del bpm
    return changed


def _gains(project: Project, shots: list[Clip]) -> int:
    """同期声压到 -16 dB 并加短淡；音乐 -2 dB，头尾淡起淡收。"""
    changed = 0
    for clip in shots:
        if not clip.link_id:
            continue
        for sound in project.clips:
            if sound.link_id != clip.link_id or sound.kind != CLIP_AUDIO:
                continue
            if abs(sound.gain_db + 16.0) > 0.5:
                sound.gain_db = -16.0
                changed += 1
            if sound.fade_in < 0.1:
                sound.fade_in = 0.2
            if sound.fade_out < 0.1:
                sound.fade_out = 0.2
    music = _music_clip(project)
    if music is not None:
        if abs(music.gain_db + 2.0) > 0.5:
            music.gain_db = -2.0
            changed += 1
        music.fade_in = max(music.fade_in, 0.3)
        music.fade_out = max(music.fade_out, 0.8)
    return changed


def _set_title(project: Project, text: str, at_end: bool = False) -> None:
    video = project.video_tracks()
    if len(video) < 2:
        return
    track_id = video[1].id
    for clip in list(project.clips):
        if clip.track_id == track_id and clip.kind == "text":
            project.clips.remove(clip)
    length = max(2.0, min(3.0, project.duration * 0.12))
    start = max(0.0, project.duration - length) if at_end else 0.0
    clip = Clip(start=start, duration=length, track_id=track_id, kind="text")
    clip.text = TextSpec(text=text, size=0.1)
    clip.fade_in = 0.4
    clip.fade_out = 0.5
    project.clips.append(clip)


def improve(
    project: Project,
    seconds: float | None = None,
    title: str | None = None,
    only: list[str] | None = None,
    skip: list[str] | None = None,
    on_progress=None,
) -> dict | None:
    """在现有剪辑上做改进，返回做了哪些事（时间线少于两个镜头时返回 None）。

    only / skip 来自一句话里的「只用 X」「去掉 X」：只保留或排除这些素材的镜头。
    """
    if project is None:
        return None
    video = project.video_tracks()
    if not video:
        return None
    original = [
        clip
        for clip in project.clips_on(video[0].id)
        if clip.kind in (CLIP_VIDEO, CLIP_IMAGE) and project.asset(clip.asset_id) is not None
    ]
    shots = list(original)
    if only:
        shots = [clip for clip in shots if _named(project.asset(clip.asset_id), only)]
    if skip:
        shots = [clip for clip in shots if not _named(project.asset(clip.asset_id), skip)]
    if len(shots) < 2:
        return None
    quality: dict[str, float] = {}
    analysis: dict[str, dict | None] = {}
    for index, clip in enumerate(shots):
        asset = project.asset(clip.asset_id)
        if on_progress is not None:
            on_progress(index, len(shots), asset.name)
        data = analyse(asset.path, asset.duration, is_image=asset.kind == CLIP_IMAGE)
        analysis[clip.id] = data
        quality[clip.id] = _quality(clip, data)

    before = len(shots)
    kept = _drop_duplicates(shots, quality)
    dropped = before - len(kept)
    target = float(seconds) if seconds and seconds >= 3 else None
    if target:
        kept = _fit_length(project, kept, quality, target)
    removed = [clip for clip in original if clip not in kept]
    for clip in removed:
        project.clips.remove(clip)
        if clip.link_id:
            for other in list(project.clips):
                if other.link_id == clip.link_id:
                    project.clips.remove(other)
    bpm = _snap_to_beats(project, kept)
    gaps = _reflow(project, kept)
    faded = _edges(kept)
    dissolves = _transitions(kept, bpm)
    graded = _even_exposure(project, kept, analysis)
    gains = _gains(project, kept)
    if title:
        _set_title(project, title)
    project.sanitize()
    length = sum(clip.duration for clip in kept)
    parts = []
    if dropped:
        parts.append(f"去掉 {dropped} 个重复镜头")
    if before - dropped > len(kept):
        parts.append(f"删掉 {before - dropped - len(kept)} 个弱镜头")
    if gaps:
        parts.append(f"补上 {gaps} 处空隙")
    if bpm:
        parts.append(f"对齐到 {bpm:.0f} BPM")
    if graded:
        parts.append(f"统一 {graded} 个镜头的曝光")
    if faded:
        parts.append("首尾淡入淡出、切换不再生硬")
    if dissolves:
        parts.append("每四段加一次叠化")
    if gains:
        parts.append("同期声压到 -16 dB、音乐淡起淡收")
    return {
        "kept": len(kept),
        "dropped": before - len(kept),
        "seconds": round(length, 2),
        "gaps": gaps,
        "bpm": round(bpm, 1) if bpm else None,
        "graded": graded,
        "faded": faded,
        "dissolves": dissolves,
        "gains": gains,
        "note": "改进完成：" + ("，".join(parts) if parts else "已经是紧凑的剪辑") + f"，共 {len(kept)} 个镜头 {length:.1f} 秒。",
    }
