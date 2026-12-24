import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QSettings, Qt
from PySide6.QtGui import QColor, QKeyEvent, QPixmap
from PySide6.QtWidgets import QApplication

from editroom.app import FOLDER_ROLE, MainWindow, MissingMediaDialog, SettingsDialog, ShortcutsDialog
from editroom.model import CaptionBlock, Clip, MediaAsset, Project, TextSpec
from editroom.shortcuts import KeyCombo


def make_project() -> Project:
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


class WindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="editroom-ui-")
        self._settings = QSettings(str(Path(self._tmp.name) / "settings.ini"), QSettings.Format.IniFormat)
        self.window = MainWindow(
            shortcut_path=Path(self._tmp.name) / "shortcuts.json", settings=self._settings
        )

    def tearDown(self):
        for worker in (self.window._waveform_worker, self.window._thumb_worker):
            if worker is not None:
                worker.wait(8000)
        self.window.deleteLater()
        self.app.processEvents()
        self._tmp.cleanup()

    def load_project(self) -> Project:
        project = make_project()
        self.window.project = project
        self.window.current_clip_id = project.clips[0].id
        self.window.selected_ids = {project.clips[0].id}
        self.window._refresh()
        return project

    def test_initial_state(self):
        self.assertFalse(self.window.play_button.isEnabled())
        self.assertEqual(self.window.segment_label.text(), "0 个片段  ·  00:00:00")

    def test_split_delete_undo_redo(self):
        project = self.load_project()
        self.window.seek(4)
        self.window.split_at_playhead()
        self.assertEqual(len(project.clips), 2)
        self.window.ripple_delete()
        self.assertEqual(len(self.window.project.clips), 1)
        self.assertEqual(self.window.project.duration, 4)
        self.window.undo()
        self.assertEqual(len(self.window.project.clips), 2)
        self.window.redo()
        self.assertEqual(len(self.window.project.clips), 1)

    def test_bin_multi_select_inserts_every_asset(self):
        project = make_project()
        project.assets.append(
            MediaAsset(
                id="asset-2",
                path="C:/video/second.mp4",
                name="second.mp4",
                duration=4,
                width=1920,
                height=1080,
                fps=30,
                has_audio=False,
            )
        )
        self.window.project = project
        self.window._refresh()
        self.window.bin.selectAll()
        self.window._bin_activated(self.window.bin.item(0))
        self.assertEqual(len(project.clips), 3)
        self.assertEqual(len(self.window.selected_ids), 2)
        # 画面依次排列，不叠在同一处
        starts = sorted(clip.start for clip in project.clips)
        self.assertEqual(starts, [0.0, 10.0, 20.0])

    def test_bin_hover_shows_source_monitor(self):
        self.load_project()
        self.window.show()
        self.app.processEvents()
        item = self.window.bin.item(0)
        rect = self.window.bin.visualItemRect(item)
        self.window._hover_bin(rect.center())
        self.app.processEvents()
        self.assertTrue(self.window.source_overlay.isVisible())
        self.assertIn("source.mp4", self.window.source_overlay.caption())
        self.window._clear_source()
        self.assertFalse(self.window.source_overlay.isVisible())

    def test_missing_media_dialog_lists_absent_files(self):
        self.load_project()
        dialog = MissingMediaDialog(self.window)
        self.assertEqual(dialog.list.count(), 1)
        self.assertIn("source.mp4", dialog.list.item(0).text())
        self.assertIn("找不到", dialog.hint.text())

    def test_settings_dialog_saves_appearance_and_thumbnails(self):
        dialog = SettingsDialog(self.window, self._settings)
        for index in range(dialog.appearance_box.count()):
            if dialog.appearance_box.itemData(index) == "amber":
                dialog.appearance_box.setCurrentIndex(index)
        dialog.thumbnails_box.setChecked(False)
        dialog.accept()
        self.assertEqual(self._settings.value("appearance"), "amber")
        self.assertEqual(str(self._settings.value("timeline_thumbnails")).lower(), "false")
        self.assertFalse(self.window.timeline.show_thumbnails)
        self.window.set_appearance("dark")

    def test_magic_opens_one_modeless_window(self):
        self.load_project()
        dialog = self.window.magic_prompt()
        self.app.processEvents()
        self.assertTrue(dialog.isVisible())
        self.assertEqual(dialog.windowModality(), Qt.WindowModality.NonModal)
        self.assertIs(self.window.magic_prompt(), dialog)
        self.assertIn("本地规则", dialog.mode.text())
        dialog.input.setPlainText("每 3 秒切一刀")
        dialog.close()
        self.assertEqual(self._settings.value("magic_draft"), "每 3 秒切一刀")
        # 关掉只是隐藏，再点 Magic 还是同一个窗口，草稿也还在
        again = self.window.magic_prompt()
        self.assertIs(again, dialog)
        self.assertEqual(again.input.toPlainText(), "每 3 秒切一刀")
        again.input.clear()

    def test_settings_shows_the_aesthetic_model_state(self):
        dialog = SettingsDialog(self.window, self._settings)
        text = dialog.aesthetic_status.text()
        self.assertTrue(text)
        self.assertTrue("启发式" in text or "已启用" in text)

    def test_magic_mentions_complete_asset_names(self):
        from editroom.app import MagicDialog

        self.load_project()
        dialog = MagicDialog(self.window)
        dialog.input.setPlainText("@so")
        cursor = dialog.input.textCursor()
        cursor.movePosition(cursor.MoveOperation.End)
        dialog.input.setTextCursor(cursor)
        dialog._refresh_mentions()
        self.assertGreaterEqual(dialog.mentions.completionCount(), 1)
        dialog._insert_mention("@source.mp4")
        self.assertTrue(dialog.input.toPlainText().endswith("@source.mp4 "))

    def test_magic_panel_is_a_borderless_popover(self):
        from editroom.app import MagicDialog
        from PySide6.QtCore import Qt as QtFlag

        dialog = MagicDialog(self.window)
        flags = dialog.windowFlags()
        self.assertTrue(flags & QtFlag.WindowType.FramelessWindowHint)
        self.assertTrue(flags & QtFlag.WindowType.Tool)

    def test_onboarding_card_says_it_once(self):
        card = self.window._onboarding
        self.assertIsNotNone(card)
        self.assertTrue(card.isVisibleTo(self.window))
        card.close_card()
        self.assertFalse(card.isVisible())
        self.assertEqual(str(self._settings.value("onboarded")).lower(), "true")

    def test_auto_edit_plays_the_show_and_can_be_skipped(self):
        from editroom import auto

        project = self.load_project()
        asset = project.assets[0]
        decision = auto.Decision(
            shots=[
                auto.Shot(asset=asset, source=0.0, duration=3.0),
                auto.Shot(asset=asset, source=4.0, duration=2.0),
            ],
            title="秋天",
        )
        with mock.patch.object(auto, "plan", return_value=decision):
            self.window.auto_edit()
        show = self.window._magic_show
        self.assertIsNotNone(show)
        kinds = [task.kind for task in show.tasks]
        # 四段演出：粗剪 V2 → 切头尾 → 落到 V1（同期声跟着来）
        self.assertEqual(kinds.count("rough"), 2)
        self.assertEqual(kinds.count("trim"), 2)
        self.assertEqual(kinds.count("move"), 2)
        self.assertLess(kinds.index("rough"), kinds.index("trim"))
        self.assertLess(kinds.index("trim"), kinds.index("move"))
        self.assertEqual(show.tasks, sorted(show.tasks, key=lambda task: task.start))
        self.assertFalse(show.grab().isNull())  # 画面能画出来（手、阶段、进度条）
        show.toggle_pause()
        self.assertTrue(show._paused)
        show.toggle_pause()
        # 点一下就等于演完：覆盖层收起，时间线是成品
        show.finish_now()
        self.assertIsNone(self.window._magic_show)
        self.assertEqual(len(self.window.project.video_tracks()), 2)
        video = self.window.project.clips_on(self.window.project.video_tracks()[0].id)
        self.assertEqual([round(clip.duration, 2) for clip in video], [3.0, 2.0])

    def test_inspector_binds_selection(self):
        project = self.load_project()
        self.window.show()
        self.app.processEvents()
        self.window.seek(1)
        self.window._selection_changed([project.clips[0].id])
        self.app.processEvents()
        self.assertTrue(self.window.inspector.timing_group.isVisible())
        self.assertAlmostEqual(self.window.inspector.duration_spin.value(), 10.0)

    def test_text_clip_toggle_groups(self):
        project = self.load_project()
        text = Clip(
            kind="text",
            start=0,
            duration=2,
            track_id=project.tracks[0].id,
            text=TextSpec(text="hello"),
        )
        project.clips.append(text)
        project.sanitize()
        self.window._refresh()
        self.window.show()
        self.app.processEvents()
        self.window._selection_changed([text.id])
        self.app.processEvents()
        self.assertTrue(self.window.inspector.text_group.isVisible())

    def test_add_transition_requires_neighbour(self):
        project = self.load_project()
        self.window.seek(4)
        self.window.split_at_playhead()
        right = project.ordered_clips()[1]
        self.window._selection_changed([right.id])
        self.window.add_transition("dissolve")
        self.assertIsNotNone(right.transition_in)

    def test_window_renders(self):
        self.load_project()
        self.window.show()
        self.app.processEvents()
        self.assertFalse(self.window.grab().isNull())

    def test_caption_bar_follows_playhead(self):
        from editroom.model import CaptionBlock

        project = self.load_project()
        project.set_captions([CaptionBlock(2.0, 4.0, "第一句")])
        self.window._refresh()
        self.window.seek(3.0)
        self.assertEqual(self.window.caption_label.text(), "第一句")
        self.window.seek(0.5)
        self.assertEqual(self.window.caption_label.text(), "")

    def test_toggle_and_clear_captions(self):
        from editroom.model import CaptionBlock

        project = self.load_project()
        project.set_captions([CaptionBlock(0.0, 2.0, "字幕")])
        self.window.captions_visible_action.setChecked(False)
        self.assertTrue(project.captions_hidden)
        self.window.captions_visible_action.setChecked(True)
        self.assertFalse(project.captions_hidden)
        self.window.clear_captions()
        self.assertEqual(project.captions, [])

    def test_inspector_applies_ramp_and_moves(self):
        project = self.load_project()
        self.window.show()
        self.app.processEvents()
        clip = project.clips[0]
        self.window._selection_changed([clip.id])
        self.app.processEvents()
        inspector = self.window.inspector
        self.assertEqual(
            [inspector.zoom_move_combo.itemData(i) for i in range(inspector.zoom_move_combo.count())],
            ["", "in", "out", "inOut"],
        )
        inspector.ramp_start.setValue(0.6)
        inspector.ramp_end.setValue(1.8)
        inspector._apply_ramp()
        self.assertIsNotNone(clip.ramp)
        self.assertAlmostEqual(clip.ramp.start_speed, 0.6, places=3)
        inspector.zoom_move_combo.setCurrentIndex(1)
        self.assertIsNotNone(clip.transform.zoom_move)
        inspector.pan_move_combo.setCurrentIndex(1)
        self.assertIsNotNone(clip.transform.x_move)
        inspector.enhance_combo.setCurrentIndex(2)
        self.assertEqual(clip.enhance, "voice")

    def test_export_dialog_offers_captions(self):
        from editroom.app import ExportDialog
        from editroom.model import CaptionBlock

        project = self.load_project()
        project.set_captions([CaptionBlock(0, 1, "甲")])
        dialog = ExportDialog(project, self.window)
        self.assertTrue(dialog.include_captions.isEnabled())
        self.assertTrue(dialog.result_settings().include_captions)
        dialog.deleteLater()

    def test_magic_dialog_cuts_timeline(self):
        from editroom.app import MagicDialog

        project = self.load_project()
        dialog = MagicDialog(self.window)
        dialog.input.setPlainText("每 3 秒切一刀")
        dialog.run_request()
        self.assertGreater(len(project.clips), 1)
        self.assertIn("切", dialog.log.text())
        dialog.deleteLater()

    def test_agent_bridge_edits_the_open_project(self):
        project = self.load_project()
        response = self.window._handle_agent_message(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {
                    "name": "set_speed",
                    "arguments": {"clip_id": project.clips[0].id, "speed": 2},
                },
            }
        )
        self.assertFalse(response["result"]["isError"])
        self.assertAlmostEqual(project.clips[0].speed, 2.0, places=3)
        self.assertTrue(self.window.dirty)

    def test_agent_notification_gets_a_reply(self):
        response = self.window._handle_agent_message(
            {"jsonrpc": "2.0", "method": "notifications/initialized"}
        )
        self.assertEqual(response["jsonrpc"], "2.0")

    # -- tabs --------------------------------------------------------------
    def test_tabs_keep_projects_apart(self):
        first = self.load_project()
        self.window.new_project()
        self.assertEqual(self.window.tabs.count(), 2)
        self.assertIsNone(self.window.project)
        second = make_project()
        self.window.project = second
        self.window._refresh()
        self.window._activate_doc(0)
        self.assertIs(self.window.project, first)
        self.window._activate_doc(1)
        self.assertIs(self.window.project, second)

    def test_closing_a_tab_returns_to_the_other_project(self):
        first = self.load_project()
        self.window.new_project()
        self.window.project = make_project()
        self.window._refresh()
        self.window.close_tab()
        self.assertEqual(self.window.tabs.count(), 1)
        self.assertIs(self.window.project, first)

    def test_tab_title_marks_unsaved_changes(self):
        self.load_project()
        self.window.dirty = True
        self.window._refresh()
        self.assertTrue(self.window.tabs.tabText(0).startswith("● "))
        self.window.dirty = False
        self.window._refresh()
        self.assertEqual(self.window.tabs.tabText(0), "未命名")

    def test_cycle_tabs(self):
        first = self.load_project()
        self.window.new_project()
        second = make_project()
        self.window.project = second
        self.window._refresh()
        self.window._cycle_tab(-1)
        self.assertIs(self.window.project, first)
        self.window._cycle_tab(1)
        self.assertIs(self.window.project, second)

    # -- media bin ---------------------------------------------------------
    def test_bin_search_filters_assets(self):
        project = self.load_project()
        project.assets.append(
            MediaAsset(
                id="asset-2",
                path="C:/video/other.mp4",
                name="other.mp4",
                duration=5,
                width=640,
                height=360,
                fps=30,
                has_audio=False,
            )
        )
        self.window._refresh()
        self.assertEqual(self.window.bin.count(), 2)
        self.window.bin_search.setText("other")
        self.assertEqual(self.window.bin.count(), 1)
        self.assertEqual(self.window.bin.item(0).text().splitlines()[0], "other.mp4")
        self.window.bin_search.clear()
        self.assertEqual(self.window.bin.count(), 2)

    def test_bin_search_matches_captions(self):
        project = self.load_project()
        project.captions = [CaptionBlock(start=0, end=3, text="欢迎来到本节目")]
        hits = self.window._bin_search(None, "欢迎")
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0][0].id, "asset-1")
        self.assertIn("欢迎", hits[0][2])
        self.assertEqual(self.window._bin_search(None, "无关"), [])

    def test_media_folder_groups_assets(self):
        project = self.load_project()
        project.media_folders.append(self._tmp.name)
        self.window._refresh()
        texts = [self.window.bin.item(row).text() for row in range(self.window.bin.count())]
        # The linked folder is a tile of its own; its media is inside it, so the panel shows both.
        self.assertEqual(texts[0], Path(self._tmp.name).name)
        self.assertEqual(self.window.bin.item(0).data(FOLDER_ROLE), self._tmp.name)
        self.assertEqual(texts[1], "source.mp4")
        self.window.remove_media_folder(self._tmp.name)
        self.assertEqual(project.media_folders, [])

    # -- shortcuts ---------------------------------------------------------
    def test_plain_key_shortcut_splits(self):
        self.load_project()
        self.window.seek(4)
        self.window.keyPressEvent(
            QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_S, Qt.KeyboardModifier.NoModifier, "s")
        )
        self.assertEqual(len(self.window.project.clips), 2)

    def test_shortcut_dialog_records_a_key(self):
        self.load_project()
        dialog = ShortcutsDialog(self.window)
        item = None
        for index in range(dialog.tree.topLevelItemCount()):
            parent = dialog.tree.topLevelItem(index)
            for child_index in range(parent.childCount()):
                child = parent.child(child_index)
                if child.data(0, Qt.ItemDataRole.UserRole) == "split":
                    item = child
        self.assertIsNotNone(item)
        dialog.tree.setCurrentItem(item)
        dialog.start_recording()
        dialog.eventFilter(
            dialog,
            QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_J, Qt.KeyboardModifier.ControlModifier, "j"),
        )
        self.assertEqual(self.window.shortcuts.combos("split"), [KeyCombo("j", ctrl=True)])
        self.assertTrue((Path(self._tmp.name) / "shortcuts.json").is_file())
        self.assertEqual(
            self.window._menu_shortcuts["split"].shortcut().toString(), "Ctrl+J"
        )
        dialog.deleteLater()

    # -- clip actions ------------------------------------------------------
    def test_copy_and_paste_properties(self):
        project = self.load_project()
        self.window.seek(4)
        self.window.split_at_playhead()
        left, right = project.ordered_clips()
        left.grade.saturation = 1.6
        left.transform.scale = 0.7
        self.window._selection_changed([left.id])
        self.window.copy_properties()
        self.window._selection_changed([right.id])
        self.window.paste_properties()
        self.assertAlmostEqual(right.grade.saturation, 1.6)
        self.assertAlmostEqual(right.transform.scale, 0.7)

    def test_duplicate_puts_a_copy_after_the_clip(self):
        project = self.load_project()
        self.window._selection_changed([project.clips[0].id])
        self.window.duplicate_selection()
        self.assertEqual(len(project.clips), 2)
        self.assertAlmostEqual(project.clips[1].start, 10.0)

    def test_freeze_frame_holds_the_frame(self):
        project = self.load_project()
        self.window._selection_changed([project.clips[0].id])
        self.window.seek(4)
        self.window.freeze_frame(1.0)
        frozen = [clip for clip in project.clips if clip.freeze]
        self.assertEqual(len(frozen), 1)
        self.assertAlmostEqual(frozen[0].start, 4)
        self.assertAlmostEqual(project.duration, 11.0)

    def test_ripple_trim_start_closes_the_gap(self):
        project = self.load_project()
        self.window.seek(7)
        self.window.split_at_playhead()
        self.window.seek(3)
        self.window.ripple_trim(True)
        left, right = project.ordered_clips()
        self.assertAlmostEqual(left.start, 0)
        self.assertAlmostEqual(left.end, 4)
        self.assertAlmostEqual(right.start, 4)
        self.assertAlmostEqual(right.end, 7)

    def test_jump_between_edit_points(self):
        project = self.load_project()
        self.window.seek(4)
        self.window.split_at_playhead()
        self.window.seek(0)
        self.window.jump_edit(1)
        self.assertAlmostEqual(self.window.playhead, 4)
        self.window.jump_edit(1)
        self.assertAlmostEqual(self.window.playhead, 10)
        self.window.jump_edit(-1)
        self.assertAlmostEqual(self.window.playhead, 4)

    def test_cut_tool_splits_where_clicked(self):
        project = self.load_project()
        self.window.set_tool("cut")
        self.assertEqual(self.window.timeline.tool, "cut")
        self.window.seek(3)
        self.window._cut_at_clip(project.clips[0].id)
        self.assertEqual(len(project.clips), 2)
        self.window.set_tool("select")
        self.assertEqual(self.window.timeline.tool, "select")

    # -- drag and drop -----------------------------------------------------
    def test_dropped_media_is_imported(self):
        asset = MediaAsset(
            id="asset-drop",
            path=str(Path(self._tmp.name) / "dropped.mp4"),
            name="dropped.mp4",
            duration=5,
            width=640,
            height=360,
            fps=30,
            has_audio=False,
        )
        with mock.patch("editroom.app.probe_media", return_value=asset):
            self.window.open_paths([Path(asset.path)])
        self.assertIsNotNone(self.window.project)
        self.assertEqual(len(self.window.project.clips), 1)
        self.assertTrue(self.window.dirty)

    def test_dropped_project_opens_in_a_tab(self):
        from editroom.project_io import save_project

        directory = Path(self._tmp.name)
        media = directory / "source.mp4"
        media.write_bytes(b"stub")
        project = make_project()
        project.assets[0].path = str(media)
        path = directory / "drop.editroom.json"
        save_project(project, path)

        self.window.open_paths([path])
        self.assertEqual(self.window.tabs.count(), 1)
        self.assertEqual(self.window.tabs.tabText(0), "drop.editroom.json")
        self.assertIsNotNone(self.window.project)

    # -- media previews ----------------------------------------------------
    def test_cached_thumbnail_shows_in_the_bin(self):
        project = self.load_project()
        path = Path(self._tmp.name) / "thumb.png"
        pixmap = QPixmap(16, 16)
        pixmap.fill(QColor("#FF4A1C"))
        self.assertTrue(pixmap.save(str(path)))
        self.window._thumb_cache[project.assets[0].id] = str(path)
        self.window._refresh()
        self.assertFalse(self.window.bin.item(0).icon().isNull())

    def test_waveforms_are_stored_per_asset(self):
        project = self.load_project()
        self.window.timeline.waveforms[project.assets[0].id] = [0.1, 0.4, 0.9]
        self.window.timeline.update()
        self.assertEqual(len(self.window.timeline.waveforms[project.assets[0].id]), 3)

    def test_audio_scrubbing_toggle(self):
        self.assertFalse(self.window.audio_scrubbing)
        self.window.toggle_audio_scrubbing()
        self.assertTrue(self.window.audio_scrubbing)
        self.window.toggle_audio_scrubbing()
        self.assertFalse(self.window.audio_scrubbing)

    # -- caption lane ------------------------------------------------------
    def test_caption_lane_hit_test(self):
        from editroom.model import CaptionBlock

        project = self.load_project()
        project.set_captions([CaptionBlock(0.0, 5.0, "甲")])
        self.window._refresh()
        self.window.timeline.resize(900, 420)
        x = self.window.timeline._x(2.0)
        self.assertEqual(self.window.timeline._caption_at(x), 0)
        self.assertIsNone(self.window.timeline._caption_at(self.window.timeline._x(8.0)))

    def test_caption_edit_and_delete(self):
        from editroom.model import CaptionBlock

        project = self.load_project()
        project.set_captions([CaptionBlock(1.0, 2.0, "旧字幕")])
        self.window._refresh()
        self.window._apply_caption_edit(0, "新字幕", 1.5, 3.0)
        self.assertEqual(project.captions[0].text, "新字幕")
        self.assertAlmostEqual(project.captions[0].start, 1.5)
        self.assertTrue(self.window.dirty)
        self.window._delete_caption(0)
        self.assertEqual(project.captions, [])

    def test_dynamic_range_switch(self):
        project = self.load_project()
        self.assertFalse(project.hdr)
        self.window.set_hdr(True)
        self.assertTrue(self.window.project.hdr)
        self.assertTrue(self.window.range_hdr_action.isChecked())
        self.assertFalse(self.window.range_sdr_action.isChecked())
        self.assertTrue(self.window.dirty)
        self.window.set_hdr(False)
        self.assertFalse(self.window.project.hdr)
        self.assertTrue(self.window.range_sdr_action.isChecked())


class TimelineThumbnailTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _widget(self, on: bool):
        from editroom.timeline import TimelineWidget

        widget = TimelineWidget()
        widget.resize(1000, 320)
        widget.project = make_project()
        widget.set_thumbnails(on)
        return widget

    def test_painting_with_thumbnails_asks_for_frames(self):
        widget = self._widget(True)
        self.assertTrue(widget.show_thumbnails)
        widget.grab()
        self.assertTrue(widget.filmstrip._busy)

    def test_painting_is_flat_when_thumbnails_are_off(self):
        widget = self._widget(False)
        widget.grab()
        self.assertFalse(widget.filmstrip._busy)

    def test_toggling_flips_the_pictures(self):
        widget = self._widget(True)
        widget.toggle_thumbnails()
        self.assertFalse(widget.show_thumbnails)
        widget.set_thumbnails(True)
        self.assertTrue(widget.show_thumbnails)


if __name__ == "__main__":
    unittest.main()
