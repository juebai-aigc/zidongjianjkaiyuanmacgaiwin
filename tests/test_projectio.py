import tempfile
import unittest
from pathlib import Path

from editroom.model import Clip, MediaAsset, Project, TextSpec
from editroom.project_io import load_project, missing_assets, relocate_asset, save_project


def build_project(media: Path) -> Project:
    asset = MediaAsset(
        id="asset-1",
        path=str(media),
        name=media.name,
        duration=10,
        width=1920,
        height=1080,
        fps=30,
        has_audio=True,
    )
    project = Project.from_asset(asset)
    project.name = "测试项目"
    project.split({project.clips[0].id}, 4)
    left, right = project.ordered_clips()
    left.grade.saturation = 1.5
    left.transform.scale = 0.8
    right.speed = 2.0
    right.duration = 3.0
    right.gain_db = -3
    project.set_transition(right.id, "wipe", 0.4)
    project.clips.append(
        Clip(kind="text", start=0, duration=2, track_id=project.tracks[0].id, text=TextSpec(text="标题"))
    )
    solid = Clip(kind="solid", start=6, duration=1, track_id=project.tracks[0].id)
    solid.color = "#1A2B3C"
    project.clips.append(solid)
    project.markers.append(1.5)
    project.hdr = True
    project.assets[0].transfer = "arib-std-b67"
    project.assets[0].primaries = "bt2020"
    project.assets[0].bit_depth = 10
    return project


class ProjectIoTests(unittest.TestCase):
    def test_roundtrip_keeps_clip_settings(self):
        with tempfile.TemporaryDirectory(prefix="editroom-io-") as directory:
            root = Path(directory)
            media = root / "clip.mp4"
            media.write_bytes(b"stub")
            project = build_project(media)
            path = save_project(project, root / "demo.editroom.json")
            restored = load_project(path)
            self.assertEqual(restored.name, "测试项目")
            self.assertEqual(len(restored.clips), 4)
            video = [clip for clip in restored.clips if clip.kind == "video"]
            self.assertAlmostEqual(video[0].grade.saturation, 1.5)
            self.assertAlmostEqual(video[0].transform.scale, 0.8)
            self.assertAlmostEqual(video[1].speed, 2.0)
            self.assertAlmostEqual(video[1].gain_db, -3)
            self.assertEqual(video[1].transition_in.kind, "wipe")
            text = [clip for clip in restored.clips if clip.kind == "text"][0]
            self.assertEqual(text.text.text, "标题")
            solid = [clip for clip in restored.clips if clip.kind == "solid"][0]
            self.assertEqual(solid.color, "#1A2B3C")
            self.assertEqual(restored.markers, [1.5])
            self.assertTrue(restored.hdr)
            self.assertEqual(restored.assets[0].transfer, "arib-std-b67")
            self.assertEqual(restored.assets[0].bit_depth, 10)

    def test_relative_path_survives_move(self):
        with tempfile.TemporaryDirectory(prefix="editroom-io-") as directory:
            root = Path(directory)
            media = root / "media" / "clip.mp4"
            media.parent.mkdir()
            media.write_bytes(b"stub")
            project = build_project(media)
            save_project(project, root / "demo.editroom.json")
            loaded = load_project(root / "demo.editroom.json")
            self.assertEqual(Path(loaded.assets[0].path), media.resolve())

    def test_missing_assets_and_relocate(self):
        with tempfile.TemporaryDirectory(prefix="editroom-io-") as directory:
            root = Path(directory)
            media = root / "clip.mp4"
            media.write_bytes(b"stub")
            project = build_project(media)
            path = save_project(project, root / "demo.editroom.json")
            media.unlink()
            loaded = load_project(path)
            self.assertEqual(len(missing_assets(loaded)), 1)
            replacement = root / "other.mp4"
            replacement.write_bytes(b"stub")
            self.assertTrue(relocate_asset(loaded, loaded.assets[0].id, replacement))
            self.assertEqual(missing_assets(loaded), [])

    def test_media_folders_roundtrip(self):
        with tempfile.TemporaryDirectory(prefix="editroom-io-") as directory:
            root = Path(directory)
            media = root / "clip.mp4"
            media.write_bytes(b"stub")
            folder = root / "素材"
            folder.mkdir()
            project = build_project(media)
            project.media_folders.append(str(folder))
            path = save_project(project, root / "demo.editroom.json")
            restored = load_project(path)
            self.assertEqual(restored.media_folders, [str(folder)])


if __name__ == "__main__":
    unittest.main()
