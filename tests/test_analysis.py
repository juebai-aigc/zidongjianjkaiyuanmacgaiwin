"""Picture analysis: brightness, focus, motion, colour, best moments and the look-at grid."""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication

from editroom import analysis
from editroom.analysis import analyse, features, look_at, moments, percentile, scorer
from editroom.render import find_binary

HAS_FFMPEG = bool(find_binary("ffmpeg"))


def flat_samples(lumas, sharpness=100.0, motion=0.0, color=0.3):
    return {
        "duration": float(len(lumas)) * 1.0,
        "step": 1.0,
        "samples": [
            {
                "time": float(index),
                "luma": luma,
                "sharpness": sharpness,
                "motion": motion,
                "color": color,
                "faces": 0,
            }
            for index, luma in enumerate(lumas)
        ],
    }


class ScoringTests(unittest.TestCase):
    def test_measure_reports_no_faces_on_an_empty_frame(self):
        from PySide6.QtGui import QImage

        image = QImage(160, 90, QImage.Format.Format_RGB32)
        image.fill(0)
        sample, _ = analysis.measure(image, 1.0, 0, None)
        self.assertEqual(sample.faces, 0)

    def test_percentile(self):
        self.assertEqual(percentile([1.0, 2.0, 3.0, 4.0], 0.0), 1.0)
        self.assertEqual(percentile([1.0, 2.0, 3.0, 4.0], 1.0), 4.0)
        self.assertEqual(percentile([], 0.5), 0.0)

    def test_a_well_exposed_sharp_moment_beats_a_dark_soft_one(self):
        samples = flat_samples([0.1, 0.45, 0.5]).get("samples")
        samples[0]["sharpness"] = 5.0
        samples[1]["sharpness"] = 100.0
        samples[2]["sharpness"] = 100.0
        score = scorer(samples)
        self.assertGreater(score(samples[1]), score(samples[0]))

    def test_shaky_footage_is_penalised(self):
        samples = flat_samples([0.45] * 10).get("samples")
        samples[5]["motion"] = 0.5
        score = scorer(samples)
        self.assertLess(score(samples[5]), score(samples[0]))

    def test_moments_do_not_overlap_and_come_best_first(self):
        data = flat_samples([0.1, 0.45, 0.45, 0.2, 0.5, 0.5])
        data["samples"][4]["sharpness"] = 400.0
        picked = moments(data, limit=6.0, length=2.0, count=2)
        self.assertTrue(picked)
        self.assertLessEqual(len(picked), 2)
        self.assertGreaterEqual(picked[0]["end"], picked[0]["start"])
        for index, first in enumerate(picked):
            for second in picked[index + 1 :]:
                self.assertTrue(first["end"] <= second["start"] or first["start"] >= second["end"])

    def test_features_describe_the_picture(self):
        dark = flat_samples([0.1, 0.1, 0.1])
        dark["samples"][0]["color"] = 0.02
        self.assertIn("昏暗", features(dark))
        bright = flat_samples([0.8, 0.8, 0.8])
        self.assertIn("明亮", features(bright))
        moving = flat_samples([0.45, 0.45, 0.45], motion=0.2)
        self.assertIn("运动", features(moving))
        faces = flat_samples([0.5, 0.5, 0.5], motion=0.01)
        for sample in faces["samples"]:
            sample["faces"] = 2
        tags = features(faces)
        self.assertIn("有人物", tags)
        self.assertIn("特写", tags)
        night = flat_samples([0.15, 0.15, 0.15], motion=0.01)
        self.assertIn("夜景", features(night))
        self.assertEqual(features({"samples": []}), [])


class AestheticTests(unittest.TestCase):
    """没有 ONNX 模型时的启发式美学分（mac 的系统美学模型在 Windows 上的替代）。"""

    def test_no_model_means_no_onnx_score(self):
        from editroom import aesthetics

        self.assertFalse(aesthetics.model_path())
        self.assertFalse(aesthetics.available())
        self.assertIsNone(aesthetics.score_image(None))

    def test_heuristic_stays_in_range(self):
        from editroom import aesthetics

        self.assertEqual(aesthetics.heuristic([]), 0.0)
        best = flat_samples([0.45] * 3, sharpness=900.0, motion=0.01, color=0.6)
        for sample in best["samples"]:
            sample["faces"] = 3
        worst = flat_samples([0.02] * 3, sharpness=0.0, motion=0.4, color=0.0)
        self.assertGreaterEqual(aesthetics.heuristic(best["samples"]), -1.0)
        self.assertLessEqual(aesthetics.heuristic(best["samples"]), 1.0)
        self.assertGreater(aesthetics.heuristic(best["samples"]), aesthetics.heuristic(worst["samples"]))

    def test_a_face_lifts_the_score(self):
        from editroom import aesthetics

        plain = flat_samples([0.45] * 3, sharpness=200.0)
        with_face = flat_samples([0.45] * 3, sharpness=200.0)
        for sample in with_face["samples"]:
            sample["faces"] = 2
        self.assertGreater(
            aesthetics.heuristic(with_face["samples"]), aesthetics.heuristic(plain["samples"])
        )


@unittest.skipUnless(HAS_FFMPEG, "FFmpeg is required")
class AnalysisTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_a_video_is_measured_frame_by_frame(self):
        with tempfile.TemporaryDirectory(prefix="editroom-analyse-") as directory:
            video = Path(directory) / "clip.mp4"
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
                    "testsrc2=size=160x90:rate=24:duration=3",
                    "-c:v",
                    "libx264",
                    "-pix_fmt",
                    "yuv420p",
                    str(video),
                ],
                check=True,
                capture_output=True,
                timeout=90,
            )
            found = analyse(video, 3.0)
            self.assertIsNotNone(found)
            samples = found["samples"]
            self.assertGreaterEqual(len(samples), 8)
            self.assertTrue(all(0.0 <= sample["luma"] <= 1.0 for sample in samples))
            self.assertTrue(all(sample["sharpness"] >= 0 for sample in samples))
            self.assertTrue(any(sample["motion"] > 0 for sample in samples[1:]))
            self.assertAlmostEqual(samples[0]["motion"], 0.0, places=3)
            picks = moments(found, 3.0, 1.0, 2)
            self.assertTrue(picks)
            self.assertTrue(all(0.0 <= pick["start"] < 3.0 for pick in picks))
            self.assertIn("aesthetic", found)
            self.assertLessEqual(abs(found["aesthetic"]), 1.0)

    def test_analysis_is_cached(self):
        with tempfile.TemporaryDirectory(prefix="editroom-analyse-") as directory:
            video = Path(directory) / "clip.mp4"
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
                    "testsrc2=size=160x90:rate=24:duration=1",
                    "-c:v",
                    "libx264",
                    "-pix_fmt",
                    "yuv420p",
                    str(video),
                ],
                check=True,
                capture_output=True,
                timeout=90,
            )
            first = analyse(video, 1.0)
            second = analyse(video, 1.0)
            self.assertEqual(first, second)
            cache = analysis._cache_path(video)
            self.assertTrue(cache.is_file())

    def test_a_photo_is_one_sample(self):
        with tempfile.TemporaryDirectory(prefix="editroom-analyse-") as directory:
            photo = Path(directory) / "still.jpg"
            image = QImage(64, 36, QImage.Format.Format_RGB32)
            image.fill(QColor("#808080"))
            self.assertTrue(image.save(str(photo), "JPEG"))
            found = analyse(photo, 5.0, is_image=True)
            self.assertIsNotNone(found)
            self.assertEqual(len(found["samples"]), 1)
            self.assertAlmostEqual(found["samples"][0]["luma"], 0.5, delta=0.05)

    def test_look_at_makes_a_grid_with_times(self):
        with tempfile.TemporaryDirectory(prefix="editroom-analyse-") as directory:
            video = Path(directory) / "clip.mp4"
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
                    "testsrc2=size=160x90:rate=24:duration=2",
                    "-c:v",
                    "libx264",
                    "-pix_fmt",
                    "yuv420p",
                    str(video),
                ],
                check=True,
                capture_output=True,
                timeout=90,
            )
            grid = look_at(video, [0.25, 0.75, 1.25, 1.75], columns=2, tile=160)
            self.assertIsNotNone(grid)
            self.assertTrue(grid.is_file())
            image = QImage(str(grid))
            self.assertEqual((image.width(), image.height()), (320, 320))

    def test_missing_file_is_not_analysed(self):
        self.assertIsNone(analyse(Path("C:/nope/missing.mp4"), 3.0))
        self.assertIsNone(look_at(Path("C:/nope/missing.mp4"), [0.5]))


if __name__ == "__main__":
    unittest.main()
