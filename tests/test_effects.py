import subprocess
import tempfile
import unittest
from pathlib import Path

from editroom import effects
from editroom.export import ExportSettings, export_media
from editroom.media import probe_media
from editroom.model import (
    ChromaKey,
    Clip,
    ClipBlend,
    ClipMask,
    FilmGrain,
    HueSaturation,
    HueShift,
    Levels,
    Project,
    Shadow,
)
from editroom.project_io import load_project, _clip_from, project_to_dict
from editroom.render import build_render_command, find_binary

HAS_FFMPEG = bool(find_binary("ffmpeg") and find_binary("ffprobe"))


def make_project():
    from editroom.model import MediaAsset

    asset = MediaAsset(
        id="asset-1",
        path="C:/video/source.mp4",
        name="source.mp4",
        duration=10,
        width=1920,
        height=1080,
        fps=30,
        has_audio=False,
    )
    return Project.from_asset(asset)


def graph_of(plan):
    return plan.argv[plan.argv.index("-filter_complex") + 1]


def make_source(directory: Path, name="source.mp4", duration=2.0) -> Path:
    path = directory / name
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
            f"testsrc2=size=320x180:rate=24:duration={duration}",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            str(path),
        ],
        check=True,
        capture_output=True,
        timeout=90,
    )
    return path


def frame_at(path: Path, width: int, height: int, time: float = 0.5) -> bytes:
    return subprocess.run(
        [
            find_binary("ffmpeg"),
            "-hide_banner",
            "-loglevel",
            "error",
            "-ss",
            f"{time:.3f}",
            "-i",
            str(path),
            "-frames:v",
            "1",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "-",
        ],
        check=True,
        capture_output=True,
        timeout=60,
    ).stdout


def pixel(data: bytes, width: int, x: int, y: int) -> tuple[int, int, int]:
    index = (y * width + x) * 3
    return data[index], data[index + 1], data[index + 2]


class HueSaturationTests(unittest.TestCase):
    def test_master_hue_shift_turns_red_green(self):
        shifted = effects.adjust((1.0, 0.0, 0.0), HueSaturation(shifts={"master": HueShift(hue=120)}))
        self.assertLess(shifted[0], 0.2)
        self.assertGreater(shifted[1], 0.8)

    def test_master_saturation_takes_colour_out(self):
        shifted = effects.adjust((0.8, 0.2, 0.2), HueSaturation(shifts={"master": HueShift(saturation=-100)}))
        self.assertAlmostEqual(shifted[0], shifted[1], places=3)
        self.assertAlmostEqual(shifted[1], shifted[2], places=3)

    def test_a_range_only_moves_colours_near_its_hue(self):
        reds = HueSaturation(shifts={"reds": HueShift(hue=60)})
        self.assertAlmostEqual(effects.adjust((0.2, 0.8, 0.2), reds)[1], 0.8, places=3)
        moved = effects.adjust((0.9, 0.1, 0.1), reds)
        self.assertGreater(moved[1], 0.3)

    def test_neutral_hue_saturation_does_nothing(self):
        hue_saturation = HueSaturation(shifts={"reds": HueShift(), "master": HueShift()})
        self.assertTrue(hue_saturation.is_neutral)
        self.assertEqual(effects.cube_path(hue_saturation, None), None)


class LevelsTests(unittest.TestCase):
    def test_black_and_white_are_spread_out(self):
        levels = Levels(black=50.0, white=200.0)
        stretched = effects.apply_levels((50 / 255, 0.25, 200 / 255), levels)
        self.assertAlmostEqual(stretched[0], 0.0, places=3)
        self.assertAlmostEqual(stretched[2], 1.0, places=3)
        self.assertGreater(stretched[1], 0.0)
        self.assertLess(stretched[1], 0.6)

    def test_gamma_lifts_the_midtones(self):
        levels = Levels(midtones=2.0)
        self.assertGreater(effects.apply_levels((0.5, 0.5, 0.5), levels)[0], 0.5)
        # Photoshop's middle line sits nearer black, which is what lifts the midtones.
        self.assertLess(levels.mid_point, 127.5)

    def test_neutral_levels_have_no_table(self):
        self.assertTrue(Levels().is_neutral)


@unittest.skipUnless(HAS_FFMPEG, "FFmpeg is required")
class TableAndMaskFilesTests(unittest.TestCase):
    def test_cube_is_written_once(self):
        hue_saturation = HueSaturation(shifts={"master": HueShift(saturation=50)})
        path = effects.cube_path(hue_saturation, Levels(black=10))
        self.assertIsNotNone(path)
        self.assertTrue(Path(path).is_file())
        self.assertEqual(effects.cube_path(hue_saturation, Levels(black=10)), path)
        text = Path(path).read_text(encoding="utf-8")
        self.assertIn("LUT_3D_SIZE 32", text)
        values = [line for line in text.splitlines() if line and not line.startswith("#") and not line.startswith("LUT")]
        self.assertEqual(len(values), 32 ** 3)

    def test_mask_image_is_cached_per_size(self):
        mask = ClipMask(width=0.5, height=0.4, corners=30, feather=20)
        first = effects.mask_image(mask, 320, 180)
        self.assertTrue(Path(first).is_file())
        self.assertEqual(effects.mask_image(mask, 320, 180), first)
        self.assertNotEqual(effects.mask_image(mask, 640, 360), first)

    def test_mask_image_keeps_the_inside_white(self):
        mask = ClipMask(width=0.5, height=0.5)
        path = Path(effects.mask_image(mask, 320, 180))
        data = subprocess.run(
            [
                find_binary("ffmpeg"),
                "-hide_banner",
                "-loglevel",
                "error",
                "-i",
                str(path),
                "-frames:v",
                "1",
                "-f",
                "rawvideo",
                "-pix_fmt",
                "gray",
                "-",
            ],
            check=True,
            capture_output=True,
        ).stdout
        self.assertEqual(len(data), 320 * 180)
        self.assertGreater(data[90 * 320 + 160], 200)
        self.assertLess(data[2 * 320 + 2], 20)
        # The mask is the shape it says: 0.5 x 0.5 of the frame, centred.
        self.assertGreater(data[90 * 320 + 200], 200)
        self.assertLess(data[90 * 320 + 250], 20)
        self.assertLess(data[20 * 320 + 160], 20)

    def test_mask_rotation_turns_the_shape(self):
        straight = Path(effects.mask_image(ClipMask(width=0.9, height=0.2), 320, 180))
        turned = Path(effects.mask_image(ClipMask(width=0.9, height=0.2, rotation=90), 320, 180))

        def read(path: Path) -> bytes:
            return subprocess.run(
                [
                    find_binary("ffmpeg"), "-hide_banner", "-loglevel", "error", "-i", str(path),
                    "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "gray", "-",
                ],
                check=True,
                capture_output=True,
            ).stdout

        flat, upright = read(straight), read(turned)
        # A wide rectangle covers the middle of its row; turned a quarter, it covers the middle column.
        self.assertGreater(flat[90 * 320 + 300], 200)
        self.assertLess(upright[90 * 320 + 300], 20)
        self.assertGreater(upright[170 * 320 + 160], 200)


class EffectArgumentTests(unittest.TestCase):
    def test_blend_filter_matches_modes(self):
        self.assertEqual(effects.blend_filter("screen", 100), "blend=all_mode=screen")
        self.assertIn("all_opacity=0.5000", effects.blend_filter("multiply", 50))
        self.assertIsNone(effects.blend_filter("normal", 100))
        self.assertIn("clip(A+B-1,0,1)", effects.blend_filter("linearBurn", 100))

    def test_grain_arguments_grow_with_amount(self):
        light = effects.grain_arguments(FilmGrain(amount=20))
        heavy = effects.grain_arguments(FilmGrain(amount=90))
        self.assertIn("c0s=", light)
        self.assertNotEqual(light, heavy)

    def test_chroma_key_uses_the_screen_colour(self):
        self.assertIn("0x00FF00", effects.chroma_key_filter(ChromaKey()))
        self.assertIn("0x0000FF", effects.chroma_key_filter(ChromaKey(blue=True)))

    def test_shadow_offset_follows_the_angle(self):
        shadow = Shadow(distance=10, blur=10)
        self.assertEqual(shadow.offset(1.0), (0.0, 10.0))
        right = Shadow(distance=10, angle=90)
        self.assertAlmostEqual(right.offset(1.0)[0], 10.0, places=6)

    def test_mask_shadow_is_derived_from_its_strength(self):
        mask = ClipMask(shadow=0.0)
        self.assertIsNone(mask.shadow_spec())
        spec = ClipMask(shadow=100.0).shadow_spec()
        self.assertIsNotNone(spec)
        self.assertAlmostEqual(spec.opacity, 0.8, places=3)
        self.assertGreater(spec.blur, 12)


class EffectModelTests(unittest.TestCase):
    def test_sanitize_clamps_effects(self):
        clip = Clip()
        clip.mask = ClipMask(width=-3, feather=900, corners=180, shadow=500)
        clip.green_screen = ChromaKey(threshold=900, feather=-4)
        clip.grain = FilmGrain(amount=140, size=-2)
        clip.blend = ClipBlend(mode="nonsense", opacity=400)
        clip.levels = Levels(black=250, white=100)
        clip.hue_saturation = HueSaturation(shifts={"master": HueShift(hue=400), "bogus": HueShift(hue=5)})
        clip.sanitize()
        self.assertGreater(clip.mask.width, 0)
        self.assertLessEqual(clip.mask.feather, 200)
        self.assertLessEqual(clip.mask.corners, 100)
        self.assertEqual(clip.green_screen.threshold, 100)
        self.assertEqual(clip.grain.amount, 100)
        self.assertLessEqual(clip.grain.size, 100)
        self.assertEqual(clip.blend.mode, "normal")
        self.assertEqual(clip.blend.opacity, 100)
        self.assertGreater(clip.levels.white, clip.levels.black)
        self.assertEqual(clip.hue_saturation.shift("master").hue, 180)
        self.assertNotIn("bogus", clip.hue_saturation.shifts)

    def test_only_switched_on_effects_are_active(self):
        clip = Clip(kind="video")
        clip.mask = ClipMask(on=False)
        clip.grain = FilmGrain(amount=0)
        clip.blend = ClipBlend(mode="normal", opacity=100)
        self.assertIsNone(clip.active_mask)
        self.assertIsNone(clip.active_grain)
        self.assertIsNone(clip.active_blend)
        clip.mask.on = True
        self.assertIsNotNone(clip.active_mask)

    def test_effects_are_saved_and_read_back(self):
        project = make_project()
        clip = project.clips[0]
        clip.mask = ClipMask(width=0.4, corners=50, shadow=30)
        clip.green_screen = ChromaKey(threshold=60, feather=20)
        clip.drop_shadow = Shadow(opacity=0.5, blur=20, distance=8, angle=90)
        clip.grain = FilmGrain(amount=30)
        clip.blend = ClipBlend(mode="screen", opacity=80)
        clip.hue_saturation = HueSaturation(shifts={"blues": HueShift(saturation=40)})
        clip.levels = Levels(black=12, white=240, midtones=1.2)
        data = project_to_dict(project)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "project.json"
            import json

            path.write_text(json.dumps(data), encoding="utf-8")
            loaded = load_project(path)
        restored = loaded.clips[0]
        self.assertAlmostEqual(restored.mask.width, 0.4)
        self.assertEqual(restored.mask.corners, 50)
        self.assertEqual(restored.green_screen.threshold, 60)
        self.assertAlmostEqual(restored.drop_shadow.opacity, 0.5)
        self.assertEqual(restored.drop_shadow.angle, 90)
        self.assertEqual(restored.grain.amount, 30)
        self.assertEqual(restored.blend.mode, "screen")
        self.assertAlmostEqual(restored.blend.opacity, 80)
        self.assertAlmostEqual(restored.hue_saturation.shift("blues").saturation, 40)
        self.assertAlmostEqual(restored.levels.white, 240)

    def test_projects_without_effects_still_load(self):
        clip = _clip_from({"asset_id": "a", "start": 0, "duration": 1})
        self.assertIsNone(clip.mask)
        self.assertIsNone(clip.blend)


class EffectGraphTests(unittest.TestCase):
    def test_mask_and_key_reach_the_graph(self):
        project = make_project()
        clip = project.clips[0]
        clip.mask = ClipMask()
        clip.green_screen = ChromaKey()
        plan = build_render_command(project, "out.mp4", ExportSettings(), ffmpeg="ffmpeg")
        graph = graph_of(plan)
        self.assertIn("chromakey=", graph)
        self.assertIn("alphamerge", graph)
        # Keyed and masked: the two alphas are multiplied, as on the Mac.
        self.assertIn("blend=all_mode=multiply", graph)

    def test_shadow_grain_and_adjust_reach_the_graph(self):
        project = make_project()
        clip = project.clips[0]
        clip.drop_shadow = Shadow()
        clip.grain = FilmGrain()
        clip.hue_saturation = HueSaturation(shifts={"master": HueShift(saturation=30)})
        clip.levels = Levels(black=5)
        plan = build_render_command(project, "out.mp4", ExportSettings(), ffmpeg="ffmpeg")
        graph = graph_of(plan)
        self.assertIn("noise=", graph)
        self.assertIn("lut3d=", graph)
        self.assertIn("gblur=", graph)

    def test_blend_mode_splits_the_tracks(self):
        project = make_project()
        track = project.add_track("video")
        upper = Clip(asset_id="asset-1", start=0, duration=1.0, track_id=track.id)
        upper.blend = ClipBlend(mode="screen")
        project.clips.append(upper)
        plan = build_render_command(project, "out.mp4", ExportSettings(), ffmpeg="ffmpeg")
        graph = graph_of(plan)
        self.assertIn("blend=all_mode=screen", graph)
        self.assertIn("concat=", graph)

    def test_no_blend_keeps_the_plain_overlay(self):
        project = make_project()
        track = project.add_track("video")
        project.clips.append(Clip(asset_id="asset-1", start=0, duration=1.0, track_id=track.id))
        plan = build_render_command(project, "out.mp4", ExportSettings(), ffmpeg="ffmpeg")
        graph = graph_of(plan)
        self.assertIn("overlay=", graph)
        self.assertNotIn("blend=all_mode", graph)

    def test_solid_colour_reaches_the_graph(self):
        from editroom.model import CLIP_SOLID
        from editroom.render import solid_colour

        self.assertEqual(solid_colour("#1a2b3c"), "0x1A2B3C")
        self.assertEqual(solid_colour("zzz"), "0x000000")
        project = Project()
        project.clips.append(
            Clip(kind=CLIP_SOLID, start=0, duration=1.0, track_id=project.tracks[0].id, color="#1A2B3C")
        )
        plan = build_render_command(project, "out.jpg", ExportSettings(), ffmpeg="ffmpeg", still=True)
        self.assertIn("color=c=0x1A2B3C:s=1920x1080", " ".join(plan.argv))
        self.assertIn("-frames:v", plan.argv)

    def _audio_project(self):
        from editroom.model import MediaAsset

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
        return Project.from_asset(asset)

    def test_enhancement_and_equalizer_end_in_a_limiter(self):
        from editroom.model import Equalizer

        plain = build_render_command(self._audio_project(), "out.mp4", ExportSettings(), ffmpeg="ffmpeg")
        self.assertNotIn("alimiter", " ".join(plain.argv))

        enhanced = self._audio_project()
        enhanced.clips[0].enhance = "voice"
        plan = build_render_command(enhanced, "out.mp4", ExportSettings(), ffmpeg="ffmpeg")
        self.assertIn("alimiter=limit=0.891", " ".join(plan.argv))

        equalized = self._audio_project()
        equalized.clips[0].eq = Equalizer(bass=3.0)
        plan = build_render_command(equalized, "out.mp4", ExportSettings(), ffmpeg="ffmpeg")
        self.assertIn("alimiter=limit=0.891", " ".join(plan.argv))

    def test_loudness_keeps_true_peaks_under_minus_one(self):
        project = self._audio_project()
        plan = build_render_command(project, "out.mp4", ExportSettings(loudness=-14), ffmpeg="ffmpeg")
        joined = " ".join(plan.argv)
        self.assertIn("loudnorm=I=-14", joined)
        # 真实峰值上限跟流水线保持一致（-1.5 dBTP，交付要求 ≤ −1dBFS）
        self.assertIn("TP=-1.5", joined)

    def test_an_hdr_sequence_is_ten_bit_hlg_hevc(self):
        project = self._audio_project()
        project.hdr = True
        plan = build_render_command(project, "out.mp4", ExportSettings(), ffmpeg="ffmpeg")
        joined = " ".join(plan.argv)
        self.assertIn("libx265", joined)
        self.assertIn("yuv420p10le", joined)
        self.assertIn("transfer=arib-std-b67", joined)
        self.assertIn("-color_trc arib-std-b67", joined)
        self.assertIn("-color_primaries bt2020", joined)

    def test_hdr_footage_is_rolled_down_for_an_sdr_sequence(self):
        project = self._audio_project()
        project.assets[0].transfer = "arib-std-b67"
        plan = build_render_command(project, "out.mp4", ExportSettings(), ffmpeg="ffmpeg")
        joined = " ".join(plan.argv)
        self.assertIn("tonemap=tonemap=hable", joined)
        self.assertIn("libx264", joined)
        self.assertNotIn("yuv420p10le", joined)

    def test_a_still_from_an_hdr_sequence_stays_sdr(self):
        project = self._audio_project()
        project.hdr = True
        plan = build_render_command(project, "out.jpg", ExportSettings(), ffmpeg="ffmpeg", still=True)
        joined = " ".join(plan.argv)
        self.assertNotIn("arib-std-b67", joined)
        self.assertIn("-frames:v", plan.argv)


@unittest.skipUnless(HAS_FFMPEG, "FFmpeg is required")
class EffectExportTests(unittest.TestCase):
    def test_mask_leaves_the_corners_empty(self):
        with tempfile.TemporaryDirectory(prefix="editroom-fx-") as directory:
            source = make_source(Path(directory))
            project = Project.from_asset(probe_media(source))
            project.clips[0].mask = ClipMask(width=0.4, height=0.4)
            output = Path(directory) / "masked.mp4"
            export_media(project, output, ExportSettings(height=180, loudness=None, preset="ultrafast"))
            self.assertTrue(output.is_file())
            width, height = 320, 180
            data = frame_at(output, width, height)
            corner = pixel(data, width, 2, 2)
            centre = pixel(data, width, width // 2, height // 2)
            self.assertLess(max(corner), 30)
            self.assertGreater(max(centre), 60)

    def test_effects_together_export(self):
        with tempfile.TemporaryDirectory(prefix="editroom-fx-") as directory:
            source = make_source(Path(directory))
            project = Project.from_asset(probe_media(source))
            clip = project.clips[0]
            clip.drop_shadow = Shadow(blur=16, distance=10)
            clip.grain = FilmGrain(amount=40)
            clip.hue_saturation = HueSaturation(shifts={"master": HueShift(saturation=40)})
            clip.levels = Levels(black=8, white=246)
            output = Path(directory) / "effects.mp4"
            export_media(project, output, ExportSettings(height=180, loudness=None, preset="ultrafast"))
            exported = probe_media(output)
            self.assertAlmostEqual(exported.duration, 2.0, delta=0.2)
            self.assertGreater(output.stat().st_size, 1000)

    def test_blended_track_export(self):
        with tempfile.TemporaryDirectory(prefix="editroom-fx-") as directory:
            source = make_source(Path(directory))
            project = Project.from_asset(probe_media(source))
            project.clips[0].duration = 1.5
            track = project.add_track("video")
            upper = Clip(
                asset_id=project.assets[0].id, start=0.2, duration=1.0, track_id=track.id
            )
            upper.blend = ClipBlend(mode="screen", opacity=90)
            upper.transform.scale = 0.5
            project.clips.append(upper)
            output = Path(directory) / "blend.mp4"
            export_media(project, output, ExportSettings(height=180, loudness=None, preset="ultrafast"))
            self.assertTrue(output.is_file())
            self.assertAlmostEqual(probe_media(output).duration, 1.5, delta=0.2)

    def test_green_screen_reveals_the_track_below(self):
        with tempfile.TemporaryDirectory(prefix="editroom-fx-") as directory:
            folder = Path(directory)
            green = folder / "green.mp4"
            subprocess.run(
                [
                    find_binary("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y",
                    "-f", "lavfi", "-i", "color=c=0x00FF00:s=320x180:rate=24:duration=2",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", str(green),
                ],
                check=True, capture_output=True, timeout=90,
            )
            back = make_source(folder, "back.mp4")
            project = Project.from_asset(probe_media(back))
            track = project.add_track("video")
            keyed = Clip(asset_id="", start=0, duration=2, track_id=track.id)
            keyed.green_screen = ChromaKey(threshold=50, feather=10)
            project.assets.append(probe_media(green))
            keyed.asset_id = project.assets[-1].id
            project.clips.append(keyed)
            output = folder / "keyed.mp4"
            export_media(project, output, ExportSettings(height=180, loudness=None, preset="ultrafast"))
            data = frame_at(output, 320, 180)
            corner = pixel(data, 320, 2, 2)
            # The green screen is gone: what's left is the footage on the track below.
            self.assertLess(corner[1] - max(corner[0], corner[2]), 120)


if __name__ == "__main__":
    unittest.main()
