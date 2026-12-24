import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QColor, QPixmap
from PySide6.QtWidgets import QApplication

from editroom import thumbs
from editroom.filmstrip import Filmstrip, step_for
from editroom.render import find_binary
from editroom.thumbs import frame, frame_grid, thumbnail
from editroom.waveform import PEAKS_PER_SECOND, cache_dir, peaks_for

HAS_FFMPEG = bool(find_binary("ffmpeg"))


def make_tone(directory: Path, seconds: float = 1.0) -> Path:
    path = directory / "tone.wav"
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
            f"sine=frequency=440:sample_rate=44100:duration={seconds}",
            str(path),
        ],
        check=True,
        capture_output=True,
        timeout=60,
    )
    return path


class WaveformTests(unittest.TestCase):
    def test_missing_file_has_no_peaks(self):
        self.assertEqual(peaks_for("C:/no/such/file.mp4"), [])

    @unittest.skipUnless(HAS_FFMPEG, "FFmpeg is required")
    def test_peaks_of_a_tone(self):
        with tempfile.TemporaryDirectory(prefix="editroom-wave-") as directory:
            tone = make_tone(Path(directory))
            peaks = peaks_for(tone)
            self.assertTrue(peaks)
            self.assertAlmostEqual(len(peaks), PEAKS_PER_SECOND, delta=PEAKS_PER_SECOND * 0.2)
            self.assertGreater(max(peaks), 0.1)
            self.assertTrue(all(0.0 <= value <= 1.0 for value in peaks))
            cached = list(cache_dir().glob("*.json"))
            self.assertTrue(cached)

    @unittest.skipUnless(HAS_FFMPEG, "FFmpeg is required")
    def test_second_read_comes_from_the_cache(self):
        with tempfile.TemporaryDirectory(prefix="editroom-wave-") as directory:
            tone = make_tone(Path(directory))
            first = peaks_for(tone)
            second = peaks_for(tone)
            self.assertEqual(first, second)


class ThumbnailTests(unittest.TestCase):
    def test_missing_and_audio_have_no_thumbnail(self):
        self.assertIsNone(thumbnail("C:/no/such/clip.mp4"))
        with tempfile.TemporaryDirectory(prefix="editroom-thumb-") as directory:
            audio = Path(directory) / "sound.wav"
            audio.write_bytes(b"stub")
            self.assertIsNone(thumbnail(audio))

    @unittest.skipUnless(HAS_FFMPEG, "FFmpeg is required")
    def test_video_thumbnail_is_a_jpeg(self):
        with tempfile.TemporaryDirectory(prefix="editroom-thumb-") as directory:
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
            shot = thumbnail(video)
            self.assertIsNotNone(shot)
            self.assertTrue(shot.is_file())
            self.assertGreater(shot.stat().st_size, 100)
            self.assertEqual(thumbnail(video), shot)

    @unittest.skipUnless(HAS_FFMPEG, "FFmpeg is required")
    def test_filmstrip_frames_are_cached_per_time(self):
        with tempfile.TemporaryDirectory(prefix="editroom-frame-") as directory:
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
            early = frame(video, 0.25)
            late = frame(video, 1.75)
            self.assertIsNotNone(early)
            self.assertIsNotNone(late)
            self.assertNotEqual(early, late)
            self.assertEqual(frame(video, 0.25), early)
            # Times on the same grid cell reuse one frame, as on the Mac.
            self.assertEqual(frame(video, 0.26), early)
            self.assertEqual(frame_grid(0.26), frame_grid(0.25))


class FilmstripTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_step_keeps_tiles_a_thumbnail_wide(self):
        self.assertAlmostEqual(step_for(1.0, 100.0, 100.0), 1.0)
        self.assertAlmostEqual(step_for(0.5, 100.0, 100.0), 0.5)
        self.assertAlmostEqual(step_for(4.0, 50.0, 100.0), 8.0)

    def test_frames_arrive_from_the_background_thread(self):
        with tempfile.TemporaryDirectory(prefix="editroom-film-") as directory:
            jpeg = Path(directory) / "frame.jpg"
            canvas = QPixmap(8, 8)
            canvas.fill(QColor("#336699"))
            self.assertTrue(canvas.save(str(jpeg), "JPEG"))
            strip = Filmstrip()
            with mock.patch.object(thumbs, "frame", return_value=jpeg):
                self.assertIsNone(strip.image("asset-1", "C:/video/source.mp4", 1.0))
                deadline = time.time() + 5
                arrived = False
                while time.time() < deadline and not arrived:
                    arrived = strip.poll()
                    time.sleep(0.01)
                self.assertTrue(arrived)
                shot = strip.image("asset-1", "C:/video/source.mp4", 1.0)
            self.assertIsNotNone(shot)
            self.assertFalse(shot.isNull())
            self.assertEqual(shot.width(), 8)

    def test_missing_frame_is_remembered_and_not_asked_again(self):
        strip = Filmstrip()
        with mock.patch.object(thumbs, "frame", return_value=None) as maker:
            self.assertIsNone(strip.image("asset-1", "C:/video/source.mp4", 2.0))
            deadline = time.time() + 5
            while time.time() < deadline and not strip.poll():
                time.sleep(0.01)
            self.assertIsNone(strip.image("asset-1", "C:/video/source.mp4", 2.0))
            self.assertEqual(maker.call_count, 1)

    def test_project_change_forgets_frames(self):
        strip = Filmstrip()
        strip._images[("asset-1", 1.0)] = None
        strip.clear()
        self.assertEqual(strip._images, {})


if __name__ == "__main__":
    unittest.main()
