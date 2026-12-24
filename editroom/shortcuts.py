"""Keyboard shortcuts: the action table and the person's changes.

Port of Editroom/App/Shortcuts.swift. macOS ⌘ becomes Ctrl and ⌥ becomes Alt;
everything else (the action ids, titles, groups and default keys) matches the
original, so a shortcut learned on one platform works on the other.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QKeyCombination, Qt
from PySide6.QtGui import QKeySequence

_NAMED: dict[str, int] = {
    "space": int(Qt.Key.Key_Space),
    "tab": int(Qt.Key.Key_Tab),
    "backspace": int(Qt.Key.Key_Backspace),
    "return": int(Qt.Key.Key_Return),
    "delete": int(Qt.Key.Key_Delete),
    "home": int(Qt.Key.Key_Home),
    "end": int(Qt.Key.Key_End),
    "left": int(Qt.Key.Key_Left),
    "up": int(Qt.Key.Key_Up),
    "right": int(Qt.Key.Key_Right),
    "down": int(Qt.Key.Key_Down),
    "pageUp": int(Qt.Key.Key_PageUp),
    "pageDown": int(Qt.Key.Key_PageDown),
}

_SYMBOLS: dict[str, int] = {
    "=": int(Qt.Key.Key_Equal),
    "-": int(Qt.Key.Key_Minus),
    "+": int(Qt.Key.Key_Plus),
    "[": int(Qt.Key.Key_BracketLeft),
    "]": int(Qt.Key.Key_BracketRight),
    "\\": int(Qt.Key.Key_Backslash),
    ",": int(Qt.Key.Key_Comma),
    ".": int(Qt.Key.Key_Period),
    "/": int(Qt.Key.Key_Slash),
    ";": int(Qt.Key.Key_Semicolon),
    "'": int(Qt.Key.Key_Apostrophe),
    "`": int(Qt.Key.Key_QuoteLeft),
}

_LABELS: dict[str, str] = {
    "space": "空格",
    "tab": "Tab",
    "backspace": "Backspace",
    "return": "Enter",
    "delete": "Delete",
    "home": "Home",
    "end": "End",
    "left": "←",
    "up": "↑",
    "right": "→",
    "down": "↓",
    "pageUp": "PgUp",
    "pageDown": "PgDn",
}

_MODIFIER_KEYS = {
    int(Qt.Key.Key_Control),
    int(Qt.Key.Key_Shift),
    int(Qt.Key.Key_Alt),
    int(Qt.Key.Key_Meta),
    int(Qt.Key.Key_unknown),
}


def _qt_key(key: str) -> int | None:
    if key in _NAMED:
        return _NAMED[key]
    if key in _SYMBOLS:
        return _SYMBOLS[key]
    if len(key) == 1 and key.isalnum():
        return int(Qt.Key(ord(key.upper())))
    return None


def _name_for(code: int) -> str | None:
    for name, value in _NAMED.items():
        if value == code:
            return name
    for name, value in _SYMBOLS.items():
        if value == code:
            return name
    if 0x41 <= code <= 0x5A or 0x30 <= code <= 0x39:
        return chr(code).lower()
    return None


@dataclass(frozen=True)
class KeyCombo:
    """A key and its modifiers, like Ctrl+Shift+S or 空格."""

    key: str
    ctrl: bool = False
    shift: bool = False
    alt: bool = False

    @property
    def types_text(self) -> bool:
        """Plain and Shift-only keys are typing in a text field; Ctrl/Alt ones never are."""
        return not self.ctrl and not self.alt

    def display(self) -> str:
        label = _LABELS.get(self.key)
        if label is None:
            label = self.key.upper() if len(self.key) == 1 else self.key
        parts = []
        if self.ctrl:
            parts.append("Ctrl")
        if self.alt:
            parts.append("Alt")
        if self.shift:
            parts.append("Shift")
        parts.append(label)
        return "+".join(parts)

    def sequence(self) -> QKeySequence:
        code = _qt_key(self.key)
        if code is None:
            return QKeySequence()
        modifiers = Qt.KeyboardModifier.NoModifier
        if self.ctrl:
            modifiers |= Qt.KeyboardModifier.ControlModifier
        if self.shift:
            modifiers |= Qt.KeyboardModifier.ShiftModifier
        if self.alt:
            modifiers |= Qt.KeyboardModifier.AltModifier
        return QKeySequence(QKeyCombination(modifiers, Qt.Key(code)))

    def to_dict(self) -> dict:
        return {"key": self.key, "ctrl": self.ctrl, "shift": self.shift, "alt": self.alt}

    @classmethod
    def from_dict(cls, data: dict) -> "KeyCombo | None":
        key = data.get("key")
        if not isinstance(key, str) or not key:
            return None
        return cls(
            key,
            ctrl=bool(data.get("ctrl")),
            shift=bool(data.get("shift")),
            alt=bool(data.get("alt")),
        )

    @classmethod
    def from_event(cls, event) -> "KeyCombo | None":
        """The combo a key press makes (nil for Escape or a bare modifier)."""
        code = int(event.key())
        if code in _MODIFIER_KEYS or code == int(Qt.Key.Key_Escape):
            return None
        name = _name_for(code)
        if name is None:
            text = event.text() or ""
            if len(text) != 1 or not text.isprintable() or text.isspace():
                return None
            name = text.lower()
        modifiers = event.modifiers()
        return cls(
            name,
            ctrl=bool(modifiers & Qt.KeyboardModifier.ControlModifier),
            shift=bool(modifiers & Qt.KeyboardModifier.ShiftModifier),
            alt=bool(modifiers & Qt.KeyboardModifier.AltModifier),
        )


@dataclass(frozen=True)
class ShortcutAction:
    """Everything that has a keyboard shortcut."""

    id: str
    title: str
    group: str
    defaults: tuple[KeyCombo, ...]
    in_menu: bool = True


def _c(key: str, ctrl: bool = False, shift: bool = False, alt: bool = False) -> KeyCombo:
    return KeyCombo(key, ctrl=ctrl, shift=shift, alt=alt)


ACTIONS: tuple[ShortcutAction, ...] = (
    # File
    ShortcutAction("new", "新建项目", "文件", (_c("n", ctrl=True),)),
    ShortcutAction("open", "打开项目…", "文件", (_c("o", ctrl=True),)),
    ShortcutAction("save", "保存项目", "文件", (_c("s", ctrl=True),)),
    ShortcutAction("saveAs", "另存为…", "文件", (_c("s", ctrl=True, shift=True),)),
    ShortcutAction("importMedia", "导入素材…", "文件", (_c("i", ctrl=True),)),
    ShortcutAction("export", "导出…", "文件", (_c("e", ctrl=True),)),
    # Tabs
    ShortcutAction("closeTab", "关闭标签页", "标签页", (_c("w", ctrl=True),)),
    ShortcutAction("previousTab", "上一个标签页", "标签页", (_c("[", ctrl=True, shift=True),)),
    ShortcutAction("nextTab", "下一个标签页", "标签页", (_c("]", ctrl=True, shift=True),)),
    # Edit
    ShortcutAction("undo", "撤销", "编辑", (_c("z", ctrl=True),)),
    ShortcutAction("redo", "重做", "编辑", (_c("z", ctrl=True, shift=True), _c("y", ctrl=True))),
    ShortcutAction("copyProperties", "复制片段属性", "编辑", (_c("c", ctrl=True, alt=True),)),
    ShortcutAction("pasteProperties", "粘贴片段属性", "编辑", (_c("v", ctrl=True, alt=True),)),
    ShortcutAction("copyGrade", "复制调色", "编辑", (_c("c", ctrl=True, shift=True),)),
    ShortcutAction("pasteGrade", "粘贴调色", "编辑", (_c("v", ctrl=True, shift=True),)),
    # Playback
    ShortcutAction("playPause", "播放 / 暂停", "播放", (_c("space"),), in_menu=False),
    ShortcutAction("stepBack", "后退一帧", "播放", (_c("left"),), in_menu=False),
    ShortcutAction("stepForward", "前进一帧", "播放", (_c("right"),), in_menu=False),
    ShortcutAction(
        "previousEdit", "上一个剪辑点", "播放", (_c("up"), _c("left", shift=True)), in_menu=False
    ),
    ShortcutAction(
        "nextEdit", "下一个剪辑点", "播放", (_c("down"), _c("right", shift=True)), in_menu=False
    ),
    ShortcutAction("goToStart", "回到开头", "播放", (_c("home"),), in_menu=False),
    ShortcutAction("goToEnd", "跳到结尾", "播放", (_c("end"),), in_menu=False),
    ShortcutAction("loop", "循环播放", "播放", (_c("l"),), in_menu=False),
    ShortcutAction("fullScreenViewer", "全屏预览", "播放", (_c("f"),), in_menu=False),
    # Tools
    ShortcutAction("selectTool", "选择工具", "工具", (_c("v"),), in_menu=False),
    ShortcutAction("cutTool", "剪切工具", "工具", (_c("c"),), in_menu=False),
    # Clip
    ShortcutAction("split", "在播放头分割", "片段", (_c("k", ctrl=True), _c("s"))),
    ShortcutAction("addDissolve", "添加叠化转场", "片段", (_c("d", ctrl=True),)),
    ShortcutAction("detachAudio", "分离音频", "片段", (_c("l", ctrl=True, shift=True),)),
    ShortcutAction("duplicate", "复制片段", "片段", (_c("d", ctrl=True, shift=True),)),
    ShortcutAction("freezeFrame", "冻结帧", "片段", (_c("f", alt=True),)),
    ShortcutAction("reverse", "倒放", "片段", (_c("r", alt=True),)),
    ShortcutAction("delete", "提取删除（保留空隙）", "片段", (_c("delete", shift=True),)),
    ShortcutAction("rippleDelete", "波纹删除", "片段", (_c("delete"),)),
    ShortcutAction("rippleTrimStart", "波纹裁剪开头到播放头", "片段", (_c("q"),)),
    ShortcutAction("rippleTrimEnd", "波纹裁剪结尾到播放头", "片段", (_c("w"),)),
    ShortcutAction("addText", "添加文字", "片段", (_c("t", ctrl=True),)),
    ShortcutAction("revealInMedia", "在素材库中显示", "片段", (_c("f", shift=True),)),
    # Mark
    ShortcutAction("addMarker", "添加标记", "标记", (_c("m"),)),
    ShortcutAction("setIn", "设置入点", "标记", (_c("i"),)),
    ShortcutAction("setOut", "设置出点", "标记", (_c("o"), _c("i", shift=True))),
    ShortcutAction("clearInOut", "清除入点 / 出点", "标记", (_c("x", shift=True),)),
    # View
    ShortcutAction("zoomIn", "放大时间线", "视图", (_c("=", ctrl=True), _c("="))),
    ShortcutAction("zoomOut", "缩小时间线", "视图", (_c("-", ctrl=True), _c("-"))),
    ShortcutAction("zoomToFit", "适应窗口", "视图", (_c("0", ctrl=True), _c("z", shift=True), _c("\\"))),
    ShortcutAction("snapping", "切换吸附", "视图", (_c("n"),)),
    ShortcutAction("audioScrubbing", "音频擦洗", "视图", (_c("s", shift=True),), in_menu=False),
)

ACTION_BY_ID: dict[str, ShortcutAction] = {action.id: action for action in ACTIONS}

GROUPS: tuple[str, ...] = ("文件", "标签页", "编辑", "播放", "工具", "片段", "标记", "视图")


def default_path() -> Path:
    base = os.environ.get("APPDATA")
    root = Path(base) if base else Path.home() / "AppData" / "Roaming"
    return root / "Editroom" / "shortcuts.json"


class ShortcutStore:
    """The shortcuts in use: the defaults, with the person's changes."""

    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path) if path is not None else default_path()
        self.changed: dict[str, list[KeyCombo]] = {}
        self.load()

    # -- reading -----------------------------------------------------------
    def combos(self, action: ShortcutAction | str) -> list[KeyCombo]:
        action_id = action.id if isinstance(action, ShortcutAction) else action
        if action_id in self.changed:
            return list(self.changed[action_id])
        spec = ACTION_BY_ID.get(action_id)
        return list(spec.defaults) if spec else []

    def is_changed(self, action: ShortcutAction | str) -> bool:
        action_id = action.id if isinstance(action, ShortcutAction) else action
        return action_id in self.changed

    def action_for(self, combo: KeyCombo) -> ShortcutAction | None:
        for action in ACTIONS:
            if combo in self.combos(action):
                return action
        return None

    # -- writing -----------------------------------------------------------
    def set(self, action: ShortcutAction | str, combo: KeyCombo) -> str | None:
        """Gives an action one shortcut. Another action using it loses it (returns its id)."""
        action_id = action.id if isinstance(action, ShortcutAction) else action
        taken: str | None = None
        for other in ACTIONS:
            if other.id == action_id:
                continue
            current = self.combos(other)
            if combo in current:
                self.changed[other.id] = [item for item in current if item != combo]
                taken = other.id
        self.changed[action_id] = [combo]
        self.save()
        return taken

    def clear(self, action: ShortcutAction | str) -> None:
        action_id = action.id if isinstance(action, ShortcutAction) else action
        self.changed[action_id] = []
        self.save()

    def reset(self, action: ShortcutAction | str) -> None:
        action_id = action.id if isinstance(action, ShortcutAction) else action
        self.changed.pop(action_id, None)
        self.save()

    def reset_all(self) -> None:
        self.changed.clear()
        self.save()

    # -- persistence -------------------------------------------------------
    def load(self) -> None:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        saved = raw.get("actions") if isinstance(raw, dict) else None
        if not isinstance(saved, dict):
            return
        for action_id, entries in saved.items():
            if action_id not in ACTION_BY_ID or not isinstance(entries, list):
                continue
            combos = [
                combo
                for combo in (
                    KeyCombo.from_dict(entry) for entry in entries if isinstance(entry, dict)
                )
                if combo is not None
            ]
            self.changed[action_id] = combos

    def save(self) -> None:
        payload = {
            "version": 1,
            "actions": {
                action_id: [combo.to_dict() for combo in combos]
                for action_id, combos in self.changed.items()
            },
        }
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except OSError:
            pass
