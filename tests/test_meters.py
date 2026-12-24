"""Audio meters: levels read from the waveform peaks under the playhead."""

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QRectF
from PySide6.QtGui import QPainter, QPixmap
from PySide6.QtWidgets import QApplication

from editroom.meters import FLOOR, Reading, Meters, paint_meter
from editroom.model import CLIP_AUDIO, Clip, MediaAsset, Project


def make_project(peaks: float = 0.5, duration: float = 10.0):
    project = Project()
    project.assets.append(
        MediaAsset(
            id="asset-1",
            name="music.wav",
            path="C:/audio/music.wav",
            kind=CLIP_AUDIO,
            duration=duration,
            width=0,
            height=0,
            fps=0,
            has_audio=True,
        )
    )
    track = project.add_track("audio")
    project.clips.append(
        Clip(asset_id="asset-1", kind=CLIP_AUDIO, start=0.0, duration=duration, track_id=track.id)
    )
    waveforms = {"asset-1": [peaks] * int(duration * 125)}
    return project, track, waveforms


class MeterTests(unittest.TestCase):
    def test_levels_follow_the_peaks(self):
        project, track, waveforms = make_project(0.5)
        meters = Meters()
        meters.update(project, waveforms, 1.0, True)
        self.assertAlmostEqual(meters.tracks[track.id].level, -6.02, places=1)
        self.assertAlmostEqual(meters.master.level, -6.02, places=1)
        self.assertFalse(meters.tracks[track.id].clipped)

    def test_full_scale_signal_lights_the_clip_indicator(self):
        project, track, waveforms = make_project(1.0)
        meters = Meters()
        meters.update(project, waveforms, 1.0, True)
        self.assertTrue(meters.tracks[track.id].clipped)
        self.assertClose(meters.tracks[track.id].level, 0.0, 0.3)

    def test_stopping_empties_every_meter(self):
        project, track, waveforms = make_project(1.0)
        meters = Meters()
        meters.update(project, waveforms, 1.0, True)
        self.assertGreater(meters.master.level, FLOOR)
        self.assertTrue(meters.update(project, waveforms, 1.0, False))
        self.assertEqual(meters.master.level, FLOOR)
        self.assertEqual(meters.tracks[track.id].level, FLOOR)
        self.assertFalse(meters.tracks[track.id].clipped)
        self.assertFalse(meters.update(project, waveforms, 1.0, False))

    def test_muted_track_is_silent(self):
        project, track, waveforms = make_project(0.5)
        track.muted = True
        meters = Meters()
        meters.update(project, waveforms, 1.0, True)
        self.assertEqual(meters.tracks[track.id].level, FLOOR)
        self.assertEqual(meters.master.level, FLOOR)

    def test_solo_silences_the_other_tracks(self):
        project, first, waveforms = make_project(0.5)
        second = project.add_track("audio")
        project.clips.append(
            Clip(asset_id="asset-1", kind=CLIP_AUDIO, start=0.0, duration=10.0, track_id=second.id)
        )
        first.solo = True
        meters = Meters()
        meters.update(project, waveforms, 1.0, True)
        self.assertGreater(meters.tracks[first.id].level, FLOOR)
        self.assertEqual(meters.tracks[second.id].level, FLOOR)

    def test_track_gain_scales_the_level(self):
        project, track, waveforms = make_project(0.5)
        track.gain_db = -6.0
        meters = Meters()
        meters.update(project, waveforms, 1.0, True)
        self.assertClose(meters.tracks[track.id].level, -12.02, 0.2)

    def test_clip_gain_and_fades_scale_the_level(self):
        project, track, waveforms = make_project(0.5)
        clip = project.clips[0]
        clip.gain_db = -6.0
        clip.fade_in = 4.0
        meters = Meters()
        meters.update(project, waveforms, 2.0, True)
        self.assertClose(meters.tracks[track.id].level, -18.04, 0.3)

    def test_playhead_outside_every_clip_is_silent(self):
        project, track, waveforms = make_project(0.5)
        meters = Meters()
        meters.update(project, waveforms, 20.0, True)
        self.assertEqual(meters.tracks[track.id].level, FLOOR)

    def test_release_falls_instead_of_jumping(self):
        project, track, waveforms = make_project(0.5)
        loud = [1.0] * 625 + [0.0] * 625
        waveforms = {"asset-1": loud}
        meters = Meters()
        meters.update(project, waveforms, 1.0, True)
        first = meters.tracks[track.id].level
        meters.update(project, waveforms, 8.0, True)
        self.assertAlmostEqual(meters.tracks[track.id].level, first - 4.0, delta=0.4)

    def test_peak_holds_then_falls(self):
        project, track, waveforms = make_project(0.5)
        loud = [1.0] * 625 + [0.0] * 625
        meters = Meters()
        meters.update(project, {"asset-1": loud}, 1.0, True)
        peak = meters.tracks[track.id].peak
        self.assertAlmostEqual(peak, 0.0, delta=0.3)
        meters.update(project, {"asset-1": loud}, 8.0, True)
        self.assertGreaterEqual(meters.tracks[track.id].peak, peak - 0.2)

    def test_no_waveform_means_silence(self):
        project, track, _ = make_project(0.5)
        meters = Meters()
        meters.update(project, {}, 1.0, True)
        self.assertEqual(meters.master.level, FLOOR)
        self.assertEqual(meters.tracks[track.id].level, FLOOR)

    def assertClose(self, value, expected, delta):
        self.assertAlmostEqual(value, expected, delta=delta)


class MeterPaintTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_a_loud_meter_lights_more_segments(self):
        def lit(reading):
            canvas = QPixmap(8, 40)
            canvas.fill()
            painter = QPainter(canvas)
            paint_meter(painter, QRectF(0, 0, 8, 40), reading)
            painter.end()
            image = canvas.toImage()
            return sum(
                1
                for y in range(image.height())
                if image.pixelColor(4, y).lightness() > 90
            )

        quiet = lit(Reading(level=-30.0, peak=-30.0))
        loud = lit(Reading(level=-3.0, peak=-3.0))
        self.assertGreater(loud, quiet)
        self.assertGreater(quiet, 0)


if __name__ == "__main__":
    unittest.main()
