import subprocess
import tempfile
import unittest
from pathlib import Path

from editroom.export import ExportSettings, export_media
from editroom.media import media_files_in, probe_media
from editroom.model import CLIP_TEXT, Clip, Project, TextSpec
from editroom.render import build_render_command, find_binary

HAS_FFMPEG = bool(find_binary("ffmpeg") and find_binary("ffprobe"))


def make_source(directory: Path, name: str = "source.mp4", duration: float = 3.0, audio: bool = True) -> Path:
    path = directory / name
    command = [
        find_binary("ffmpeg"),
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-f",
        "lavfi",
        "-i",
        f"testsrc2=size=160x90:rate=24:duration={duration}",
    ]
    if audio:
        command += ["-f", "lavfi", "-i", f"sine=frequency=1000:sample_rate=44100:duration={duration}"]
        command += ["-c:a", "aac", "-shortest"]
    command += ["-c:v", "libx264", "-pix_fmt", "yuv420p", str(path)]
    subprocess.run(command, check=True, capture_output=True, timeout=90)
    return path


@unittest.skipUnless(HAS_FFMPEG, "FFmpeg is required")
class IntegrationTests(unittest.TestCase):
    def test_split_ripple_delete_and_export(self):
        with tempfile.TemporaryDirectory(prefix="editroom-int-") as directory:
            source = make_source(Path(directory))
            project = Project.from_asset(probe_media(source))
            project.split({project.clips[0].id}, 1.0)
            project.split({project.clip_at(1.5).id}, 2.0)
            project.remove({project.clip_at(1.5).id}, ripple=True)
            output = Path(directory) / "edited.mp4"
            export_media(project, output, ExportSettings(height=180, loudness=None, preset="ultrafast"))
            exported = probe_media(output)
            self.assertAlmostEqual(exported.duration, 2.0, delta=0.12)
            self.assertEqual((exported.width, exported.height), (320, 180))
            self.assertTrue(exported.has_audio)

    def test_grade_text_and_transition_render(self):
        with tempfile.TemporaryDirectory(prefix="editroom-int-") as directory:
            source = make_source(Path(directory), duration=4.0)
            project = Project.from_asset(probe_media(source))
            project.split({project.clips[0].id}, 2.0)
            left, right = project.ordered_clips()
            project.set_transition(right.id, "dissolve", 0.4)
            left.grade.saturation = 1.4
            left.grade.temperature = 0.3
            project.clips.append(
                Clip(
                    kind=CLIP_TEXT,
                    start=0.5,
                    duration=1.5,
                    track_id=project.tracks[0].id,
                    text=TextSpec(text="Editroom 测试", size=0.12),
                )
            )
            output = Path(directory) / "styled.mp4"
            export_media(project, output, ExportSettings(height=180, loudness=None, preset="ultrafast"))
            exported = probe_media(output)
            self.assertAlmostEqual(exported.duration, 3.6, delta=0.15)
            self.assertGreater(output.stat().st_size, 1000)

    def test_multi_track_overlay_export(self):
        with tempfile.TemporaryDirectory(prefix="editroom-int-") as directory:
            source = make_source(Path(directory))
            project = Project.from_asset(probe_media(source))
            project.clips[0].duration = 2.0
            track = project.add_track("video")
            overlay = Clip(asset_id=project.assets[0].id, start=0.5, duration=1.0, track_id=track.id)
            overlay.transform.scale = 0.4
            overlay.transform.x = 0.3
            project.clips.append(overlay)
            output = Path(directory) / "overlay.mp4"
            export_media(project, output, ExportSettings(height=180, loudness=None, preset="ultrafast"))
            self.assertTrue(output.is_file())
            self.assertAlmostEqual(probe_media(output).duration, 2.0, delta=0.15)

    def test_wav_export(self):
        with tempfile.TemporaryDirectory(prefix="editroom-int-") as directory:
            source = make_source(Path(directory))
            project = Project.from_asset(probe_media(source))
            output = Path(directory) / "audio.wav"
            export_media(project, output, ExportSettings(format="wav"))
            self.assertTrue(output.is_file())
            self.assertAlmostEqual(probe_media(output).duration, 3.0, delta=0.2)

    def test_parameters_reach_ffmpeg(self):
        with tempfile.TemporaryDirectory(prefix="editroom-int-") as directory:
            source = make_source(Path(directory))
            project = Project.from_asset(probe_media(source))
            plan = build_render_command(project, "out.mp4", ExportSettings(height=720))
            self.assertIn("-filter_complex", plan.argv)
            self.assertEqual((plan.width, plan.height), (1280, 720))

    def test_ramp_zoom_captions_and_voice_export(self):
        from editroom.model import CaptionBlock, starter_zoom

        with tempfile.TemporaryDirectory(prefix="editroom-int-") as directory:
            source = make_source(Path(directory), duration=4.0)
            project = Project.from_asset(probe_media(source))
            clip = project.clips[0]
            clip.duration = 3.0
            project.set_ramp(clip.id, 0.5, 2.0)
            clip.transform.scale = 1.3
            clip.transform.zoom_move = starter_zoom("in", 3.0)
            clip.enhance = "voice"
            project.set_captions([CaptionBlock(0.2, 1.4, "速度曲线字幕")])
            output = Path(directory) / "ramp.mp4"
            export_media(project, output, ExportSettings(height=180, loudness=None, preset="ultrafast"))
            self.assertTrue(output.is_file())
            exported = probe_media(output)
            self.assertAlmostEqual(exported.duration, clip.duration, delta=0.25)
            self.assertGreater(output.stat().st_size, 1000)


class FolderScanTests(unittest.TestCase):
    def test_media_files_are_listed_in_order(self):
        with tempfile.TemporaryDirectory(prefix="editroom-folder-") as directory:
            root = Path(directory)
            (root / "a.mp4").write_bytes(b"stub")
            (root / "b.WAV").write_bytes(b"stub")
            (root / "notes.txt").write_text("skip me", encoding="utf-8")
            (root / ".hidden.mp4").write_bytes(b"stub")
            (root / "sub").mkdir()
            (root / "sub" / "c.png").write_bytes(b"stub")
            names = [path.name for path in media_files_in(root)]
            self.assertEqual(names, ["a.mp4", "b.WAV", "c.png"])

    def test_missing_folder_is_empty(self):
        self.assertEqual(media_files_in(Path("C:/no/such/folder")), [])


class ColourTagTests(unittest.TestCase):
    def test_pixel_depths(self):
        from editroom.media import bit_depth_of

        self.assertEqual(bit_depth_of("yuv420p"), 8)
        self.assertEqual(bit_depth_of("yuv420p10le"), 10)
        self.assertEqual(bit_depth_of("yuv422p12le"), 12)
        self.assertEqual(bit_depth_of("gbrp16le"), 16)
        self.assertEqual(bit_depth_of("nv12"), 8)

    def test_hdr_transfers(self):
        from editroom.model import HDR_TRANSFERS, MediaAsset

        def asset(transfer):
            return MediaAsset(
                path="C:/v.mp4", name="v.mp4", duration=1, width=2, height=2, fps=30,
                has_audio=False, transfer=transfer,
            )

        self.assertTrue(asset("arib-std-b67").is_hdr)
        self.assertTrue(asset("smpte2084").is_hdr)
        self.assertFalse(asset("bt709").is_hdr)
        self.assertEqual(HDR_TRANSFERS, ("smpte2084", "arib-std-b67"))


if __name__ == "__main__":
    unittest.main()
