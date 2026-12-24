"""自动成片：选镜头、卡节拍、铺时间线（AutoPlanner 的移植）。"""

import subprocess
import unittest
import wave
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from editroom import auto
from editroom.beats import MusicAnalysis, music_analysis
from editroom.model import (
    CLIP_AUDIO,
    CLIP_IMAGE,
    CLIP_TEXT,
    CLIP_VIDEO,
    MediaAsset,
    Project,
)
from editroom.render import find_binary

HAS_FFMPEG = bool(find_binary("ffmpeg"))


def fake_analysis(duration, step=0.25, luma=0.45, sharpness=120.0, motion=0.01, color=0.3, faces=0):
    samples = [
        {
            "time": round(index * step, 3),
            "luma": luma,
            "sharpness": sharpness,
            "motion": motion,
            "color": color,
            "faces": faces,
        }
        for index in range(max(1, int(duration / step)))
    ]
    return {"duration": duration, "step": step, "samples": samples, "aesthetic": 0.2}


def make_asset(directory, name, duration, kind=CLIP_VIDEO, has_audio=True):
    path = Path(directory) / name
    path.write_bytes(b"")
    return MediaAsset(
        id=f"asset-{name}",
        path=str(path),
        name=name,
        duration=duration,
        width=1920 if kind != CLIP_AUDIO else 0,
        height=1080 if kind != CLIP_AUDIO else 0,
        fps=30,
        has_audio=has_audio,
        kind=kind,
    )


class DecideTests(unittest.TestCase):
    def setUp(self):
        self._tmp = TemporaryDirectory(prefix="editroom-auto-")
        self.root = self._tmp.name
        self.project = Project()

    def tearDown(self):
        self._tmp.cleanup()

    def three_clips(self):
        assets = [
            make_asset(self.root, "a.mp4", 20.0),
            make_asset(self.root, "b.mp4", 20.0),
            make_asset(self.root, "c.jpg", 5.0, kind=CLIP_IMAGE, has_audio=False),
        ]
        self.project.assets = list(assets)
        return assets

    def test_every_clip_gets_a_shot(self):
        assets = self.three_clips()
        clips = [(asset, fake_analysis(asset.duration)) for asset in assets]
        decision = auto.decide(self.project, clips, None, auto.Recipe(every=True))
        self.assertIsNotNone(decision)
        used = {shot.asset.id for shot in decision.shots}
        self.assertEqual(used, {asset.id for asset in assets})
        # 同一个素材不连着出两个镜头
        for first, second in zip(decision.shots, decision.shots[1:]):
            self.assertNotEqual(first.asset.id, second.asset.id)

    def test_a_length_they_asked_for_is_respected(self):
        assets = self.three_clips()
        clips = [(asset, fake_analysis(asset.duration)) for asset in assets]
        decision = auto.decide(self.project, clips, None, auto.Recipe(seconds=15.0))
        self.assertIsNotNone(decision)
        self.assertAlmostEqual(decision.length, 15.0, delta=1.5)

    def test_short_footage_is_looped_to_the_length_they_asked_for(self):
        # 三段共 45 秒素材，要 120 秒：素材不够时循环补足，而不是交一段短的。
        assets = self.three_clips()
        clips = [(asset, fake_analysis(asset.duration)) for asset in assets]
        decision = auto.decide(self.project, clips, None, auto.Recipe(seconds=120.0, loop=True))
        self.assertIsNotNone(decision)
        self.assertAlmostEqual(decision.length, 120.0, delta=1.5)
        self.assertGreater(len(decision.shots), 3)

    def test_the_song_sets_the_cut(self):
        assets = self.three_clips()
        song = make_asset(self.root, "Song.mp3", 60.0, kind=CLIP_AUDIO, has_audio=True)
        self.project.assets.append(song)
        beats = [0.5 * index for index in range(1, 240)]
        music = MusicAnalysis(
            bpm=120.0, period=0.5, beats=beats, energy=[0.4] * len(beats), bar_phase=0, duration=60.0
        )
        clips = [(asset, fake_analysis(asset.duration)) for asset in assets]
        decision = auto.decide(self.project, clips, (song, music), auto.Recipe())
        self.assertIsNotNone(decision)
        self.assertIsNotNone(decision.music)
        self.assertAlmostEqual(decision.bpm, 120.0, places=3)
        # 每个镜头都是整拍，总长落在小节线上（4 拍 = 2 秒）
        for shot in decision.shots:
            self.assertAlmostEqual(shot.duration / 0.5, round(shot.duration / 0.5), places=3)
        self.assertAlmostEqual(decision.length % 2.0, 0.0, delta=0.1)
        self.assertEqual(decision.music.asset.id, song.id)
        # 有歌时同期声压到 -16 dB
        self.assertTrue(all(shot.gain_db == -16 for shot in decision.shots if shot.asset.has_audio))

    def test_nothing_to_work_with(self):
        self.assertIsNone(auto.decide(self.project, [], None, auto.Recipe()))
        self.assertIsNone(auto.plan_and_apply(self.project, auto.Recipe()))
        self.assertEqual(self.project.clips, [])


class ApplyTests(unittest.TestCase):
    def setUp(self):
        self._tmp = TemporaryDirectory(prefix="editroom-auto-")
        self.root = self._tmp.name
        self.project = Project()
        self.assets = [
            make_asset(self.root, "a.mp4", 20.0),
            make_asset(self.root, "b.mp4", 20.0),
        ]
        self.project.assets = list(self.assets)

    def tearDown(self):
        self._tmp.cleanup()

    def test_the_cut_is_laid_out_on_the_timeline(self):
        clips = [(asset, fake_analysis(asset.duration)) for asset in self.assets]
        decision = auto.decide(self.project, clips, None, auto.Recipe(title="秋天", every=True))
        self.assertIsNotNone(decision)
        auto.apply(self.project, decision)
        video = self.project.video_tracks()
        audio = self.project.audio_tracks()
        self.assertGreaterEqual(len(video), 2)
        self.assertGreaterEqual(len(audio), 2)
        v1 = self.project.clips_on(video[0].id)
        self.assertEqual(len(v1), len(decision.shots))
        starts = [clip.start for clip in v1]
        self.assertAlmostEqual(starts[0], 0.0, places=3)
        for earlier, later in zip(v1, v1[1:]):
            self.assertAlmostEqual(later.start, earlier.end, places=3)
        self.assertAlmostEqual(v1[-1].fade_out, 0.6, places=3)
        linked = [clip for clip in self.project.clips_on(audio[0].id)]
        self.assertTrue(linked)
        self.assertTrue(all(clip.kind == CLIP_AUDIO and clip.link_id for clip in linked))
        titles = [clip for clip in self.project.clips_on(video[1].id) if clip.kind == CLIP_TEXT]
        self.assertEqual(len(titles), 1)
        self.assertEqual(titles[0].text.text, "秋天")
        self.assertAlmostEqual(titles[0].start, 0.0, places=3)

    def test_plan_and_apply_reads_the_library(self):
        with mock.patch.object(auto, "analyse", side_effect=lambda path, duration, is_image=False: fake_analysis(duration)), \
             mock.patch.object(auto, "music_analysis", return_value=None):
            result = auto.plan_and_apply(self.project, auto.Recipe())
        self.assertIsNotNone(result)
        self.assertGreaterEqual(result["shots"], 2)
        self.assertEqual(result["clips_used"], 2)
        self.assertIn("剪出一段", result["note"])
        self.assertTrue(self.project.clips)

    def test_apply_replaces_what_was_there(self):
        old = auto.Shot(asset=self.assets[0], source=0.0, duration=3.0)
        auto.apply(self.project, auto.Decision(shots=[old]))
        self.assertEqual(len(self.project.clips), 2)  # 画面 + 同期声
        newer = auto.Shot(asset=self.assets[1], source=0.0, duration=2.0)
        auto.apply(self.project, auto.Decision(shots=[newer]))
        self.assertEqual(len(self.project.clips), 2)
        self.assertEqual(self.project.clips[0].asset_id, self.assets[1].id)


@unittest.skipUnless(HAS_FFMPEG, "needs ffmpeg")
class RealMediaTests(unittest.TestCase):
    """真素材走一遍：解码、分析、卡点、铺时间线。"""

    def test_a_click_track_keeps_time(self):
        with TemporaryDirectory(prefix="editroom-auto-beat-") as directory:
            song = Path(directory) / "click.wav"
            rate = 22050
            with wave.open(str(song), "wb") as handle:
                handle.setnchannels(1)
                handle.setsampwidth(2)
                handle.setframerate(rate)
                frames = bytearray()
                for index in range(rate * 16):
                    moment = index / rate
                    loud = 9000 if (moment % 0.5) < 0.03 else 0
                    frames += (loud).to_bytes(2, "little", signed=True)
                handle.writeframes(bytes(frames))
            found = music_analysis(song)
            self.assertIsNotNone(found)
            self.assertAlmostEqual(found.bpm, 120.0, delta=8.0)
            self.assertEqual(len(found.energy), len(found.beats))

    def test_a_cut_is_made_from_real_clips(self):
        with TemporaryDirectory(prefix="editroom-auto-real-") as directory:
            root = Path(directory)
            clip = root / "clip.mp4"
            subprocess.run(
                [
                    find_binary("ffmpeg"),
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-y",
                    "-f",
                    "lavfi",
                    "-i",
                    "testsrc2=size=320x180:rate=24:duration=5",
                    "-c:v",
                    "libx264",
                    "-pix_fmt",
                    "yuv420p",
                    str(clip),
                ],
                check=True,
                capture_output=True,
                timeout=120,
            )
            project = Project()
            project.assets = [
                MediaAsset(
                    id=f"asset-{index}",
                    path=str(clip),
                    name=f"clip{index}.mp4",
                    duration=5.0,
                    width=320,
                    height=180,
                    fps=24,
                    has_audio=False,
                )
                for index in (1, 2)
            ]
            result = auto.plan_and_apply(project, auto.Recipe(every=True))
        self.assertIsNotNone(result)
        self.assertGreaterEqual(result["shots"], 2)
        video = project.clips_on(project.video_tracks()[0].id)
        self.assertGreaterEqual(len(video), 2)
        self.assertGreater(project.duration, 1.0)


if __name__ == "__main__":
    unittest.main()
