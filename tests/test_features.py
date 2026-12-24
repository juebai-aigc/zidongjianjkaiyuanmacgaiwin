import subprocess
import tempfile
import unittest
from pathlib import Path

from editroom.captions import layout, parse_subtitles, split_block, to_srt
from editroom.export import ExportSettings, write_ass
from editroom.model import (
    CaptionBlock,
    CaptionStyle,
    MediaAsset,
    Project,
    starter_axis,
    starter_zoom,
)
from editroom.project_io import load_project, save_project
from editroom.render import build_render_command, find_binary


def make_project(duration=10.0, has_audio=True):
    asset = MediaAsset(
        id="asset-1",
        path="C:/video/source.mp4",
        name="source.mp4",
        duration=duration,
        width=1920,
        height=1080,
        fps=30,
        has_audio=has_audio,
    )
    return Project.from_asset(asset)


def graph_of(plan):
    return plan.argv[plan.argv.index("-filter_complex") + 1]


class RampTests(unittest.TestCase):
    def test_ramp_keeps_footage_and_changes_length(self):
        project = make_project()
        clip = project.clips[0]
        project.split({clip.id}, 5.0)
        clip.duration = 3.0
        footage = clip.source_length
        project.set_ramp(clip.id, 0.5, 2.0)
        self.assertIsNotNone(clip.ramp)
        self.assertAlmostEqual(clip.source_length, footage, places=2)
        self.assertGreater(clip.duration, footage / 1.0)
        self.assertLess(clip.speed_at_source(clip.source_start), 1.0)

    def test_ramp_renders_as_pieces(self):
        project = make_project()
        clip = project.clips[0]
        clip.duration = 2.0
        project.set_ramp(clip.id, 0.4, 1.6)
        plan = build_render_command(project, "out.mp4", ExportSettings(), ffmpeg="ffmpeg")
        graph = graph_of(plan)
        self.assertIn("split=", graph)
        self.assertIn("concat=n=", graph)
        self.assertIn("atempo", graph)

    def test_clear_ramp_restores_speed(self):
        project = make_project()
        clip = project.clips[0]
        clip.duration = 2.0
        project.set_ramp(clip.id, 0.5, 2.0)
        project.clear_ramp(clip.id)
        self.assertIsNone(clip.ramp)
        self.assertAlmostEqual(clip.duration, clip.source_length, places=2)

    def test_speed_change_on_ramped_clip_keeps_footage(self):
        project = make_project()
        clip = project.clips[0]
        clip.duration = 2.0
        project.set_ramp(clip.id, 0.5, 2.0)
        footage = clip.source_length
        project.set_speed(clip.id, 2.0)
        self.assertAlmostEqual(clip.source_length, footage, places=2)


class ZoomMoveTests(unittest.TestCase):
    def test_zoom_interpolates_between_full_frame_and_scale(self):
        transform = make_project().clips[0].transform
        transform.scale = 1.6
        transform.zoom_move = starter_zoom("in", 4.0)
        self.assertAlmostEqual(transform.at(0.0).scale, 1.0, places=3)
        self.assertAlmostEqual(transform.at(4.0).scale, 1.6, places=3)
        middle = transform.at(0.5).scale
        self.assertGreater(middle, 1.0)
        self.assertLess(middle, 1.6)

    def test_axis_move_pans(self):
        transform = make_project().clips[0].transform
        transform.x = 0.3
        transform.x_move = starter_axis("in", 0.0, 4.0)
        self.assertAlmostEqual(transform.at(0.0).x, 0.0, places=3)
        self.assertAlmostEqual(transform.at(4.0).x, 0.3, places=3)

    def test_animated_transform_renders_pieces(self):
        project = make_project()
        clip = project.clips[0]
        clip.duration = 2.0
        clip.transform.scale = 1.4
        clip.transform.zoom_move = starter_zoom("inOut", 2.0)
        plan = build_render_command(project, "out.mp4", ExportSettings(), ffmpeg="ffmpeg")
        self.assertIn("split=", graph_of(plan))
        self.assertGreater(graph_of(plan).count("scale="), 4)


class CaptionTests(unittest.TestCase):
    SAMPLE = (
        "1\n"
        "00:00:01,000 --> 00:00:03,000\n"
        "你好，世界\n\n"
        "2\n"
        "00:00:04,500 --> 00:00:06,000\n"
        "<i>第二句</i>\n"
    )

    def test_parse_srt(self):
        blocks = parse_subtitles(self.SAMPLE)
        self.assertEqual(len(blocks), 2)
        self.assertAlmostEqual(blocks[0].start, 1.0, places=3)
        self.assertEqual(blocks[1].text, "第二句")

    def test_parse_vtt(self):
        text = "WEBVTT\n\n00:01.000 --> 00:02.000\nhello\n"
        blocks = parse_subtitles(text)
        self.assertEqual(len(blocks), 1)
        self.assertAlmostEqual(blocks[0].start, 1.0, places=3)

    def test_split_long_cue(self):
        block = CaptionBlock(0.0, 6.0, "这是一句很长很长的话，需要被拆成若干条更容易阅读的字幕来显示")
        parts = split_block(block)
        self.assertGreater(len(parts), 1)
        self.assertAlmostEqual(parts[-1].end, 6.0, places=2)
        for part in parts:
            self.assertLessEqual(len(part.text), 30)

    def test_layout_removes_overlap(self):
        blocks = layout([CaptionBlock(0, 2, "甲"), CaptionBlock(1.5, 3, "乙")])
        self.assertLessEqual(blocks[0].end, blocks[1].start + 1e-6)

    def test_srt_roundtrip(self):
        blocks = parse_subtitles(self.SAMPLE)
        again = parse_subtitles(to_srt(blocks))
        self.assertEqual([b.text for b in again], [b.text for b in blocks])

    def test_burn_in_filter_and_ass_file(self):
        project = make_project()
        project.set_captions([CaptionBlock(1.0, 2.5, "测试字幕")])
        plan = build_render_command(project, "out.mp4", ExportSettings(), ffmpeg="ffmpeg")
        self.assertIn("ass=filename=", graph_of(plan))
        self.assertEqual(len(plan.temp_files), 1)
        text = Path(plan.temp_files[0]).read_text(encoding="utf-8")
        self.assertIn("Dialogue:", text)
        self.assertIn("测试字幕", text)
        for temporary in plan.temp_files:
            Path(temporary).unlink()

    def test_hidden_captions_not_burned(self):
        project = make_project()
        project.set_captions([CaptionBlock(0.5, 1.5, "隐藏")])
        project.captions_hidden = True
        plan = build_render_command(project, "out.mp4", ExportSettings(), ffmpeg="ffmpeg")
        self.assertNotIn("ass=", graph_of(plan))

    def test_ass_style_position(self):
        style = CaptionStyle(size=0.08, y=0.8)
        with tempfile.TemporaryDirectory() as directory:
            path = write_ass([CaptionBlock(0, 1, "甲")], style, 1920, 1080, Path(directory) / "a.ass")
            text = path.read_text(encoding="utf-8")
        self.assertIn("PlayResY: 1080", text)
        self.assertIn("pos(960,864)", text)


class VoiceTests(unittest.TestCase):
    def test_voice_isolation_filters(self):
        project = make_project()
        project.clips[0].enhance = "voice"
        plan = build_render_command(project, "out.mp4", ExportSettings(), ffmpeg="ffmpeg")
        self.assertIn("anlmdn", graph_of(plan))
        self.assertIn("acompressor", graph_of(plan))

    def test_denoise_filters(self):
        project = make_project()
        project.clips[0].enhance = "denoise"
        plan = build_render_command(project, "out.mp4", ExportSettings(), ffmpeg="ffmpeg")
        self.assertIn("afftdn", graph_of(plan))


class ProjectRoundTripTests(unittest.TestCase):
    def test_saves_ramp_zoom_and_captions(self):
        project = make_project()
        clip = project.clips[0]
        clip.duration = 2.0
        project.set_ramp(clip.id, 0.5, 2.0)
        clip.transform.scale = 1.5
        clip.transform.zoom_move = starter_zoom("in", 2.0)
        clip.transform.x_move = starter_axis("out", 0.2, 2.0)
        clip.enhance = "voice"
        project.set_captions([CaptionBlock(0.5, 1.5, "字幕")])
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "project.room"
            save_project(project, path)
            loaded = load_project(path)
        clone = loaded.clips[0]
        self.assertIsNotNone(clone.ramp)
        self.assertAlmostEqual(clone.ramp.start_speed, 0.5, places=4)
        self.assertIsNotNone(clone.transform.zoom_move)
        self.assertIsNotNone(clone.transform.x_move)
        self.assertEqual(clone.enhance, "voice")
        self.assertEqual(loaded.captions[0].text, "字幕")


HAS_FFMPEG = bool(find_binary("ffmpeg") and find_binary("ffprobe"))


def make_click_track(directory: Path, interval: float = 0.5, duration: float = 4.0) -> Path:
    path = directory / "click.wav"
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
            f"aevalsrc=0.6*sin(2*PI*900*t)*exp(-60*mod(t\\,{interval})):s=44100:d={duration}",
            "-ac",
            "1",
            str(path),
        ],
        check=True,
        capture_output=True,
        timeout=90,
    )
    return path


@unittest.skipUnless(HAS_FFMPEG, "FFmpeg is required")
class BeatTests(unittest.TestCase):
    def test_detects_clicks(self):
        from editroom.beats import detect_beats

        with tempfile.TemporaryDirectory() as directory:
            source = make_click_track(Path(directory))
            beats = detect_beats(source)
        self.assertGreaterEqual(len(beats), 6)
        gaps = [b - a for a, b in zip(beats, beats[1:])]
        self.assertTrue(all(0.3 < gap < 0.7 for gap in gaps), gaps)

    def test_cut_to_beat_splits_clips(self):
        from editroom.beats import cut_to_beat

        project = make_project()
        before = len(project.clips)
        made = cut_to_beat(project, [0.5, 1.0, 1.5, 2.0, 2.5])
        self.assertEqual(made, 5)
        self.assertEqual(len(project.clips), before + 5)
        starts = sorted(clip.start for clip in project.clips)
        for beat in [0.5, 1.0, 1.5, 2.0, 2.5]:
            self.assertTrue(any(abs(start - beat) < 0.01 for start in starts))


if __name__ == "__main__":
    unittest.main()
