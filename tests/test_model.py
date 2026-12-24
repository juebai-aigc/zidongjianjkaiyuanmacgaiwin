import unittest

from editroom.model import (
    CLIP_AUDIO,
    CLIP_SOLID,
    CLIP_TEXT,
    Clip,
    Grade,
    MediaAsset,
    Project,
    Track,
)


def make_asset(duration=10.0, has_audio=True):
    return MediaAsset(
        id="asset-1",
        path="C:/video/source.mp4",
        name="source.mp4",
        duration=duration,
        width=1920,
        height=1080,
        fps=30.0,
        has_audio=has_audio,
    )


class ClipTests(unittest.TestCase):
    def test_trim_head_keeps_source_position(self):
        clip = Clip(asset_id="asset-1", start=0, duration=10, source_start=5)
        clip.trim_head(3)
        self.assertEqual(clip.start, 3)
        self.assertEqual(clip.duration, 7)
        self.assertEqual(clip.source_start, 8)
        self.assertEqual(clip.source_end, 15)

    def test_trim_clamps_fades_like_original(self):
        clip = Clip(asset_id="asset-1", start=0, duration=10, fade_in=4, fade_out=4)
        clip.trim_tail(6)
        self.assertEqual(clip.duration, 6)
        self.assertEqual(clip.fade_in, 4)
        self.assertEqual(clip.fade_out, 2)

    def test_freeze_keeps_source_frame(self):
        clip = Clip(asset_id="asset-1", start=0, duration=4, source_start=2, freeze=True)
        clip.trim_head(1)
        self.assertEqual(clip.source_start, 2)
        self.assertEqual(clip.duration, 3)


class ProjectTests(unittest.TestCase):
    def setUp(self):
        self.project = Project.from_asset(make_asset())

    def test_split_preserves_source(self):
        original = self.project.clips[0]
        created = self.project.split({original.id}, 4)
        self.assertEqual(len(created), 1)
        left, right = self.project.ordered_clips()
        self.assertEqual((left.start, left.duration, left.source_start), (0, 4, 0))
        self.assertEqual((right.start, right.duration, right.source_start), (4, 6, 4))
        self.assertIsNot(left.transform, right.transform)
        self.assertIsNot(left.grade, right.grade)

    def test_split_rejects_cut_too_close_to_edge(self):
        created = self.project.split({self.project.clips[0].id}, 0.001)
        self.assertFalse(created)
        self.assertEqual(len(self.project.clips), 1)

    def test_ripple_delete_closes_gap(self):
        first = self.project.clips[0]
        self.project.split({first.id}, 2)
        middle = self.project.clip_at(3)
        self.project.split({middle.id}, 5)
        middle = self.project.clip_at(3)
        self.project.remove({middle.id}, ripple=True)
        self.assertEqual(len(self.project.clips), 2)
        self.assertEqual(self.project.duration, 7)
        last = self.project.ordered_clips()[-1]
        self.assertEqual(last.start, 2)
        self.assertEqual(last.source_start, 5)
        self.assertEqual(last.source_end, 10)

    def test_lift_delete_keeps_gap(self):
        self.project.split({self.project.clips[0].id}, 2)
        self.project.split({self.project.clip_at(3).id}, 5)
        middle = self.project.clip_at(3)
        self.project.remove({middle.id}, ripple=False)
        self.assertEqual(self.project.duration, 10)
        last = self.project.ordered_clips()[-1]
        self.assertEqual(last.start, 5)

    def test_clip_at_uses_timeline(self):
        self.project.split({self.project.clips[0].id}, 4)
        self.project.remove({self.project.clip_at(2).id}, ripple=True)
        self.assertEqual(self.project.clip_at(1).source_start, 4)
        self.assertEqual(self.project.duration, 6)

    def test_speed_retimes_duration(self):
        clip = self.project.clips[0]
        self.project.set_speed(clip.id, 2.0)
        self.assertEqual(clip.duration, 5)
        self.assertEqual(clip.source_end, 10)
        self.assertAlmostEqual(clip.source_time(2.5), 5.0)

    def test_transition_requires_neighbour(self):
        clip = self.project.clips[0]
        self.project.set_transition(clip.id, "dissolve", 0.5)
        self.assertIsNotNone(clip.transition_in)
        self.project.set_transition(clip.id, "none", 0)
        self.assertIsNone(clip.transition_in)

    def test_snap_and_trim_limits(self):
        self.project.split({self.project.clips[0].id}, 4)
        self.assertIn(4.0, self.project.snap_targets())
        self.assertAlmostEqual(self.project.snap(3.98, 0.1), 4.0)
        low, high = self.project.trim_limit(self.project.ordered_clips()[-1].id, "head")
        self.assertLessEqual(low, 4.0)
        self.assertGreater(high, 4.0)

    def test_detach_audio_creates_linked_clip(self):
        clip = self.project.clips[0]
        linked = self.project.link_audio(clip)
        self.assertEqual(linked.kind, CLIP_AUDIO)
        self.assertEqual(clip.link_id, linked.link_id)
        self.assertEqual(self.project.asset(linked.asset_id).has_audio, True)

    def test_sanitize_drops_orphan_clip(self):
        self.project.clips.append(Clip(asset_id="ghost", start=0, duration=2))
        self.project.clips.append(
            Clip(kind=CLIP_TEXT, start=0, duration=2, track_id=self.project.tracks[0].id)
        )
        self.project.sanitize()
        self.assertEqual(len(self.project.clips), 2)

    def test_generated_clip_and_track(self):
        track = self.project.add_track("video")
        self.assertEqual(len(self.project.video_tracks()), 2)
        self.assertEqual(len(self.project.tracks), 2)
        self.assertEqual(self.project.track(track.id).kind, "video")
        solid = Clip(kind=CLIP_SOLID, start=0, duration=1, track_id=track.id)
        self.project.clips.append(solid)
        self.project.validate()

    def test_grade_clamps(self):
        grade = Grade(exposure=5, contrast=-1, saturation=9).clamped()
        self.assertEqual(grade.exposure, 2.0)
        self.assertEqual(grade.contrast, 0.0)
        self.assertEqual(grade.saturation, 3.0)


if __name__ == "__main__":
    unittest.main()
