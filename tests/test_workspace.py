import unittest
from pathlib import Path

from editroom.model import MediaAsset, Project
from editroom.workspace import MAX_HISTORY, Document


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


class DocumentTests(unittest.TestCase):
    def test_title_follows_the_file(self):
        document = Document()
        self.assertEqual(document.title, "未命名")
        document.path = Path("C:/cut/film.editroom.json")
        self.assertEqual(document.title, "film.editroom.json")

    def test_checkpoint_undo_redo(self):
        document = Document(project=make_project())
        document.checkpoint()
        document.project.clips.clear()
        self.assertTrue(document.undo())
        self.assertEqual(len(document.project.clips), 1)
        self.assertTrue(document.redo())
        self.assertEqual(document.project.clips, [])

    def test_undo_without_history_does_nothing(self):
        document = Document(project=make_project())
        self.assertFalse(document.undo())
        self.assertFalse(document.redo())
        self.assertEqual(len(document.project.clips), 1)

    def test_history_is_capped(self):
        document = Document(project=make_project())
        for _ in range(MAX_HISTORY + 20):
            document.checkpoint()
        self.assertEqual(len(document.undo_stack), MAX_HISTORY)

    def test_a_new_edit_clears_redo(self):
        document = Document(project=make_project())
        document.checkpoint()
        document.project.clips.clear()
        document.undo()
        self.assertTrue(document.redo_stack)
        document.checkpoint()
        self.assertEqual(document.redo_stack, [])


if __name__ == "__main__":
    unittest.main()
