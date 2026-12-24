"""Documents in tabs (port of Editroom/UI/TabStrip.swift).

Each document keeps what a window used to keep for one project: the project, its
file, whether it has unsaved changes, its undo history and where the person was
looking. The window swaps documents when tabs change.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from pathlib import Path

from .model import Project

MAX_HISTORY = 80


@dataclass
class Document:
    project: Project | None = None
    path: Path | None = None
    dirty: bool = False
    undo_stack: list[Project] = field(default_factory=list)
    redo_stack: list[Project] = field(default_factory=list)
    selected_ids: set[str] = field(default_factory=set)
    current_clip_id: str | None = None
    playhead: float = 0.0

    @property
    def title(self) -> str:
        return self.path.name if self.path else "未命名"

    def checkpoint(self) -> None:
        if self.project is None:
            return
        self.undo_stack.append(copy.deepcopy(self.project))
        if len(self.undo_stack) > MAX_HISTORY:
            self.undo_stack.pop(0)
        self.redo_stack.clear()

    def undo(self) -> bool:
        if self.project is None or not self.undo_stack:
            return False
        self.redo_stack.append(copy.deepcopy(self.project))
        self.project = self.undo_stack.pop()
        return True

    def redo(self) -> bool:
        if self.project is None or not self.redo_stack:
            return False
        self.undo_stack.append(copy.deepcopy(self.project))
        self.project = self.redo_stack.pop()
        return True
