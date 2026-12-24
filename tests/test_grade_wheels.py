"""The grade wheels: what they store, and that they reach the FFmpeg graph."""

import unittest

from editroom.model import Grade, MediaAsset, Project
from editroom.export import ExportSettings
from editroom.render import build_render_command


def make_project(grade: Grade) -> Project:
    asset = MediaAsset(
        id="asset-1",
        path="C:/video/source.mp4",
        name="source.mp4",
        duration=10,
        width=1920,
        height=1080,
        fps=30,
        has_audio=True,
    )
    project = Project.from_asset(asset)
    project.clips[0].grade = grade
    return project


class GradeWheelTests(unittest.TestCase):
    def test_a_wheel_makes_the_grade_not_neutral(self):
        self.assertTrue(Grade().is_neutral)
        self.assertFalse(Grade(midtones_x=0.4).is_neutral)
        self.assertFalse(Grade(highlights_y=-0.3).is_neutral)

    def test_wheels_are_clamped(self):
        clamped = Grade(shadows_x=4.0, shadows_y=-4.0, highlights_x=0.5).clamped()
        self.assertAlmostEqual(clamped.shadows_x, 1.0)
        self.assertAlmostEqual(clamped.shadows_y, -1.0)
        self.assertAlmostEqual(clamped.highlights_x, 0.5)

    def test_wheels_reach_the_filter_graph(self):
        project = make_project(Grade(midtones_x=0.5, midtones_y=-0.25))
        plan = build_render_command(project, "out.mp4", ExportSettings(), ffmpeg="ffmpeg")
        graph = plan.argv[plan.argv.index("-filter_complex") + 1]
        self.assertIn("colorbalance=", graph)
        self.assertIn("rm=0.6250", graph)
        self.assertIn("gm=-0.2500", graph)

    def test_a_neutral_grade_adds_no_wheel_filter(self):
        project = make_project(Grade())
        plan = build_render_command(project, "out.mp4", ExportSettings(), ffmpeg="ffmpeg")
        graph = plan.argv[plan.argv.index("-filter_complex") + 1]
        self.assertNotIn("colorbalance=", graph)


if __name__ == "__main__":
    unittest.main()
