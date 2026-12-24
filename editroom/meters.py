"""Audio levels for the track and output meters, read from the waveform peaks at the
playhead — no hook into the audio itself (port of Editroom/Engine/Meters.swift).

Values are dBFS: the level with a falling release, the recent peak, and whether the signal
has reached 0 dB.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from time import monotonic

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QWidget

from .model import CLIP_AUDIO
from .render import clip_contributes_audio
from .waveform import PEAKS_PER_SECOND

FLOOR = -60.0
PEAK_HOLD = 0.5
RELEASE = 4.0
PEAK_FALL = 2.0

METER_LOW = QColor("#D9D9D6")
METER_SNAP = QColor("#FFD640")
METER_ALERT = QColor("#FF5A3C")
METER_WELL = QColor("#2A2A2A")


def db(linear: float) -> float:
    return max(FLOOR, 20.0 * math.log10(linear)) if linear > 0 else FLOOR


def power_db(power: float) -> float:
    """The output reading sums the tracks' power, so it's 10·log₁₀ (as on the Mac)."""
    return max(FLOOR, 10.0 * math.log10(power)) if power > 0 else FLOOR


def linear(gain_db: float) -> float:
    return math.pow(10.0, gain_db / 20.0)


@dataclass
class Reading:
    level: float = FLOOR
    peak: float = FLOOR
    clipped: bool = False

    def differs(self, other: "Reading") -> bool:
        return (
            abs(self.level - other.level) > 0.2
            or abs(self.peak - other.peak) > 0.2
            or self.clipped != other.clipped
        )


def fade_gain(clip, time: float) -> float:
    """The clip's own fade at a time on the timeline (port of Clip.fadeGain)."""
    if clip.fade_in > 0.0 and time < clip.start + clip.fade_in:
        return max(0.0, (time - clip.start) / clip.fade_in)
    if clip.fade_out > 0.0 and time > clip.end - clip.fade_out:
        return max(0.0, (clip.end - time) / clip.fade_out)
    return 1.0


class Meters:
    """Track and output readings, advanced by one display frame at a time."""

    def __init__(self) -> None:
        self.tracks: dict[str, Reading] = {}
        self.master = Reading()
        self._hold: dict[str, float] = {}
        self._master_hold = 0.0
        self._zeroed = True
        self._stopped = True

    def update(self, project, waveforms: dict, time: float, playing: bool) -> bool:
        """Advance the meters; True when anything moved (so the views can repaint)."""
        if not playing:
            if self._zeroed:
                return False
            self._zeroed = True
            self._stopped = True
            self.tracks = {track.id: Reading() for track in project.audio_tracks()}
            self.master = Reading()
            self._hold.clear()
            self._master_hold = 0.0
            return True
        self._zeroed = False
        self._stopped = False
        now = monotonic()

        # One pass over the audio clips under the playhead, rather than tracks × clips.
        any_solo = any(track.solo for track in project.audio_tracks())
        audible: dict[str, float] = {}
        for track in project.audio_tracks():
            if not track.muted and (not any_solo or track.solo):
                audible[track.id] = linear(track.gain_db)

        levels: dict[str, float] = {}
        loose_power = 0.0
        for clip in project.clips:
            if not (clip.start <= time < clip.end):
                continue
            if not clip_contributes_audio(project, clip):
                continue
            peaks = waveforms.get(clip.asset_id)
            if not peaks:
                continue
            source = clip.source_time(time)
            speed = max(clip.speed_at_source(source), 0.01)
            hi = min(len(peaks) - 1, int(source * PEAKS_PER_SECOND))
            lo = max(0, int((source - 0.03 * speed) * PEAKS_PER_SECOND))
            if hi < lo:
                continue
            peak = max(peaks[lo : hi + 1])
            value = peak * linear(clip.gain_db) * fade_gain(clip, time)
            if clip.kind == CLIP_AUDIO:
                if clip.track_id in audible:
                    levels[clip.track_id] = max(levels.get(clip.track_id, 0.0), value)
                continue
            # A video's own sound has no track meter of its own: it only shows on the output.
            track = project.track(clip.track_id)
            if track is not None and not track.muted:
                loose_power += value * value

        changed = False
        power = loose_power
        readings: dict[str, Reading] = {}
        for track in project.audio_tracks():
            value = levels.get(track.id, 0.0) * audible.get(track.id, 0.0)
            power += value * value
            reading, hold = self._advance(
                self.tracks.get(track.id, Reading()),
                db(value),
                self._hold.get(track.id, 0.0),
                now,
            )
            self._hold[track.id] = hold
            readings[track.id] = reading
            if reading.differs(self.tracks.get(track.id, Reading())):
                changed = True
        if readings.keys() != self.tracks.keys():
            changed = True
        self.tracks = readings

        master, self._master_hold = self._advance(
            self.master, power_db(power), self._master_hold, now
        )
        if master.differs(self.master):
            changed = True
        self.master = master
        return changed

    def reset(self) -> None:
        """Straight to empty, as when playback stops."""
        self.tracks = {}
        self.master = Reading()
        self._hold.clear()
        self._master_hold = 0.0
        self._zeroed = True
        self._stopped = True

    def _advance(self, old: Reading, reading: float, hold: float, now: float):
        if self._stopped:
            return Reading(), hold
        level = max(reading, max(FLOOR, old.level - RELEASE))
        if reading >= old.peak:
            peak = reading
            hold = now + PEAK_HOLD
        elif now > hold:
            peak = max(FLOOR, old.peak - PEAK_FALL)
        else:
            peak = old.peak
        return Reading(level=level, peak=peak, clipped=reading >= -0.1), hold


def paint_meter(painter: QPainter, rect: QRectF, reading: Reading) -> None:
    """A segmented meter: lit to the level, with the recent peak one segment above."""
    span = max(3, int(rect.height()))
    step = rect.height() / span

    def position(value: float) -> int:
        return int(span * (max(FLOOR, value) - FLOOR) / -FLOOR)

    lit = position(reading.level)
    peak_index = max(0, position(reading.peak) - 1)
    for index in range(span):
        segment_db = FLOOR * (index + 0.5) / span
        on = index < lit or (index == peak_index and reading.peak > FLOOR + 0.5)
        if not on:
            colour = METER_WELL
        elif segment_db > -3.0:
            colour = METER_ALERT
        elif segment_db > -12.0:
            colour = METER_SNAP
        else:
            colour = METER_LOW
        painter.fillRect(
            QRectF(rect.left(), rect.bottom() - (index + 1) * step, rect.width(), max(1.0, step)),
            colour,
        )


class LevelMeterWidget(QWidget):
    """The output level beside the transport: one bar for the whole mix."""

    def __init__(self, meters: Meters | None = None, parent=None) -> None:
        super().__init__(parent)
        self.meters = meters
        self.setFixedSize(9, 26)
        self.setToolTip("输出电平（dBFS）")

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt API
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        reading = self.meters.master if self.meters is not None else Reading()
        paint_meter(painter, QRectF(2, 0, 5, self.height()), reading)

