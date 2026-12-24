"""The Media panel's folders: the linked folders at the top, then down into them and back out."""

import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication

from editroom.app import ASSET_ROLE, DETAIL_ROLE, FOLDER_ROLE, MainWindow
from editroom.model import MediaAsset, Project


def make_asset(asset_id: str, path: Path, duration: float = 2.0) -> MediaAsset:
    return MediaAsset(
        id=asset_id,
        path=str(path),
        name=path.name,
        duration=duration,
        width=1920,
        height=1080,
        fps=30,
        has_audio=False,
    )


class BinFolderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="editroom-bin-")
        self.root = Path(self._tmp.name) / "素材"
        self.child = self.root / "花絮"
        self.child.mkdir(parents=True)
        self.asset_a = make_asset("asset-a", self.root / "a.mp4")
        self.asset_b = make_asset("asset-b", self.child / "b.mp4")
        self.window = MainWindow(
            shortcut_path=Path(self._tmp.name) / "shortcuts.json",
            settings=QSettings(str(Path(self._tmp.name) / "settings.ini"), QSettings.Format.IniFormat),
        )
        project = Project.from_asset(self.asset_a)
        project.assets.append(self.asset_b)
        project.media_folders = [str(self.root)]
        self.window.project = project
        self.window._refresh()
        self.project = project

    def tearDown(self):
        for worker in (self.window._waveform_worker, self.window._thumb_worker):
            if worker is not None:
                worker.wait(8000)
        self.window.deleteLater()
        self.app.processEvents()
        self._tmp.cleanup()

    def names(self) -> list[str]:
        return [self.window.bin.item(row).text() for row in range(self.window.bin.count())]

    def test_top_level_lists_the_linked_folder(self):
        self.assertEqual(self.names(), ["素材"])
        item = self.window.bin.item(0)
        self.assertEqual(Path(item.data(FOLDER_ROLE)), self.root)
        self.assertIsNone(item.data(ASSET_ROLE))

    def test_opening_a_folder_shows_its_subfolders_and_own_media(self):
        self.window._open_bin_folder(str(self.root))
        self.assertEqual(self.names(), ["花絮", "a.mp4"])
        self.assertEqual(self.window.bin.item(0).data(DETAIL_ROLE), "1 个素材")
        self.assertEqual(self.window.bin.item(1).data(ASSET_ROLE), "asset-a")
        self.assertTrue(self.window.bin_back.isVisibleTo(self.window))
        self.assertEqual(self.window.bin_path.text(), "素材")
        self.assertEqual(self.window.bin_search.placeholderText(), "搜索文件夹")

    def test_drilling_down_and_back_up(self):
        self.window._open_bin_folder(str(self.root))
        self.window._open_bin_folder(str(self.child))
        self.assertEqual(self.names(), ["b.mp4"])
        self.assertEqual(self.window.bin_path.text(), "素材 › 花絮")
        self.window._bin_up()
        self.assertEqual(self.names(), ["花絮", "a.mp4"])
        self.window._bin_up()
        self.assertEqual(self.names(), ["素材"])
        self.assertFalse(self.window.bin_back.isVisibleTo(self.window))
        self.assertEqual(self.window.bin_search.placeholderText(), "搜索")

    def test_an_asset_that_is_loose_sits_at_the_top(self):
        loose = make_asset("asset-loose", Path(self._tmp.name) / "loose.mp4")
        self.project.assets.append(loose)
        self.window._refresh()
        self.assertEqual(self.names(), ["素材", "loose.mp4"])
        self.assertEqual(self.window.bin.item(1).data(ASSET_ROLE), "asset-loose")

    def test_searching_a_folder_finds_what_is_below_it(self):
        self.window._open_bin_folder(str(self.root))
        self.window.bin_search.setText("b")
        self.assertEqual(self.names(), ["b.mp4"])
        self.assertIn("花絮", self.window.bin.item(0).data(DETAIL_ROLE))
        self.assertEqual(self.window.bin.item(0).data(ASSET_ROLE), "asset-b")

    def test_searching_at_the_top_searches_everything(self):
        self.window.bin_search.setText("b")
        self.assertEqual(self.names(), ["b.mp4"])
        self.window.bin_search.clear()
        self.assertEqual(self.names(), ["素材"])

    def test_a_removed_linked_folder_returns_to_the_top(self):
        self.window._open_bin_folder(str(self.child))
        self.window.remove_media_folder(str(self.root))
        self.assertIsNone(self.window._bin_folder)
        # The media stays in the project, so it shows at the top as loose files.
        self.assertEqual(self.names(), ["a.mp4", "b.mp4"])

    def test_a_new_project_starts_at_the_top(self):
        self.window._open_bin_folder(str(self.child))
        other = Project.from_asset(self.asset_a)
        self.window.documents[self.window.current_doc].project = other
        self.window._refresh()
        self.assertIsNone(self.window._bin_folder)


if __name__ == "__main__":
    unittest.main()
