"""Automatic whole cut (port of Editroom/Magic/AutoPlanner.swift).

Looks at every clip in the library, keeps the best moments, cuts them to the song's beats when
there is a song, matches their brightness and lays the result out as one undoable edit.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path

from .analysis import analyse, percentile
from .beats import MusicAnalysis, music_analysis
from .model import (
    CLIP_AUDIO,
    CLIP_IMAGE,
    CLIP_TEXT,
    CLIP_VIDEO,
    TRACK_AUDIO,
    TRACK_VIDEO,
    Clip,
    MediaAsset,
    Project,
    TextSpec,
    Track,
    Transition,
    new_id,
)

RHYTHM = (True, False, False, True, True, False)
SHORTEST_SONG = 8.0


@dataclass
class Recipe:
    """What was asked for (mac 的 LocalRecipe 里自动成片用得到的那几项）。"""

    seconds: float | None = None
    pace: str = "normal"  # normal | calm | fast
    look: str | None = None
    title: str | None = None
    title_at_end: bool = False
    shots: int | None = None
    every: bool = False
    moments: dict[str, list[float]] = field(default_factory=dict)
    loop: bool = False  # 素材不够长时，把选好的镜头整组循环补足


@dataclass
class Shot:
    asset: MediaAsset
    source: float
    duration: float
    exposure: float = 0.0
    gain_db: float = 0.0
    dissolve: bool = False
    score: float = 0.0


@dataclass
class MusicPlan:
    asset: MediaAsset
    source: float
    duration: float
    fade_out: float


@dataclass
class Decision:
    shots: list[Shot]
    music: MusicPlan | None = None
    title: str = ""
    look: str = ""
    bpm: float | None = None
    title_at_end: bool = False

    @property
    def length(self) -> float:
        return sum(shot.duration for shot in self.shots)


@dataclass
class _Source:
    asset: MediaAsset
    analysis: dict
    scores: list[float]
    picked: list[tuple[float, float]] = field(default_factory=list)

    @property
    def samples(self) -> list[dict]:
        return self.analysis.get("samples") or []

    @property
    def times(self) -> list[float]:
        return [float(sample.get("time") or 0.0) for sample in self.samples]

    @property
    def limit(self) -> float:
        return min(float(self.analysis.get("duration") or 0.0), float(self.asset.duration or 0.0))


def _thresholds(samples: list[dict]):
    sharp = [math.log1p(float(sample.get("sharpness") or 0.0)) for sample in samples]
    return {
        "s10": percentile(sharp, 0.1),
        "s90": max(percentile(sharp, 0.9), percentile(sharp, 0.1) + 1e-6),
        "m90": max(percentile([float(sample.get("motion") or 0.0) for sample in samples], 0.9), 0.02),
        "c90": max(percentile([float(sample.get("color") or 0.0) for sample in samples], 0.9), 0.05),
    }


def score_sample(sample: dict, limits: dict, aesthetic: float | None) -> float:
    """清晰度、曝光、色彩、人脸，加上（有模型时的）美学分——和 mac 的打分口径一致。"""
    sharp = min(
        1.0,
        max(0.0, (math.log1p(float(sample.get("sharpness") or 0.0)) - limits["s10"]) / (limits["s90"] - limits["s10"])),
    )
    exposure = 1.0 - min(1.0, abs(float(sample.get("luma") or 0.0) - 0.45) / 0.38)
    colour = min(1.0, float(sample.get("color") or 0.0) / limits["c90"])
    motion = float(sample.get("motion") or 0.0) / limits["m90"]
    quality = 0.36 * sharp + 0.20 * exposure + 0.14 * colour
    quality += 0.16 if int(sample.get("faces") or 0) > 0 else 0.0
    quality += 0.26 * (float(aesthetic) + 1.0) / 2.0 if aesthetic is not None else 0.12
    if motion > 1.1:
        quality -= min(0.3, (motion - 1.1) * 0.3)
    return quality


def _created(asset: MediaAsset) -> float | None:
    try:
        return Path(asset.path).stat().st_mtime
    except OSError:
        return None


def _best_window(
    source: _Source, length: float, apart: float = 0.3, wanted: list[float] | None = None
) -> tuple[float, float] | None:
    """A source's best window of `length` that doesn't overlap what it already gave."""
    if source.asset.kind == CLIP_IMAGE:
        return (0.0, source.scores[0]) if not source.picked else None
    limit = source.limit
    if limit < length + 0.1:
        return None
    times = source.times
    margin = min(0.3, length / 4)
    wanted = wanted or []
    best: tuple[float, float] | None = None
    best_wanted: tuple[float, float] | None = None
    start = 0.05
    while start + length <= limit - 0.05:
        end = start + length
        clear = all(end + apart <= used_start or start >= used_end + apart for used_start, used_end in source.picked)
        if clear:
            inside = [index for index, moment in enumerate(times) if start <= moment <= end]
            if inside:
                values = [source.scores[index] for index in inside]
                # 平均值，再被最差的一帧往下压一点。
                value = sum(values) / len(values) * 0.75 + min(values) * 0.25
                if best is None or value > best[1]:
                    best = (start, value)
                if any(start + margin <= moment <= end - margin for moment in wanted):
                    if best_wanted is None or value > best_wanted[1]:
                        best_wanted = (start, value)
        start += 0.25
    return best_wanted or best


def decide(
    project: Project,
    clips: list[tuple[MediaAsset, dict]],
    music: tuple[MediaAsset, MusicAnalysis] | None = None,
    recipe: Recipe | None = None,
) -> Decision | None:
    """Which moments, how long, in what order, over which part of the song。"""
    recipe = recipe or Recipe()
    usable = [(asset, data) for asset, data in clips if data.get("samples")]
    if not usable:
        return None

    limits = _thresholds([sample for _, data in usable for sample in data["samples"]])
    sources = [
        _Source(
            asset=asset,
            analysis=data,
            scores=[score_sample(sample, limits, data.get("aesthetic")) for sample in data["samples"]],
        )
        for asset, data in usable
    ]
    # 按拍摄时间排：没有日期的保持素材库顺序，排在后面。
    order = list(enumerate(sources))
    order.sort(
        key=lambda pair: (
            (0, _created(pair[1].asset)) if _created(pair[1].asset) is not None else (1, pair[0])
        )
    )
    sources = [source for _, source in order]
    all_scores = [value for source in sources for value in source.scores]
    floor = percentile(all_scores, 0.3)

    period = music[1].period if music is not None else None
    wanted_shots = max(recipe.shots or 0, len(sources)) if recipe.every else recipe.shots
    sub = 1
    pace = 0.55 if recipe.pace == "fast" else 1.7 if recipe.pace == "calm" else 1.0
    long_beats, short_beats = 4, 2
    if period:
        long_beats = next((b for b in (2, 4, 8, 16) if b * period >= 1.5 * pace), 16)
        short_beats = long_beats // 2 if (long_beats // 2) * period >= 0.8 else long_beats
    per_shot: float | None = None
    if wanted_shots:
        span = recipe.seconds or wanted_shots * (2.5 if recipe.pace == "calm" else 0.9 if recipe.pace == "fast" else 1.5)
        per_shot = max(0.2 if recipe.every else 0.35, span / wanted_shots)
        if recipe.every and period and per_shot < period * 0.9:
            sub = 2
            period = period / 2
        if period:
            beats = max(1, int(per_shot / period))
            long_beats = short_beats = beats

    def beats_for(index: int) -> int:
        return long_beats if RHYTHM[index % len(RHYTHM)] else short_beats

    def length_for(index: int) -> float:
        if period:
            return beats_for(index) * period
        if per_shot:
            return per_shot * (1.08, 0.94, 1.0, 1.06, 0.92, 1.0)[index % 6]
        return (2.4, 1.8, 2.1, 2.8, 1.7, 2.2)[index % 6] * pace

    good = 0.0
    for source in sources:
        count = len(source.samples)
        step = float(source.analysis.get("duration") or 0.0) / count if count > 1 else 2.5
        good += sum(1 for value in source.scores if value >= floor) * step
    target = recipe.seconds
    if target is None:
        target = per_shot * (wanted_shots or 1) if per_shot else min(40.0, max(12.0, good * 0.5))
    if music is not None:
        target = min(target, music[1].duration - 2)

    shots: list[Shot] = []
    shot_beats: list[int] = []
    total = 0.0
    round_index = 0
    while total < target:
        added = 0
        for index, source in enumerate(sources):
            if not (total < target or (recipe.every and round_index == 0)):
                break
            # 同一素材的第二个镜头只给它够长、且离第一个足够远的时候。
            if round_index > 0 and source.limit < 12:
                continue
            apart = 4.0 if round_index > 0 else 0.3
            length = length_for(len(shots))
            beats = beats_for(len(shots))
            wanted = recipe.moments.get(source.asset.id, [])
            found = _best_window(source, length + 0.08, apart, wanted)
            if found is None and (beats != short_beats or period is None):
                beats = short_beats
                length = short_beats * period if period else min(1.6, per_shot or 1.6)
                found = _best_window(source, length + 0.08, apart, wanted)
            if found is None:
                continue
            start, value = found
            # 第一轮每个素材都要有一个镜头；之后只要好镜头，除非片子还太短。
            if not (recipe.every and round_index == 0):
                bar = percentile(all_scores, 0.12) if (round_index == 0 or total < 18) else floor
                if value < bar:
                    continue
            # 同一个素材不连着出两个镜头。
            if shots and shots[-1].asset.id == source.asset.id and len(sources) > 1:
                continue
            source.picked.append((start, start + length))
            lumas = [
                float(sample.get("luma") or 0.0)
                for moment, sample in zip(source.times, source.samples)
                if start <= moment <= start + length
            ]
            middle = sum(lumas) / len(lumas) if lumas else 0.45
            exposure = round(max(-0.5, min(0.5, math.log2(0.45 / max(0.05, middle)) * 0.5)) * 10) / 10
            shots.append(
                Shot(
                    asset=source.asset,
                    source=start,
                    duration=length,
                    exposure=exposure,
                    gain_db=0.0,
                    dissolve=False,
                    score=value,
                )
            )
            shot_beats.append(beats)
            total += length
            added += 1
        if added == 0:
            break
        round_index += 1
        if recipe.every:
            break

    # 不够长：每个镜头按一拍（没有音乐时四分之一秒）轮流加长，而不是重复素材。
    unit = period or 0.25
    grew = True
    while total + unit <= target + 0.05 and grew:
        grew = False
        for index, shot in enumerate(shots):
            if total + unit > target + 0.05:
                break
            if shot.asset.kind != CLIP_VIDEO:
                continue
            file_limit = min(shot.asset.duration, _limit_for(sources, shot.asset.id))
            if shot.source + shot.duration + unit > file_limit - 0.05:
                continue
            end = shot.source + shot.duration + unit
            clear = all(
                other == index
                or shots[other].asset.id != shot.asset.id
                or end + 0.1 <= shots[other].source
                or shots[other].source + shots[other].duration <= shot.source
                for other in range(len(shots))
            )
            if not clear:
                continue
            shot.duration += unit
            shot_beats[index] += 1
            total += unit
            grew = True

    # 素材总时长不够：把已经选好的镜头整组循环，直到够长（Recipe.loop）。
    if recipe.loop and recipe.seconds and shots:
        base_shots = list(shots)
        base_beats = list(shot_beats)
        rounds = 0

        def span() -> float:
            # 每四个镜头一个 0.5 秒叠化，时间线会被压短，这里按压短后的长度算
            overlap = 0.5 * (len(shots) // 4) if music is None else 0.0
            return total - overlap

        while span() < recipe.seconds - 0.25 and rounds < 64:
            order = list(range(len(base_shots)))
            shift = rounds % len(order)
            order = order[shift:] + order[:shift]
            if rounds % 2:
                order.reverse()
            added = 0
            for index in order:
                if span() >= recipe.seconds - 0.25:
                    break
                source = base_shots[index]
                length = min(source.duration, max(0.4, recipe.seconds - span()))
                if length < 0.3:
                    continue
                shots.append(
                    Shot(
                        asset=source.asset,
                        source=source.source,
                        duration=length,
                        exposure=source.exposure,
                        gain_db=source.gain_db,
                        score=source.score,
                    )
                )
                shot_beats.append(base_beats[index])
                total += length
                added += 1
            if added == 0:
                break
            rounds += 1

    # 每个素材都要、而且给了时长：超出就先去掉末尾镜头，再把最后一个镜头缩短。
    if recipe.every and recipe.seconds:
        limit = recipe.seconds
        while total > limit + 0.15 and len(shots) > len(sources):
            total -= shots.pop().duration
            shot_beats.pop()
        if total > limit + 0.15 and shots:
            if period:
                while total > limit + 0.15 and shot_beats[-1] > 1:
                    shot_beats[-1] -= 1
                    shots[-1].duration -= period
                    total -= period
            else:
                cut = min(total - limit, shots[-1].duration - 0.3)
                cut = max(0.0, cut)
                shots[-1].duration -= cut
                total -= cut
    if not shots:
        return None

    asked = "" if recipe.title is None else (recipe.title or "标题")
    decision = Decision(
        shots=shots,
        music=None,
        title=asked,
        look="" if recipe.look in (None, "none") else str(recipe.look),
        bpm=None,
        title_at_end=recipe.title_at_end,
    )

    if music is not None and music[1].beats:
        decision.bpm = music[1].bpm
        grid = list(music[1].beats)
        energy = list(music[1].energy)
        if sub == 2:
            grid = [
                value
                for index in range(len(music[1].beats))
                for value in (
                    [music[1].beats[index], (music[1].beats[index] + music[1].beats[index + 1]) / 2]
                    if index + 1 < len(music[1].beats)
                    else [music[1].beats[index]]
                )
            ]
            energy = [value for value in music[1].energy for _ in (0, 1)]
        bar = 4 * sub
        phase = music[1].bar_phase * sub
        step = music[1].period / sub
        count = sum(shot_beats)
        extra = 0 if (recipe.every and recipe.seconds is not None) else (bar - count % bar) % bar
        if extra > 0 and shots:
            last = len(shots) - 1
            shot = shots[last]
            needed = shot.duration + extra * step

            def fits(start: float) -> bool:
                if shot.asset.kind != CLIP_VIDEO:
                    return True
                if start < 0 or start + needed > shot.asset.duration - 0.05:
                    return False
                return all(
                    other == last
                    or shots[other].asset.id != shot.asset.id
                    or start + needed + 0.1 <= shots[other].source
                    or start >= shots[other].source + shots[other].duration + 0.1
                    for other in range(len(shots))
                )

            start = next((value for value in (shot.source, shot.source - (needed - shot.duration)) if fits(value)), None)
            if start is not None:
                shot_beats[last] += extra
                shots[last].source = start
            elif shot_beats[last] > bar - extra:
                shot_beats[last] -= bar - extra
            elif shot_beats[last] == bar - extra and last > 0 and not recipe.every:
                shot_beats.pop()
                shots.pop()
        total_beats = sum(shot_beats)
        # 歌不够长：从末尾去掉镜头。
        while total_beats + 2 >= len(grid) and len(shot_beats) > 1:
            total_beats -= shot_beats.pop()
            shots.pop()
        # 从歌里活泼、往上走的小节起播。
        best_beat, best_score = phase, -math.inf
        look_beats = 8 * sub
        position = phase
        while position + total_beats + 1 < len(grid) and position + total_beats <= len(energy):
            window = energy[position : position + total_beats]
            mean = sum(window) / max(1, len(window))
            before = (
                sum(energy[position - look_beats : position]) / look_beats
                if position >= look_beats
                else mean
            )
            after_end = min(len(energy), position + look_beats)
            after = sum(energy[position:after_end]) / max(1, after_end - position)
            value = mean + 0.5 * max(0.0, after - before) - (0.05 if position == phase and position < bar else 0.0)
            if value > best_score:
                best_beat, best_score = position, value
            position += bar
        at = best_beat
        last_index = len(grid) - 1
        for index in range(len(shots)):
            following = min(at + shot_beats[index], last_index)
            shots[index].duration = grid[following] - grid[min(at, last_index)]
            # 每四小节的第一拍用叠化而不是硬切（半拍快剪除外）。
            shots[index].dissolve = sub == 1 and index > 0 and (at - best_beat) % 16 == 0
            at = following
        span = grid[min(at, last_index)] - grid[min(best_beat, last_index)]
        tail = min(1.2, max(0.0, music[1].duration - grid[min(at, last_index)]))
        decision.music = MusicPlan(
            asset=music[0], source=grid[min(best_beat, last_index)], duration=span + tail, fade_out=tail + 0.6
        )
        for shot in decision.shots:
            if shot.asset.has_audio:
                shot.gain_db = -16
    else:
        for index, shot in enumerate(decision.shots):
            shot.dissolve = index > 0 and index % 4 == 0

    # 加长之后仍然要把镜头留在文件里。
    for shot in decision.shots:
        if shot.asset.kind == CLIP_VIDEO:
            shot.source = max(0.0, min(shot.source, shot.asset.duration - shot.duration - 0.02))
    return decision


def _limit_for(sources: list[_Source], asset_id: str) -> float:
    for source in sources:
        if source.asset.id == asset_id:
            return source.limit
    return 0.0


def apply(project: Project, decision: Decision) -> None:
    """按决定铺时间线：V1 镜头、A1 同期声、A3 音乐、V2 标题（一次可撤销）。"""
    fps = max(project.fps, 1.0)

    def frames(seconds: float) -> float:
        return round(seconds * fps) / fps

    project.clips = []
    project.in_point = None
    project.out_point = None
    video_tracks = project.video_tracks()
    while len(video_tracks) < 2:
        track = Track(kind=TRACK_VIDEO, name=f"V{len(video_tracks) + 1}")
        project.tracks.append(track)
        video_tracks.append(track)
    audio_tracks = project.audio_tracks()
    needed_audio = 3 if decision.music is not None else 2
    while len(audio_tracks) < needed_audio:
        track = Track(kind=TRACK_AUDIO, name=f"A{len(audio_tracks) + 1}")
        project.tracks.append(track)
        audio_tracks.append(track)
    for track in video_tracks + audio_tracks:
        track.locked = False
    v1, v2 = video_tracks[0].id, video_tracks[1].id
    a1 = audio_tracks[0].id
    a3 = audio_tracks[2].id if decision.music is not None else a1

    cursor = 0.0
    for index, shot in enumerate(decision.shots):
        start = frames(cursor)
        length = max(1.0 / fps, frames(cursor + shot.duration) - start)
        kind = CLIP_IMAGE if shot.asset.kind == CLIP_IMAGE else CLIP_VIDEO
        clip = Clip(
            asset_id=shot.asset.id,
            start=start,
            duration=length,
            source_start=0.0 if kind == CLIP_IMAGE else shot.source,
            track_id=v1,
            kind=kind,
        )
        if index > 0 and shot.dissolve:
            clip.transition_in = Transition(kind="dissolve", duration=0.5)
        if index == len(decision.shots) - 1:
            clip.fade_out = 0.6
        if abs(shot.exposure) >= 0.2:
            clip.grade.exposure = shot.exposure
        project.clips.append(clip)
        if kind == CLIP_VIDEO and shot.asset.has_audio:
            link = new_id()
            clip.link_id = link
            sound = Clip(
                asset_id=shot.asset.id,
                start=start,
                duration=length,
                source_start=shot.source,
                track_id=a1,
                kind=CLIP_AUDIO,
                link_id=link,
            )
            if shot.gain_db:
                sound.gain_db = shot.gain_db
            if index % 2 == 0:
                sound.fade_in = 0.2
            else:
                sound.fade_out = 0.25
            project.clips.append(sound)
        cursor = start + length

    length = frames(cursor)
    if decision.title:
        title_length = min(3.0, max(2.0, length * 0.12))
        title_start = max(0.0, frames(length - title_length)) if decision.title_at_end else 0.0
        title = Clip(
            start=title_start,
            duration=frames(title_length),
            track_id=v2,
            kind=CLIP_TEXT,
        )
        title.text = TextSpec(text=decision.title, size=0.1)
        title.fade_in = 0.4
        title.fade_out = 0.5
        project.clips.append(title)

    if decision.music is not None:
        music = decision.music
        sound = Clip(
            asset_id=music.asset.id,
            start=0.0,
            duration=frames(music.duration),
            source_start=music.source,
            track_id=a3,
            kind=CLIP_AUDIO,
        )
        sound.fade_in = 0.3
        sound.fade_out = min(music.fade_out, music.duration / 3)
        sound.gain_db = -2
        project.clips.append(sound)

    project.sanitize()


def note(decision: Decision) -> str:
    """给用户的一句话：多长、几个镜头、来自哪些素材、有没有卡点。"""
    names: list[str] = []
    for shot in decision.shots:
        if shot.asset.name not in names:
            names.append(shot.asset.name)
    count = len(decision.shots)
    if len(names) == 1:
        source = f"，来自 {names[0]}"
    elif len(names) <= 3:
        source = "，来自 " + "、".join(names)
    else:
        source = f"，来自素材库里的 {len(names)} 个文件"
    beat = "，卡着音乐的节拍" if decision.music is not None else ""
    return f"剪出一段 {decision.length:.0f} 秒的片子：{count} 个镜头{source}{beat}。"


def plan(project: Project, recipe: Recipe | None = None, on_progress=None) -> Decision | None:
    """看片、选镜头，只出方案，不动时间线（可视化演出先拿到它再铺）。"""
    visuals = [
        asset
        for asset in project.assets
        if Path(asset.path).is_file()
        and (asset.kind == CLIP_IMAGE or (asset.kind == CLIP_VIDEO and asset.duration >= 1))
    ]
    if not visuals:
        return None
    songs = [
        asset
        for asset in project.assets
        if asset.kind == CLIP_AUDIO and asset.duration >= SHORTEST_SONG and Path(asset.path).is_file()
    ]
    song = max(songs, key=lambda asset: asset.duration) if songs else None
    found: list[tuple[MediaAsset, dict]] = []
    for index, asset in enumerate(visuals):
        if on_progress is not None:
            on_progress(index, len(visuals), asset.name)
        data = analyse(asset.path, asset.duration, is_image=asset.kind == CLIP_IMAGE)
        if data is not None:
            found.append((asset, data))
    if not found:
        return None
    music = None
    if song is not None:
        analysis = music_analysis(song.path)
        if analysis is not None:
            music = (song, analysis)
    return decide(project, found, music, recipe)


def summary(decision: Decision) -> dict:
    return {
        "shots": len(decision.shots),
        "clips_used": len({shot.asset.id for shot in decision.shots}),
        "seconds": round(decision.length, 2),
        "bpm": round(decision.bpm, 1) if decision.bpm else None,
        "music": decision.music.asset.name if decision.music else "",
        "note": note(decision),
    }


def plan_and_apply(project: Project, recipe: Recipe | None = None) -> dict | None:
    """看片 → 选镜头 → 铺时间线。素材不够时返回 None，什么都不改。"""
    decision = plan(project, recipe)
    if decision is None:
        return None
    apply(project, decision)
    return summary(decision)
