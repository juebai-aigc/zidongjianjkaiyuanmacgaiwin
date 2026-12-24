"""Fade shapes: the model's curves, the inspector's picker and what the render asks FFmpeg for."""

import json
import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from editroom.inspector import Inspector
from editroom.model import (
    CLIP_AUDIO,
    FADE_CURVES,
    Clip,
    MediaAsset,
    Project,
    fade_curve,
)
from editroom.project_io import load_project, save_project
from editroom.export import ExportSettings
from editroom.render import build_render_command

from tests.test_render import filters_of, make_project


class FadeCurveModelTests(unittest.TestCase):
    def test_curves_run_from_zero_to_one(self):
        for curve in FADE_CURVES:
            self.assertAlmostEqual(fade_curve(curve, 0.0), 0.0, places=6)
            self.assertAlmostEqual(fade_curve(curve, 1.0), 1.0, places=6)
            self.assertGreater(fade_curve(curve, 0.5), 0.0)

    def test_each_shape_follows_its_name(self):
        self.assertAlmostEqual(fade_curve("linear", 0.25), 0.25)
        # Exponential holds back, logarithmic rushes out, the S curve sits between.
        self.assertLess(fade_curve("ease_in", 0.5), 0.5)
        self.assertGreater(fade_curve("ease_out", 0.5), 0.5)
        self.assertAlmostEqual(fade_curve("smooth", 0.25), 0.15625)
        self.assertAlmostEqual(fade_curve("smooth", 0.5), 0.5)

    def test_progress_is_clamped(self):
        self.assertEqual(fade_curve("linear", -2.0), 0.0)
        self.assertEqual(fade_curve("linear", 3.0), 1.0)
        self.assertEqual(fade_curve("not-a-curve", 0.4), 0.4)

    def test_unknown_curve_falls_back_to_linear(self):
        clip = Clip(fade_in=1.0, fade_in_curve="wobble")
        clip.sanitize()
        self.assertEqual(clip.fade_in_curve, "linear")

    def test_fades_survive_a_save_and_load(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            asset = MediaAsset(
                id="asset-1",
                path=str(root / "source.mp4"),
                name="source.mp4",
                duration=4,
                width=1920,
                height=1080,
                fps=30,
                has_audio=True,
            )
            project = Project.from_asset(asset)
            clip = project.clips[0]
            clip.fade_in = 1.0
            clip.fade_out = 0.5
            clip.fade_in_curve = "smooth"
            clip.fade_out_curve = "ease_out"
            path = root / "cut.room"
            save_project(project, path)
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(data["clips"][0]["fade_in_curve"], "smooth")
            loaded = load_project(path)
            self.assertEqual(loaded.clips[0].fade_in_curve, "smooth")
            self.assertEqual(loaded.clips[0].fade_out_curve, "ease_out")

    def test_older_saves_read_as_linear(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path = root / "cut.room"
            path.write_text(
                json.dumps(
                    {
                        "version": 5,
                        "canvas": {"width": 1920, "height": 1080, "fps": 30},
                        "tracks": [{"id": "t1", "kind": "video", "name": "V1"}],
                        "clips": [
                            {"id": "c1", "start": 0, "duration": 1, "track_id": "t1", "kind": "text"}
                        ],
                        "assets": [],
                    }
                ),
                encoding="utf-8",
            )
            loaded = load_project(path)
            self.assertEqual(loaded.clips[0].fade_in_curve, "linear")
            self.assertEqual(loaded.clips[0].fade_out_curve, "linear")


class FadeRenderTests(unittest.TestCase):
    def test_linear_fades_stay_a_plain_fade(self):
        project = make_project()
        project.clips[0].fade_in = 0.5
        project.clips[0].fade_out = 0.5
        graph = filters_of(build_render_command(project, "out.mp4", ExportSettings(), ffmpeg="ffmpeg").argv)
        self.assertIn("fade=t=in:st=0:d=0.500000:alpha=1", graph)
        self.assertIn("fade=t=out:st=", graph)
        self.assertNotIn("geq=", graph)

    def test_a_curved_fade_is_drawn_as_an_alpha_expression(self):
        project = make_project(has_audio=False)
        clip = project.clips[0]
        clip.duration = 4.0
        clip.fade_in = 1.0
        clip.fade_in_curve = "smooth"
        graph = filters_of(build_render_command(project, "out.mp4", ExportSettings(), ffmpeg="ffmpeg").argv)
        self.assertIn("geq=", graph)
        self.assertIn("clip(T/1.000000,0,1)", graph)
        self.assertIn("concat=n=", graph)
        self.assertNotIn("fade=t=in", graph)

    def test_both_ends_curved_are_joined_back_together(self):
        project = make_project(has_audio=False)
        clip = project.clips[0]
        clip.duration = 4.0
        clip.fade_in = 1.0
        clip.fade_out = 1.0
        clip.fade_in_curve = "ease_in"
        clip.fade_out_curve = "ease_out"
        graph = filters_of(build_render_command(project, "out.mp4", ExportSettings(), ffmpeg="ffmpeg").argv)
        self.assertIn("split=3", graph)
        self.assertIn("concat=n=3", graph)
        self.assertEqual(graph.count("geq="), 2)

    def test_audio_fades_take_the_curve_too(self):
        project = make_project()
        clip = project.clips[0]
        clip.kind = CLIP_AUDIO
        clip.fade_in = 0.5
        clip.fade_in_curve = "ease_in"
        graph = filters_of(build_render_command(project, "out.wav", ExportSettings(format="wav"), ffmpeg="ffmpeg").argv)
        self.assertIn("afade=t=in:st=0:d=0.500000:curve=cub", graph)

    def test_linear_audio_fades_ask_for_the_straight_shape(self):
        project = make_project()
        project.clips[0].fade_out = 0.5
        graph = filters_of(build_render_command(project, "out.wav", ExportSettings(format="wav"), ffmpeg="ffmpeg").argv)
        self.assertIn("afade=t=out:st=", graph)
        self.assertIn("curve=tri", graph)


class FadeInspectorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        asset = MediaAsset(
            id="asset-1",
            path=str(Path(tempfile.gettempdir()) / "inspector-fade.mp4"),
            name="source.mp4",
            duration=6,
            width=1920,
            height=1080,
            fps=30,
            has_audio=True,
        )
        self.project = Project.from_asset(asset)
        self.clip = self.project.clips[0]
        self.clip.fade_in = 1.0
        self.inspector = Inspector()
        self.inspector.refresh(self.project, self.clip.id)
        self.addCleanup(self.inspector.deleteLater)

    def test_buttons_show_the_clips_curves(self):
        self.assertEqual(self.inspector.video_fade_in_curve.curve, "linear")
        self.assertTrue(self.inspector.video_fade_in_curve.active)
        self.assertFalse(self.inspector.video_fade_out_curve.active)

    def test_picking_a_curve_edits_the_clip(self):
        edits = []
        self.inspector.beginEdit.connect(lambda: edits.append("begin"))
        self.inspector.changed.connect(lambda: edits.append("changed"))
        self.inspector._pick_fade_curve(True, "smooth")
        self.assertEqual(self.clip.fade_in_curve, "smooth")
        self.assertEqual(edits, ["begin", "changed"])
        self.inspector.refresh(self.project, self.clip.id)
        self.assertEqual(self.inspector.video_fade_in_curve.curve, "smooth")
        self.assertEqual(self.inspector.audio_fade_in_curve.curve, "smooth")

    def test_a_fade_that_is_off_is_drawn_quiet(self):
        self.clip.fade_in = 0.0
        self.inspector.refresh(self.project, self.clip.id)
        self.assertFalse(self.inspector.video_fade_in_curve.active)
        self.clip.fade_in = 1.0
        self.inspector.refresh(self.project, self.clip.id)
        self.assertTrue(self.inspector.video_fade_in_curve.active)


if __name__ == "__main__":
    unittest.main()
