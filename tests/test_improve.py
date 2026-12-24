"""改进现有剪辑（mac 的 LocalImprover）和一句话配方的测试。"""

from __future__ import annotations

import unittest
from unittest import mock

from editroom import improve, magic
from editroom.model import (
    CLIP_AUDIO,
    CLIP_VIDEO,
    TRACK_AUDIO,
    Clip,
    MediaAsset,
    Project,
    Track,
    new_id,
)


def asset(name: str, duration: float = 12.0) -> MediaAsset:
    return MediaAsset(
        path=f"C:/media/{name}.mp4",
        name=name,
        duration=duration,
        width=1080,
        height=1920,
        fps=30.0,
        has_audio=True,
        kind=CLIP_VIDEO,
    )


def shot(project: Project, media: MediaAsset, start: float, source: float, duration: float) -> Clip:
    return Clip(
        asset_id=media.id,
        start=start,
        duration=duration,
        source_start=source,
        kind=CLIP_VIDEO,
        track_id=project.tracks[0].id,
    )


def analysis(luma: float = 0.45, sharpness: float = 90.0) -> dict:
    return {
        "duration": 12.0,
        "samples": [
            {
                "time": float(t),
                "luma": luma,
                "sharpness": sharpness,
                "motion": 0.1,
                "color": 0.4,
                "faces": 0,
            }
            for t in range(12)
        ],
        "aesthetic": 0.0,
    }


class ImproveTests(unittest.TestCase):
    def test_repeated_window_is_cut_and_gaps_are_closed(self) -> None:
        first = asset("A")
        second = asset("B")
        project = Project(width=1080, height=1920, assets=[first, second])
        project.clips = [
            shot(project, first, 0.0, 0.0, 3.0),
            shot(project, first, 3.0, 0.1, 3.0),  # 和上一条几乎同一段：重复
            shot(project, second, 8.0, 0.0, 2.0),  # 前面空了 2 秒
        ]
        with mock.patch.object(improve, "analyse", return_value=analysis()):
            report = improve.improve(project)
        self.assertIsNotNone(report)
        kept = project.clips_on(project.video_tracks()[0].id)
        self.assertEqual(len(kept), 2)
        self.assertEqual([round(clip.start, 2) for clip in kept], [0.0, 3.0])
        self.assertGreaterEqual(report["dropped"], 1)

    def test_shorter_target_drops_weakest_shots(self) -> None:
        media = asset("A", duration=40.0)
        project = Project(width=1080, height=1920, assets=[media])
        project.clips = [shot(project, media, index * 2.0, index * 3.0, 2.0) for index in range(6)]
        with mock.patch.object(improve, "analyse", return_value=analysis()):
            report = improve.improve(project, seconds=6.0)
        kept = project.clips_on(project.video_tracks()[0].id)
        self.assertIsNotNone(report)
        self.assertLess(len(kept), 6)
        self.assertLessEqual(sum(clip.duration for clip in kept), 6.5)

    def test_dark_shot_gets_exposure_lift(self) -> None:
        media = asset("A")
        project = Project(width=1080, height=1920, assets=[media])
        project.clips = [shot(project, media, 0.0, 0.0, 2.0), shot(project, media, 2.0, 4.0, 2.0)]

        def dark(_path, _duration, is_image=False):
            del is_image
            return analysis(luma=0.18)

        with mock.patch.object(improve, "analyse", side_effect=dark):
            report = improve.improve(project)
        self.assertIsNotNone(report)
        self.assertTrue(all(clip.grade.exposure > 0.2 for clip in project.clips))


class FineGrainTests(unittest.TestCase):
    def test_edges_transitions_and_gains(self) -> None:
        media = asset("A", duration=40.0)
        project = Project(width=1080, height=1920, assets=[media])
        project.tracks.append(Track(kind=TRACK_AUDIO, name="A1"))
        audio_track = project.audio_tracks()[0].id
        shots = [shot(project, media, index * 2.0, index * 3.0, 2.0) for index in range(9)]
        project.clips = list(shots)
        for clip in shots:
            clip.link_id = new_id()
            project.clips.append(
                Clip(
                    asset_id=media.id,
                    start=clip.start,
                    duration=clip.duration,
                    source_start=clip.source_start,
                    kind=CLIP_AUDIO,
                    track_id=audio_track,
                    link_id=clip.link_id,
                )
            )
        self.assertGreater(improve._edges(shots), 0)
        self.assertEqual(shots[0].fade_in, 0.5)
        self.assertEqual(shots[-1].fade_out, 0.6)
        self.assertGreater(improve._transitions(shots, 100.0), 0)
        self.assertEqual(shots[4].transition_in.kind, "dissolve")
        self.assertGreater(improve._gains(project, shots), 0)
        self.assertTrue(all(abs(item.gain_db + 16.0) < 0.01 for item in project.clips_on(audio_track)))


    def test_progress_reports_each_asset(self) -> None:
        media = asset("A")
        project = Project(width=1080, height=1920, assets=[media])
        project.clips = [shot(project, media, 0.0, 0.0, 2.0), shot(project, media, 2.0, 4.0, 2.0)]
        seen: list[tuple[int, int, str]] = []
        with mock.patch.object(improve, "analyse", return_value=analysis()):
            improve.improve(project, on_progress=lambda index, total, name: seen.append((index, total, name)))
        self.assertEqual(len(seen), 2)
        self.assertEqual(seen[0][:2], (0, 2))
        self.assertEqual(seen[1][0], 1)

    def test_only_and_skip_pick_the_assets_to_keep(self) -> None:
        first = asset("探店1")
        second = asset("探店3")
        project = Project(width=1080, height=1920, assets=[first, second])
        project.clips = [
            shot(project, first, 0.0, 0.0, 2.0),
            shot(project, second, 2.0, 0.0, 2.0),
            shot(project, first, 4.0, 4.0, 2.0),
            shot(project, second, 6.0, 4.0, 2.0),
        ]
        with mock.patch.object(improve, "analyse", return_value=analysis()):
            report = improve.improve(project, only=["探店3"])
        self.assertIsNotNone(report)
        kept = project.clips_on(project.video_tracks()[0].id)
        self.assertEqual(len(kept), 2)
        self.assertTrue(all(clip.asset_id == second.id for clip in kept))

    def test_skip_drops_the_named_asset(self) -> None:
        first = asset("探店1")
        second = asset("探店3")
        project = Project(width=1080, height=1920, assets=[first, second])
        project.clips = [
            shot(project, first, 0.0, 0.0, 2.0),
            shot(project, second, 2.0, 0.0, 2.0),
            shot(project, first, 4.0, 4.0, 2.0),
            shot(project, second, 6.0, 4.0, 2.0),
        ]
        with mock.patch.object(improve, "analyse", return_value=analysis()):
            report = improve.improve(project, skip=["探店3"])
        self.assertIsNotNone(report)
        kept = project.clips_on(project.video_tracks()[0].id)
        self.assertEqual(len(kept), 2)
        self.assertTrue(all(clip.asset_id == first.id for clip in kept))

    def test_improve_understands_only_and_skip_words(self) -> None:
        media = asset("探店3")
        project = Project(width=1080, height=1920, assets=[media])
        project.clips = [
            shot(project, media, 0.0, 0.0, 2.0),
            shot(project, media, 2.0, 4.0, 2.0),
        ]
        plan = magic.plan(project, "改进一下，去掉探店3")
        self.assertEqual(plan.steps[0][0], "improve_edit")
        self.assertEqual(plan.steps[0][1]["skip"], ["探店3"])


    def test_captions_request_maps_to_transcribe(self) -> None:
        media = asset("A")
        project = Project(width=1080, height=1920, assets=[media])
        plan = magic.plan(project, "给这个视频生成字幕")
        self.assertEqual(plan.steps[0][0], "transcribe")
        empty = Project(width=1080, height=1920)
        self.assertTrue(magic.plan(empty, "自动字幕").empty)

    def test_reverse_and_speed_ramp_intents(self) -> None:
        media = asset("A")
        project = Project(width=1080, height=1920, assets=[media])
        project.clips = [shot(project, media, 0.0, 0.0, 2.0)]
        reversed_plan = magic.plan(project, "倒放")
        self.assertEqual(reversed_plan.steps[0][0], "reverse_clip")
        ramp = magic.plan(project, "加变速曲线，先慢后快")
        step, args = ramp.steps[0]
        self.assertEqual(step, "set_speed_ramp")
        self.assertEqual((args["start_speed"], args["end_speed"]), (0.5, 2.0))


class RecipeParsingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.asset = asset("A")
        self.project = Project(width=1920, height=1080, assets=[self.asset])

    def test_auto_edit_understands_length_portrait_and_title(self) -> None:
        plan = magic.plan(self.project, "自动成片 30 秒 竖屏 标题叫探店三妹")
        step, args = plan.steps[0]
        self.assertEqual(step, "auto_edit")
        self.assertEqual(args["seconds"], 30.0)
        self.assertTrue(args["portrait"])
        self.assertEqual(args["title"], "探店三妹")

    def test_improve_is_recognised_only_when_a_timeline_exists(self) -> None:
        empty = magic.plan(self.project, "帮我优化一下")
        self.assertTrue(empty.empty)
        self.project.clips = [
            shot(self.project, self.asset, 0.0, 0.0, 2.0),
            shot(self.project, self.asset, 2.0, 4.0, 2.0),
        ]
        plan = magic.plan(self.project, "改进一下，收紧到 8 秒")
        self.assertEqual(plan.steps[0][0], "improve_edit")
        self.assertEqual(plan.steps[0][1]["seconds"], 8.0)


if __name__ == "__main__":
    unittest.main()
