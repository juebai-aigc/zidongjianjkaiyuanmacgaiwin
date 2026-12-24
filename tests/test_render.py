import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from editroom.export import (
    ExportSettings,
    load_export_settings,
    remembered_export_dir,
    remember_export_dir,
    save_export_settings,
    write_fcpxml,
)
from editroom.media import format_time, parse_frame_rate, parse_time
from editroom.model import CLIP_TEXT, Clip, MediaAsset, Project, TextSpec
from editroom.render import build_render_command


def make_project(has_audio=True):
    asset = MediaAsset(
        id="asset-1",
        path="C:/video/source.mp4",
        name="source.mp4",
        duration=10,
        width=1920,
        height=1080,
        fps=30,
        has_audio=has_audio,
    )
    return Project.from_asset(asset)


def filters_of(command):
    return command[command.index("-filter_complex") + 1]


class MediaHelperTests(unittest.TestCase):
    def test_parse_frame_rate(self):
        self.assertAlmostEqual(parse_frame_rate("30000/1001"), 29.97003, places=4)
        self.assertEqual(parse_frame_rate("0/0"), 30)

    def test_format_time(self):
        self.assertEqual(format_time(61.234), "00:01:01.234")
        self.assertEqual(format_time(61.234, False), "00:01:01")

    def test_parse_time(self):
        self.assertAlmostEqual(parse_time("01:02.5"), 62.5)
        self.assertEqual(parse_time("bad"), None)


class RenderCommandTests(unittest.TestCase):
    def test_single_clip_keeps_input_trim(self):
        project = make_project()
        plan = build_render_command(project, "out.mp4", ExportSettings(), ffmpeg="ffmpeg")
        argv = plan.argv
        self.assertTrue(plan.has_audio)
        self.assertIn("-ss", argv)
        self.assertLess(argv.index("-ss"), argv.index("-i"))
        self.assertIn("libx264", argv)
        self.assertIn("yuv420p", argv)
        self.assertEqual(argv[-1], "out.mp4")

    def test_two_clips_concatenate(self):
        project = make_project()
        project.split({project.clips[0].id}, 4)
        plan = build_render_command(project, "out.mp4", ExportSettings(), ffmpeg="ffmpeg")
        graph = filters_of(plan.argv)
        self.assertIn("concat=n=2:v=1:a=0", graph)
        self.assertEqual(plan.argv.count("-i"), 2)

    def test_silent_project_has_no_audio_map(self):
        project = make_project(has_audio=False)
        plan = build_render_command(project, "out.mp4", ExportSettings(), ffmpeg="ffmpeg")
        self.assertFalse(plan.has_audio)
        self.assertIn("-an", plan.argv)
        self.assertNotIn("aac", plan.argv)

    def test_transition_uses_xfade(self):
        project = make_project()
        project.split({project.clips[0].id}, 4)
        right = project.ordered_clips()[1]
        project.set_transition(right.id, "dissolve", 0.5)
        plan = build_render_command(project, "out.mp4", ExportSettings(), ffmpeg="ffmpeg")
        self.assertIn("xfade=transition=fade", filters_of(plan.argv))
        self.assertAlmostEqual(plan.duration, 9.5, places=3)

    def test_overlay_track_is_composited(self):
        project = make_project()
        track = project.add_track("video")
        project.clips.append(
            Clip(asset_id="asset-1", start=0, duration=2, track_id=track.id)
        )
        plan = build_render_command(project, "out.mp4", ExportSettings(), ffmpeg="ffmpeg")
        self.assertIn("overlay=", filters_of(plan.argv))

    def test_text_clip_uses_drawtext(self):
        project = make_project()
        track = project.tracks[0]
        project.clips.append(
            Clip(
                kind=CLIP_TEXT,
                start=10,
                duration=2,
                track_id=track.id,
                text=TextSpec(text="你好:世界", size=0.1),
            )
        )
        plan = build_render_command(project, "out.mp4", ExportSettings(), ffmpeg="ffmpeg")
        graph = filters_of(plan.argv)
        self.assertIn("drawtext", graph)
        self.assertIn("你好\\:世界", graph)

    def test_audio_gain_and_equalizer(self):
        project = make_project()
        clip = project.clips[0]
        clip.gain_db = -6
        clip.eq.bass = 4
        clip.fade_in = 0.5
        plan = build_render_command(project, "out.mp4", ExportSettings(), ffmpeg="ffmpeg")
        graph = filters_of(plan.argv)
        self.assertIn("volume=-6.000dB", graph)
        self.assertIn("equalizer=f=100", graph)
        self.assertIn("afade=t=in", graph)

    def test_loudness_normalisation(self):
        project = make_project()
        plan = build_render_command(
            project, "out.mp4", ExportSettings(loudness=-16.0), ffmpeg="ffmpeg"
        )
        self.assertIn("loudnorm=I=-16.0", filters_of(plan.argv))

    def test_range_only_trims_output(self):
        project = make_project()
        project.in_point = 2.0
        project.out_point = 6.0
        plan = build_render_command(
            project, "out.mp4", ExportSettings(range_only=True), ffmpeg="ffmpeg"
        )
        self.assertIn("trim=start=2.000000", filters_of(plan.argv))
        self.assertAlmostEqual(plan.duration, 4.0, places=3)

    def test_wav_export_maps_audio_only(self):
        project = make_project()
        plan = build_render_command(
            project, "out.wav", ExportSettings(format="wav"), ffmpeg="ffmpeg"
        )
        self.assertTrue(plan.audio_only)
        self.assertIn("pcm_s16le", plan.argv)
        self.assertNotIn("libx264", plan.argv)

    def test_hevc_and_height_preset(self):
        project = make_project()
        plan = build_render_command(
            project, "out.mp4", ExportSettings(codec="hevc", height=720), ffmpeg="ffmpeg"
        )
        self.assertIn("libx265", plan.argv)
        self.assertEqual((plan.width, plan.height), (1280, 720))

    def test_range_rejects_empty_timeline(self):
        project = Project()
        with self.assertRaises(Exception):
            build_render_command(project, "out.mp4", ExportSettings(), ffmpeg="ffmpeg")


class FcpxmlTests(unittest.TestCase):
    def test_writes_spine_with_offsets(self):
        project = make_project()
        project.split({project.clips[0].id}, 4)
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "out.fcpxml"
            write_fcpxml(project, output)
            root = ET.parse(output).getroot()
            clips = root.findall(".//asset-clip") + root.findall(".//video")
            self.assertEqual(len(clips), 2)
            self.assertEqual(clips[1].get("offset"), "120/30s")
            self.assertEqual(clips[1].get("start"), "120/30s")
            self.assertEqual(root.get("version"), "1.10")

    def test_text_and_lanes_are_exported(self):
        project = make_project(has_audio=False)
        upper = project.add_track("video")
        project.clips.append(
            Clip(
                kind=CLIP_TEXT,
                start=1.0,
                duration=2.0,
                track_id=upper.id,
                text=TextSpec(text="标题"),
            )
        )
        audio_track = project.add_track("audio")
        project.clips.append(
            Clip(
                kind="audio",
                asset_id=project.assets[0].id,
                start=0.0,
                duration=2.0,
                track_id=audio_track.id,
            )
        )
        project.markers.append(1.5)
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "out.fcpxml"
            write_fcpxml(project, output)
            root = ET.parse(output).getroot()
            titles = root.findall(".//title")
            self.assertEqual(len(titles), 1)
            self.assertEqual(titles[0].get("lane"), "1")
            self.assertIn("标题", titles[0].get("name"))
            audio = root.findall(".//asset-clip") + root.findall(".//audio")
            self.assertTrue(any(clip.get("lane") == "-1" for clip in audio))
            self.assertTrue(root.findall(".//marker"))
            self.assertIsNotNone(root.find(".//sequence"))


class ExportMemoryTests(unittest.TestCase):
    def test_settings_roundtrip(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "export.json"
            settings = ExportSettings(
                format="wav",
                codec="hevc",
                quality="web",
                height=720,
                include_audio=False,
                include_captions=False,
                loudness=-16.0,
            )
            save_export_settings(settings, path)
            data = load_export_settings(path)
            self.assertEqual(data["format"], "wav")
            self.assertEqual(data["codec"], "hevc")
            self.assertEqual(data["height"], 720)
            self.assertAlmostEqual(data["loudness"], -16.0)
            self.assertFalse(data["include_audio"])

    def test_only_known_keys_are_written(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "export.json"
            save_export_settings(ExportSettings(), path)
            data = load_export_settings(path)
            self.assertNotIn("preset", data)
            self.assertIn("format", data)

    def test_export_directory_is_remembered_when_it_still_exists(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "export.json"
            folder = Path(directory) / "out"
            folder.mkdir()
            remember_export_dir(folder, path)
            self.assertEqual(remembered_export_dir(path), folder)
            folder.rmdir()
            self.assertIsNone(remembered_export_dir(path))

    def test_broken_file_falls_back_to_defaults(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "export.json"
            path.write_text("not json", encoding="utf-8")
            self.assertEqual(load_export_settings(path), {})
            self.assertIsNone(remembered_export_dir(path))


if __name__ == "__main__":
    unittest.main()
