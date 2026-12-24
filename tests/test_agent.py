import base64
import io
import json
import tempfile
import threading
import time
import unittest
import wave
from pathlib import Path
from unittest import mock

from editroom import actions, bridge, magic, media
from editroom.model import CLIP_AUDIO, CLIP_SOLID, CLIP_TEXT, MediaAsset, Project
from editroom.render import find_binary

HAS_FFPROBE = bool(find_binary("ffprobe"))


def make_project(duration=10.0):
    asset = MediaAsset(
        id="asset-1",
        path="C:/video/source.mp4",
        name="source.mp4",
        duration=duration,
        width=1920,
        height=1080,
        fps=30,
        has_audio=True,
    )
    return Project.from_asset(asset)


class ToolTests(unittest.TestCase):
    def test_get_project_summary(self):
        project = make_project()
        summary = actions.call_tool(project, "get_project")
        self.assertEqual(summary["canvas"]["width"], 1920)
        self.assertFalse(summary["canvas"]["hdr"])
        self.assertEqual(len(summary["tracks"]), 1)
        self.assertEqual(summary["tracks"][0]["clips"][0]["start"], 0)
        self.assertEqual(summary["assets"][0]["name"], "source.mp4")

    def test_add_move_trim_split(self):
        project = make_project()
        added = actions.call_tool(project, "add_clip", {"asset_id": "asset-1", "start": 12, "duration": 2})
        self.assertIn("clip_id", added)
        actions.call_tool(project, "move_clip", {"clip_id": added["clip_id"], "start": 20})
        self.assertAlmostEqual(project.clip(added["clip_id"]).start, 20, places=3)
        actions.call_tool(project, "trim_clip", {"clip_id": added["clip_id"], "duration": 1.5})
        self.assertAlmostEqual(project.clip(added["clip_id"]).duration, 1.5, places=3)
        split = actions.call_tool(
            project, "split_clip", {"clip_id": project.clips[0].id, "at": 4.0}
        )
        self.assertEqual(len(split["created"]), 1)

    def test_speed_ramp_grade_transform_audio(self):
        project = make_project()
        clip = project.clips[0]
        actions.call_tool(project, "set_speed", {"clip_id": clip.id, "speed": 2.0})
        self.assertAlmostEqual(clip.speed, 2.0, places=3)
        actions.call_tool(
            project, "set_speed_ramp", {"clip_id": clip.id, "start_speed": 0.5, "end_speed": 1.5}
        )
        self.assertIsNotNone(clip.ramp)
        actions.call_tool(project, "set_grade", {"clip_id": clip.id, "saturation": 0.0})
        self.assertEqual(clip.grade.saturation, 0.0)
        actions.call_tool(project, "set_transform", {"clip_id": clip.id, "scale": 1.4, "zoom_move": "in"})
        self.assertIsNotNone(clip.transform.zoom_move)
        actions.call_tool(project, "set_audio", {"clip_id": clip.id, "enhance": "voice", "gain_db": -3})
        self.assertEqual(clip.enhance, "voice")
        self.assertAlmostEqual(clip.gain_db, -3, places=3)

    def test_transition_text_marker_captions(self):
        project = make_project()
        project.split({project.clips[0].id}, 4.0)
        right = project.ordered_clips()[1]
        actions.call_tool(project, "set_transition", {"clip_id": right.id, "kind": "wipe", "duration": 0.4})
        self.assertEqual(right.transition_in.kind, "wipe")
        text = actions.call_tool(project, "add_text", {"text": "标题", "start": 0.5, "duration": 2})
        self.assertTrue(text["clip_id"])
        actions.call_tool(project, "add_marker", {"time": 3.0})
        self.assertIn(3.0, project.markers)
        actions.call_tool(
            project,
            "add_captions",
            {"cues": [{"start": 0.0, "end": 1.0, "text": "第一句"}, {"start": 1.2, "end": 2.0, "text": "第二句"}]},
        )
        self.assertEqual(len(project.captions), 2)

    def test_bad_calls_raise(self):
        project = make_project()
        with self.assertRaises(actions.ToolError):
            actions.call_tool(project, "not_a_tool")
        with self.assertRaises(actions.ToolError):
            actions.call_tool(project, "set_speed", {"clip_id": "missing", "speed": 2})
        with self.assertRaises(actions.ToolError):
            actions.call_tool(project, "add_clip", {"asset_id": "missing"})

    def test_effects_on_a_picture(self):
        project = make_project()
        clip = project.clips[0]
        summary = actions.call_tool(
            project,
            "set_effects",
            {
                "clip_id": clip.id,
                "mask": {"width": 0.4, "height": 0.3, "corners": 100},
                "blend": {"mode": "soft_light", "opacity": 80},
                "grain": {"amount": 60, "chroma": 0},
                "green_screen": {"threshold": 55, "screen": "blue"},
                "hue_saturation": {"range": "reds", "hue": 30},
                "levels": {"black": 12, "white": 240},
            },
        )
        self.assertAlmostEqual(clip.mask.width, 0.4, places=3)
        self.assertAlmostEqual(clip.mask.corners, 100, places=3)
        self.assertEqual(clip.blend.mode, "softLight")
        self.assertAlmostEqual(clip.blend.opacity, 80, places=3)
        self.assertAlmostEqual(clip.grain.amount, 60, places=3)
        self.assertTrue(clip.green_screen.blue)
        self.assertAlmostEqual(clip.hue_saturation.shift("reds").hue, 30, places=3)
        self.assertAlmostEqual(clip.levels.black, 12, places=3)
        self.assertEqual(summary["clip_id"], clip.id)
        actions.call_tool(project, "set_effects", {"clip_id": clip.id, "blend": False})
        self.assertIsNone(clip.blend)
        solid = actions.call_tool(project, "add_solid", {"color": "#000000", "start": 20, "duration": 1})
        with self.assertRaises(actions.ToolError):
            actions.call_tool(project, "set_effects", {"clip_id": solid["id"], "hue_saturation": {"hue": 5}})
        with self.assertRaises(actions.ToolError):
            actions.call_tool(project, "set_effects", {"clip_id": clip.id, "blend": {"mode": "nope"}})

    def test_sound_effects_voice_and_equalizer(self):
        project = make_project()
        clip = project.clips[0]
        actions.call_tool(project, "set_effects", {"clip_id": clip.id, "voice_isolation": {"amount": 30}})
        self.assertEqual(clip.enhance, "denoise")
        actions.call_tool(
            project,
            "set_effects",
            {"clip_id": clip.id, "equalizer": {"preset": "clearer_voice"}},
        )
        self.assertAlmostEqual(clip.eq.bass, -2.0, places=3)
        self.assertAlmostEqual(clip.eq.highpass, 80.0, places=3)
        actions.call_tool(project, "set_effects", {"clip_id": clip.id, "equalizer": {"bass": 6, "low_cut": False}})
        self.assertAlmostEqual(clip.eq.bass, 6.0, places=3)
        self.assertEqual(clip.eq.highpass, 0.0)
        actions.call_tool(project, "set_effects", {"clip_id": clip.id, "voice_isolation": {"remove": True}})
        self.assertEqual(clip.enhance, "off")
        with self.assertRaises(actions.ToolError):
            actions.call_tool(project, "set_effects", {"clip_id": clip.id, "equalizer": {"preset": "nope"}})

    def test_title_style(self):
        project = make_project()
        text = actions.call_tool(project, "add_text", {"text": "开场", "start": 0, "duration": 2})
        clip = project.clip(text["clip_id"])
        actions.call_tool(
            project,
            "set_title_style",
            {"clip_id": clip.id, "text": "新标题", "size": 108, "color": "#ff4a1c", "bold": True, "y": 0.2},
        )
        self.assertEqual(clip.text.text, "新标题")
        self.assertAlmostEqual(clip.text.size, 0.1, places=4)
        self.assertEqual(clip.text.color, "#FF4A1C")
        self.assertTrue(clip.text.bold)
        self.assertAlmostEqual(clip.text.y, 0.2, places=3)
        with self.assertRaises(actions.ToolError):
            actions.call_tool(project, "set_title_style", {"clip_id": clip.id, "font": "Futura"})
        with self.assertRaises(actions.ToolError):
            actions.call_tool(project, "set_title_style", {"clip_id": project.clips[0].id, "size": 50})
        with self.assertRaises(actions.ToolError):
            actions.call_tool(project, "set_title_style", {"clip_id": clip.id, "color": "red"})

    def test_freeze_and_reverse(self):
        project = make_project()
        clip = project.clips[0]
        frozen = actions.call_tool(project, "freeze_frame", {"clip_id": clip.id, "at": 4.0, "seconds": 2.0})
        self.assertTrue(project.clip(frozen["id"]).freeze)
        self.assertAlmostEqual(project.clip(frozen["id"]).start, 4.0, places=3)
        right = next(item for item in project.clips if item.start > 4.5)
        self.assertAlmostEqual(right.start, 6.0, places=3)
        actions.call_tool(project, "reverse_clip", {"clip_id": clip.id})
        self.assertTrue(clip.reversed)
        actions.call_tool(project, "reverse_clip", {"clip_id": clip.id})
        self.assertFalse(clip.reversed)
        with self.assertRaises(actions.ToolError):
            actions.call_tool(project, "reverse_clip", {"clip_id": project.clip(frozen["id"]).id})

    def test_tracks_and_solids(self):
        project = make_project()
        made = actions.call_tool(project, "add_track", {"kind": "audio"})
        self.assertEqual(made["track"], "A1")
        info = actions.call_tool(
            project,
            "set_track",
            {"track": "A1", "label": "对白", "muted": True, "gain_db": -4},
        )
        self.assertEqual(info["track"], "对白")
        self.assertTrue(info["muted"])
        self.assertAlmostEqual(info["gain_db"], -4, places=3)
        solid = actions.call_tool(project, "add_solid", {"color": "#1a1a1a", "start": 1, "duration": 2})
        clip = project.clip(solid["id"])
        self.assertEqual(clip.kind, CLIP_SOLID)
        self.assertEqual(clip.color, "#1A1A1A")
        actions.call_tool(project, "set_solid_color", {"clip_id": clip.id, "color": "#FF0000"})
        self.assertEqual(clip.color, "#FF0000")
        with self.assertRaises(actions.ToolError):
            actions.call_tool(project, "set_solid_color", {"clip_id": project.clips[0].id, "color": "#FFFFFF"})
        with self.assertRaises(actions.ToolError):
            actions.call_tool(project, "set_track", {"track": "V9", "muted": True})

    def test_delete_markers_and_remove_range(self):
        project = make_project()
        actions.call_tool(project, "add_marker", {"time": 2.0})
        actions.call_tool(project, "add_marker", {"time": 8.0})
        actions.call_tool(project, "delete_markers", {"times": [2.0]})
        self.assertEqual(project.markers, [8.0])
        actions.call_tool(project, "remove_range", {"start": 2.0, "end": 5.0})
        self.assertAlmostEqual(project.duration, 7.0, places=3)
        self.assertEqual(len(project.clips), 2)
        starts = sorted(round(clip.start, 3) for clip in project.clips)
        self.assertEqual(starts, [0.0, 2.0])
        actions.call_tool(project, "delete_markers", {"all": True})
        self.assertEqual(project.markers, [])
        with self.assertRaises(actions.ToolError):
            actions.call_tool(project, "remove_range", {"start": 5.0, "end": 5.0})

    def test_import_search_and_notes(self):
        project = make_project()
        with tempfile.TemporaryDirectory(prefix="editroom-notes-") as directory:
            root = Path(directory)
            with mock.patch.object(media, "notes_path", return_value=root / "notes.json"):
                result = actions.call_tool(project, "import_media", {"paths": [str(root / "missing.mp4"), str(root)]})
                self.assertEqual(result["added"], [])
                self.assertEqual(result["folders"], [str(root.resolve())])
                self.assertEqual(result["skipped"], 1)
                actions.call_tool(project, "note_media", {"asset_id": "asset-1", "notes": "0-3s 海边"})
                found = actions.call_tool(project, "search_media", {"shows": "海边"})
                self.assertEqual([item["asset_id"] for item in found["found"]], ["asset-1"])
                self.assertIn("notes", found["found"][0])
                listing = actions.call_tool(project, "list_media")
                self.assertIn("海边", listing["assets"][0]["notes"])
                empty = actions.call_tool(project, "search_media", {"shows": "城市"})
                self.assertEqual(empty["found"], [])
        with self.assertRaises(actions.ToolError):
            actions.call_tool(project, "search_media", {})
        with self.assertRaises(actions.ToolError):
            actions.call_tool(project, "import_media", {"paths": []})

    def test_analyze_media_scores_and_features(self):
        project = make_project()
        fake = {
            "duration": 10.0,
            "step": 0.25,
            "samples": [
                {"time": 0.0, "luma": 0.2, "sharpness": 50.0, "motion": 0.0, "color": 0.1, "faces": 0},
                {"time": 2.0, "luma": 0.5, "sharpness": 300.0, "motion": 0.02, "color": 0.5, "faces": 0},
                {"time": 4.0, "luma": 0.7, "sharpness": 200.0, "motion": 0.01, "color": 0.4, "faces": 0},
            ],
        }
        with mock.patch.object(actions.analysis_tools, "analyse", return_value=fake):
            info = actions.call_tool(project, "analyze_media", {"asset_id": "asset-1"})
        self.assertEqual(info["kind"], "video")
        self.assertFalse(info["has_faces"])
        self.assertIn("note", info)
        self.assertTrue(info["best_moments"])
        self.assertAlmostEqual(info["average_brightness"], 0.466, places=2)
        self.assertIn("features", info)
        with self.assertRaises(actions.ToolError):
            actions.call_tool(project, "analyze_media", {"asset_id": "asset-1"})
        with self.assertRaises(actions.ToolError):
            actions.call_tool(project, "analyze_media", {"asset_id": "nope"})

    def test_look_at_media_needs_pictures(self):
        project = make_project()
        audio = MediaAsset(
            id="asset-2",
            path="C:/video/music.wav",
            name="music.wav",
            duration=10,
            width=0,
            height=0,
            fps=0,
            kind=CLIP_AUDIO,
            has_audio=True,
        )
        project.assets.append(audio)
        with self.assertRaises(actions.ToolError):
            actions.call_tool(project, "look_at_media", {"asset_id": "asset-2"})
        with self.assertRaises(actions.ToolError):
            actions.call_tool(project, "look_at_media", {"asset_id": "asset-1"})
        self.assertIn("look_at_media", actions.TOOLS)

    def test_list_looks_is_empty_with_a_note(self):
        project = make_project()
        looks = actions.call_tool(project, "list_looks")
        self.assertEqual(looks["looks"], [])
        self.assertTrue(looks["note"])


class MagicTests(unittest.TestCase):
    def test_split_every(self):
        project = make_project()
        plan = magic.plan(project, "每 3 秒切一刀")
        self.assertFalse(plan.empty)
        magic.apply(project, plan)
        self.assertEqual(len(project.clips), 4)
        starts = sorted(round(clip.start, 2) for clip in project.clips)
        self.assertEqual(starts, [0.0, 3.0, 6.0, 9.0])

    def test_dissolve_everywhere(self):
        project = make_project()
        project.split({project.clips[0].id}, 5.0)
        plan = magic.plan(project, "全部加叠化")
        magic.apply(project, plan)
        right = project.ordered_clips()[1]
        self.assertIsNotNone(right.transition_in)

    def test_one_sentence_can_ask_for_several_edits(self):
        project = make_project()
        plan = magic.plan(project, "调亮一点，再静音，然后每 3 秒切一刀")
        self.assertGreaterEqual(len(plan.steps), 3)
        magic.apply(project, plan)
        self.assertEqual(len(project.clips), 4)
        self.assertTrue(all(clip.muted for clip in project.clips))
        self.assertGreater(project.clips[0].grade.exposure, 0)

    def test_grade_and_audio_intents(self):
        project = make_project()
        magic.apply(project, magic.plan(project, "全部调亮一点"))
        self.assertGreater(project.clips[0].grade.exposure, 0)
        magic.apply(project, magic.plan(project, "人声隔离"))
        self.assertEqual(project.clips[0].enhance, "voice")
        magic.apply(project, magic.plan(project, "静音"))
        self.assertTrue(project.clips[0].muted)

    def test_speed_intent(self):
        project = make_project()
        magic.apply(project, magic.plan(project, "加速到 2 倍速"))
        self.assertAlmostEqual(project.clips[0].speed, 2.0, places=3)

    def test_ramp_intent(self):
        project = make_project()
        magic.apply(project, magic.plan(project, "加变速曲线 0.5 2"))
        self.assertIsNotNone(project.clips[0].ramp)
        self.assertAlmostEqual(project.clips[0].ramp.start_speed, 0.5, places=3)

    def test_canvas_intent(self):
        project = make_project()
        magic.apply(project, magic.plan(project, "改成竖屏"))
        self.assertEqual((project.width, project.height), (1080, 1920))

    def test_text_intent(self):
        project = make_project()
        plan = magic.plan(project, "在播放头加文字「开场白」")
        magic.apply(project, plan)
        self.assertTrue(any(clip.text.text == "开场白" for clip in project.clips))

    def test_mention_targets_one_clip(self):
        project = make_project()
        project.split({project.clips[0].id}, 4.0)
        right = project.ordered_clips()[1]
        plan = magic.plan(project, f"把 @{project.assets[0].name} 调暗一点")
        self.assertTrue(plan.steps)
        magic.apply(project, plan)
        self.assertTrue(any(clip.grade.exposure < 0 for clip in project.clips))

    def test_unknown_request_explains_itself(self):
        project = make_project()
        plan = magic.plan(project, "给我来杯咖啡")
        self.assertTrue(plan.empty)
        self.assertIn("没听懂", plan.reply)

    def test_auto_edit_intent(self):
        project = make_project()
        plan = magic.plan(project, "自动成片")
        self.assertEqual([step[0] for step in plan.steps], ["auto_edit"])
        empty = Project()
        plan = magic.plan(empty, "自动成片")
        self.assertTrue(plan.empty)
        self.assertIn("素材库", plan.reply)


class DownloadTests(unittest.TestCase):
    """在线音乐：https 直链下载到 Downloaded Music，记来源与许可，再入库。"""

    def _wav(self, seconds=1.0, rate=8000):
        buffer = io.BytesIO()
        with wave.open(buffer, "wb") as handle:
            handle.setnchannels(1)
            handle.setsampwidth(2)
            handle.setframerate(rate)
            handle.writeframes(b"\x00\x00" * int(rate * seconds))
        return buffer.getvalue()

    def _response(self, data, kind="audio/wav"):
        class Reply:
            headers = {"Content-Type": kind}

            def read(inner, size=-1):
                return data[:size] if size >= 0 else data

            def __enter__(inner):
                return inner

            def __exit__(inner, *rest):
                return False

        return Reply()

    def test_only_https_direct_links(self):
        project = make_project()
        for link in ("http://example.com/a.mp3", "https://example.com/page.html", ""):
            with self.assertRaises(actions.ToolError):
                actions.call_tool(project, "download_media", {"url": link})

    def test_a_web_page_is_refused(self):
        project = make_project()
        with tempfile.TemporaryDirectory(prefix="editroom-music-") as directory:
            folder = Path(directory) / "Downloaded Music"
            with mock.patch.object(actions, "music_folder", return_value=folder), mock.patch.object(
                actions.urllib.request, "urlopen", return_value=self._response(b"<html></html>", "text/html")
            ):
                with self.assertRaises(actions.ToolError):
                    actions.call_tool(project, "download_media", {"url": "https://example.com/song"})
            self.assertFalse(folder.exists() and any(folder.iterdir()))

    @unittest.skipUnless(HAS_FFPROBE, "needs ffprobe")
    def test_download_adds_music_and_writes_the_source(self):
        project = make_project()
        with tempfile.TemporaryDirectory(prefix="editroom-music-") as directory:
            folder = Path(directory) / "Downloaded Music"
            with mock.patch.object(actions, "music_folder", return_value=folder), mock.patch.object(
                actions.urllib.request, "urlopen", return_value=self._response(self._wav())
            ):
                info = actions.call_tool(
                    project,
                    "download_media",
                    {
                        "url": "https://example.com/song.wav",
                        "page": "https://example.com/free",
                        "licence": "CC0",
                    },
                )
                self.assertEqual(info["name"], "song.wav")
                self.assertAlmostEqual(info["duration"], 1.0, delta=0.15)
                self.assertTrue((folder / "song.wav").is_file())
                self.assertEqual([asset.id for asset in project.assets], ["asset-1", info["asset_id"]])
                sources = (folder / "Sources.txt").read_text(encoding="utf-8")
                self.assertIn("https://example.com/song.wav", sources)
                self.assertIn("CC0", sources)
                self.assertIn("https://example.com/free", sources)

    @unittest.skipUnless(HAS_FFPROBE, "needs ffprobe")
    def test_a_second_copy_gets_its_own_name(self):
        project = make_project()
        with tempfile.TemporaryDirectory(prefix="editroom-music-") as directory:
            folder = Path(directory) / "Downloaded Music"
            with mock.patch.object(actions, "music_folder", return_value=folder), mock.patch.object(
                actions.urllib.request, "urlopen", return_value=self._response(self._wav())
            ):
                first = actions.call_tool(project, "download_media", {"url": "https://example.com/song.wav"})
                second = actions.call_tool(project, "download_media", {"url": "https://example.com/song.wav"})
            self.assertEqual(first["name"], "song.wav")
            self.assertEqual(second["name"], "song 2.wav")

    @unittest.skipUnless(HAS_FFPROBE, "needs ffprobe")
    def test_something_that_is_not_audio_is_thrown_away(self):
        project = make_project()
        with tempfile.TemporaryDirectory(prefix="editroom-music-") as directory:
            folder = Path(directory) / "Downloaded Music"
            with mock.patch.object(actions, "music_folder", return_value=folder), mock.patch.object(
                actions.urllib.request, "urlopen", return_value=self._response(b"not really sound")
            ):
                with self.assertRaises(actions.ToolError):
                    actions.call_tool(project, "download_media", {"url": "https://example.com/song.mp3"})
            self.assertEqual(list(folder.glob("*.mp3")), [])
            self.assertEqual(len(project.assets), 1)


class RemoteMagicTests(unittest.TestCase):
    """在线大模型（OpenAI 兼容）出计划，配置缺失或出错时回落到本地规则。"""

    def _response(self, content: str):
        payload = json.dumps({"choices": [{"message": {"content": content}}]}).encode("utf-8")
        fake = mock.MagicMock()
        fake.read.return_value = payload
        fake.__enter__ = lambda this: fake
        fake.__exit__ = lambda this, *rest: False
        return fake

    def test_without_address_or_key_nothing_is_sent(self):
        project = make_project()
        with mock.patch.object(magic.urllib.request, "urlopen") as opener:
            self.assertIsNone(magic.plan_remote(project, "调亮一点"))
            self.assertIsNone(magic.plan_remote(project, "调亮一点", base_url="https://api.test/v1"))
        opener.assert_not_called()

    def test_json_plan_becomes_steps(self):
        project = make_project()
        clip = project.clips[0]
        content = json.dumps(
            {
                "steps": [
                    {"tool": "set_grade", "args": {"clip_id": clip.id, "exposure": 0.4}},
                    {"tool": "made_up", "args": {}},
                    {"tool": "set_speed", "args": {"clip_id": "missing", "speed": 2}},
                ],
                "reply": "把主镜头提亮",
            },
            ensure_ascii=False,
        )
        with mock.patch.object(
            magic.urllib.request, "urlopen", return_value=self._response(f"```json\n{content}\n```")
        ) as opener:
            plan = magic.plan_remote(
                project, "把画面弄亮堂点", base_url="https://api.test/v1", api_key="k"
            )
        self.assertIsNotNone(plan)
        self.assertEqual([step[0] for step in plan.steps], ["set_grade"])
        self.assertEqual(plan.reply, "把主镜头提亮")
        sent = json.loads(opener.call_args.args[0].data.decode("utf-8"))
        self.assertEqual(sent["model"], "gpt-4o-mini")
        self.assertIn("片段：", sent["messages"][1]["content"])
        magic.apply(project, plan)
        self.assertGreater(clip.grade.exposure, 0)

    def test_useless_answers_return_none(self):
        project = make_project()
        for content in ("抱歉，我不明白。", '{"steps": []}', '{"steps": [{"tool": "nope"}]}'):
            with mock.patch.object(
                magic.urllib.request, "urlopen", return_value=self._response(content)
            ):
                self.assertIsNone(
                    magic.plan_remote(project, "随便", base_url="https://api.test/v1", api_key="k")
                )

    def test_failures_fall_back_to_local_rules(self):
        project = make_project()
        remote = {"base_url": "https://api.test/v1", "api_key": "k", "model": "m"}
        with mock.patch.object(magic.urllib.request, "urlopen", side_effect=OSError("down")):
            plan = magic.plan_best(project, "调亮一点", 0.0, remote)
        self.assertTrue(plan.steps)
        magic.apply(project, plan)
        self.assertTrue(any(clip.grade.exposure > 0 for clip in project.clips))

    def test_local_answer_skips_the_network(self):
        project = make_project()
        with mock.patch.object(magic.urllib.request, "urlopen") as opener:
            plan = magic.plan_best(project, "每 3 秒切一刀", 0.0, {"base_url": "https://api.test/v1", "api_key": "k"})
        self.assertTrue(plan.steps)
        opener.assert_not_called()


class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.project = make_project()
        self.writes = 0
        self.bridge = bridge.Bridge(lambda: self.project, self._checkpoint)

    def _checkpoint(self):
        self.writes += 1

    def test_initialize_and_tools(self):
        hello = self.bridge.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize"})
        self.assertEqual(hello["result"]["protocolVersion"], bridge.PROTOCOL_VERSION)
        self.assertIn("tools", hello["result"]["capabilities"])
        listing = self.bridge.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        names = [tool["name"] for tool in listing["result"]["tools"]]
        self.assertIn("get_project", names)
        self.assertIn("set_speed", names)
        self.assertIn("magic", names)

    def test_tool_call_reads_and_writes(self):
        read = self.bridge.handle(
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "get_project", "arguments": {}}}
        )
        self.assertFalse(read["result"]["isError"])
        self.assertIn("canvas", read["result"]["content"][0]["text"])
        self.assertEqual(self.writes, 0)
        write = self.bridge.handle(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "set_speed", "arguments": {"clip_id": self.project.clips[0].id, "speed": 3}},
            }
        )
        self.assertFalse(write["result"]["isError"])
        self.assertEqual(self.writes, 1)
        self.assertAlmostEqual(self.project.clips[0].speed, 3.0, places=3)

    def test_tool_error_is_reported_not_raised(self):
        response = self.bridge.handle(
            {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "set_speed", "arguments": {}}}
        )
        self.assertTrue(response["result"]["isError"])

    def test_magic_tool(self):
        response = self.bridge.handle(
            {
                "jsonrpc": "2.0",
                "id": 6,
                "method": "tools/call",
                "params": {"name": "magic", "arguments": {"text": "每 5 秒切一刀"}},
            }
        )
        self.assertFalse(response["result"]["isError"])
        self.assertGreater(len(self.project.clips), 1)

    def test_unknown_method_is_an_error(self):
        response = self.bridge.handle({"jsonrpc": "2.0", "id": 7, "method": "resources/list"})
        self.assertEqual(response["error"]["code"], -32601)


class FakeHost:
    """Stands in for the window when testing the bridge's host tools."""

    def __init__(self, image: Path) -> None:
        self.image = image

    def call_tool(self, name: str, args: dict) -> dict:
        if name == "export":
            return {"file": "C:/out.mp4", "status": "started"}
        if name == "get_frame":
            return {"__image__": str(self.image), "__text__": "0.5s 的画面"}
        raise actions.ToolError(f"未知工具 {name}")


class HostBridgeTests(unittest.TestCase):
    def setUp(self):
        self.project = make_project()

    def test_host_tools_need_a_host(self):
        listing = bridge.Bridge(lambda: self.project).handle(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        )
        names = [tool["name"] for tool in listing["result"]["tools"]]
        self.assertNotIn("export", names)
        self.assertIn("get_project", names)

    def test_host_tools_are_listed_and_called(self):
        with tempfile.TemporaryDirectory() as directory:
            image = Path(directory) / "frame.jpg"
            image.write_bytes(b"\xff\xd8\xff\xd9")
            local = bridge.Bridge(lambda: self.project, None, FakeHost(image))
            listing = local.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
            names = [tool["name"] for tool in listing["result"]["tools"]]
            for name in ("export", "export_status", "save_project", "playback", "history", "get_frame"):
                self.assertIn(name, names)
            export = local.handle(
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {"name": "export", "arguments": {}},
                }
            )
            self.assertFalse(export["result"]["isError"])
            self.assertIn("started", export["result"]["content"][0]["text"])
            frame = local.handle(
                {
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {"name": "get_frame", "arguments": {"time": 0.5}},
                }
            )
            content = frame["result"]["content"]
            self.assertEqual(content[0]["type"], "image")
            self.assertEqual(content[0]["mimeType"], "image/jpeg")
            self.assertEqual(base64.b64decode(content[0]["data"]), b"\xff\xd8\xff\xd9")
            self.assertIn("0.5s", content[1]["text"])


class ImageToolTests(unittest.TestCase):
    def test_look_at_media_comes_back_as_an_image(self):
        project = make_project()
        with tempfile.TemporaryDirectory() as directory:
            shot = Path(directory) / "grid.jpg"
            shot.write_bytes(b"\xff\xd8\xff\xd9")
            local = bridge.Bridge(lambda: project)
            with mock.patch.object(
                actions, "call_tool", return_value={"__image__": str(shot), "__text__": "0.5s"}
            ):
                response = local.handle(
                    {
                        "jsonrpc": "2.0",
                        "id": 9,
                        "method": "tools/call",
                        "params": {"name": "look_at_media", "arguments": {"asset_id": "asset-1"}},
                    }
                )
            content = response["result"]["content"]
            self.assertEqual(content[0]["type"], "image")
            self.assertEqual(content[0]["mimeType"], "image/jpeg")
            self.assertEqual(base64.b64decode(content[0]["data"]), b"\xff\xd8\xff\xd9")
            self.assertEqual(content[1]["text"], "0.5s")


class GuiBridgeTests(unittest.TestCase):
    def test_round_trip_through_a_socket(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bridge.json"
            gui = bridge.GuiBridge()
            port = gui.start(path)
            received: list[dict] = []

            def sender() -> None:
                received.append(bridge.send(port, gui.token, {"jsonrpc": "2.0", "id": 1, "method": "ping"}))

            thread = threading.Thread(target=sender)
            thread.start()
            deadline = time.time() + 5
            handled = 0
            while thread.is_alive() and time.time() < deadline:
                handled += gui.drain(
                    lambda payload: {"jsonrpc": "2.0", "id": payload.get("id"), "result": {"pong": True}}
                )
                time.sleep(0.01)
            thread.join(5)
            gui.stop(path)
        self.assertEqual(handled, 1)
        self.assertEqual(received[0]["result"], {"pong": True})

    def test_bad_token_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bridge.json"
            gui = bridge.GuiBridge()
            port = gui.start(path)
            response = bridge.send(port, "wrong", {"jsonrpc": "2.0", "id": 2, "method": "ping"}, timeout=5)
            gui.stop(path)
        self.assertEqual(response["error"]["code"], -32001)

    def test_endpoint_missing_file(self):
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(bridge.endpoint(Path(directory) / "nothing.json"), {})


if __name__ == "__main__":
    unittest.main()
