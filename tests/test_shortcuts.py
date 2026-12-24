import tempfile
import unittest
from pathlib import Path

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeyEvent

from editroom.shortcuts import ACTIONS, ACTION_BY_ID, KeyCombo, ShortcutStore


def key_press(key, modifiers, text="") -> QKeyEvent:
    return QKeyEvent(QEvent.Type.KeyPress, key, modifiers, text)


class KeyComboTests(unittest.TestCase):
    def test_display(self):
        self.assertEqual(KeyCombo("space").display(), "空格")
        self.assertEqual(KeyCombo("s", ctrl=True, shift=True).display(), "Ctrl+Shift+S")
        self.assertEqual(KeyCombo("delete").display(), "Delete")
        self.assertEqual(KeyCombo("left").display(), "←")
        self.assertEqual(KeyCombo("f", alt=True).display(), "Alt+F")

    def test_sequence(self):
        self.assertEqual(KeyCombo("s", ctrl=True).sequence().toString(), "Ctrl+S")
        self.assertEqual(KeyCombo("space").sequence().toString(), "Space")
        self.assertEqual(KeyCombo("=", ctrl=True).sequence().toString(), "Ctrl+=")

    def test_typing_keys(self):
        self.assertTrue(KeyCombo("s").types_text)
        self.assertTrue(KeyCombo("delete", shift=True).types_text)
        self.assertFalse(KeyCombo("s", ctrl=True).types_text)
        self.assertFalse(KeyCombo("f", alt=True).types_text)

    def test_from_event(self):
        combo = KeyCombo.from_event(
            key_press(Qt.Key.Key_K, Qt.KeyboardModifier.ControlModifier, "k")
        )
        self.assertEqual(combo, KeyCombo("k", ctrl=True))
        plain = KeyCombo.from_event(key_press(Qt.Key.Key_Space, Qt.KeyboardModifier.NoModifier, " "))
        self.assertEqual(plain, KeyCombo("space"))
        shifted = KeyCombo.from_event(
            key_press(Qt.Key.Key_K, Qt.KeyboardModifier.ShiftModifier, "K")
        )
        self.assertEqual(shifted, KeyCombo("k", shift=True))

    def test_from_event_ignores_escape_and_modifiers(self):
        self.assertIsNone(
            KeyCombo.from_event(key_press(Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier))
        )
        self.assertIsNone(
            KeyCombo.from_event(key_press(Qt.Key.Key_Control, Qt.KeyboardModifier.ControlModifier))
        )


class ActionTableTests(unittest.TestCase):
    def test_ids_unique(self):
        ids = [action.id for action in ACTIONS]
        self.assertEqual(len(ids), len(set(ids)))

    def test_defaults_do_not_collide(self):
        seen: dict[KeyCombo, str] = {}
        for action in ACTIONS:
            for combo in action.defaults:
                self.assertNotIn(combo, seen, f"{action.id} 与 {seen.get(combo)} 用了同一个键")
                seen[combo] = action.id

    def test_groups_and_titles(self):
        for action in ACTIONS:
            self.assertTrue(action.title)
            self.assertTrue(action.group)

    def test_core_actions_match_the_mac_defaults(self):
        split = ACTION_BY_ID["split"]
        self.assertEqual(split.defaults[0], KeyCombo("k", ctrl=True))
        self.assertEqual(ACTION_BY_ID["closeTab"].defaults[0], KeyCombo("w", ctrl=True))
        self.assertEqual(ACTION_BY_ID["playPause"].defaults[0], KeyCombo("space"))


class StoreTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="editroom-keys-")
        self.path = Path(self._tmp.name) / "shortcuts.json"

    def tearDown(self):
        self._tmp.cleanup()

    def test_defaults_without_a_file(self):
        store = ShortcutStore(self.path)
        self.assertEqual(store.combos("open"), list(ACTION_BY_ID["open"].defaults))
        self.assertFalse(store.is_changed("open"))

    def test_set_survives_a_reload(self):
        store = ShortcutStore(self.path)
        self.assertIsNone(store.set("split", KeyCombo("j", ctrl=True)))
        reloaded = ShortcutStore(self.path)
        self.assertEqual(reloaded.combos("split"), [KeyCombo("j", ctrl=True)])
        self.assertTrue(reloaded.is_changed("split"))

    def test_set_moves_the_key_off_another_action(self):
        store = ShortcutStore(self.path)
        taken = store.set("undo", KeyCombo("s", ctrl=True))
        self.assertEqual(taken, "save")
        self.assertEqual(store.combos("save"), [])

    def test_clear_and_reset(self):
        store = ShortcutStore(self.path)
        store.clear("undo")
        self.assertEqual(store.combos("undo"), [])
        store.reset("undo")
        self.assertEqual(store.combos("undo"), list(ACTION_BY_ID["undo"].defaults))
        store.set("redo", KeyCombo("r", ctrl=True))
        store.reset_all()
        self.assertEqual(store.changed, {})
        self.assertFalse(self.path.read_text(encoding="utf-8").count("redo"))

    def test_action_for(self):
        store = ShortcutStore(self.path)
        self.assertEqual(store.action_for(KeyCombo("space")).id, "playPause")
        self.assertIsNone(store.action_for(KeyCombo("f12")))

    def test_broken_file_is_ignored(self):
        self.path.write_text("{not json", encoding="utf-8")
        store = ShortcutStore(self.path)
        self.assertEqual(store.changed, {})
        self.assertEqual(store.combos("split"), list(ACTION_BY_ID["split"].defaults))


if __name__ == "__main__":
    unittest.main()
