"""Filmstrip frames for the timeline: one JPEG per source-time grid cell, made off the UI thread.

Port of the Mac's filmstrip cache (MediaStore.thumbnail): the painter asks for the frames it
needs, gets whatever is already made, and the rest arrive a moment later.
"""

from __future__ import annotations

import queue
import threading

from PySide6.QtGui import QPixmap

from . import thumbs

MAX_TILES = 240
MAX_QUEUE = 160


def step_for(speed: float, pps: float, tile_width: float, start: float = 1.0 / thumbs.GRID) -> float:
    """Source seconds per tile: the smallest power of two that keeps tiles a thumbnail wide."""
    step = start
    safe_speed = max(speed, 0.01)
    while step / safe_speed * pps < tile_width and step < 16384:
        step *= 2
    return step


class Filmstrip:
    """Makes the frames the painter is missing, and hands them back once they exist."""

    def __init__(self, height: int = thumbs.FRAME_HEIGHT) -> None:
        self.height = height
        self._images: dict[tuple[str, float], QPixmap | None] = {}
        self._busy: set[tuple[str, float]] = set()
        self._requests: queue.Queue = queue.Queue()
        self._made: queue.Queue = queue.Queue()
        self._thread: threading.Thread | None = None

    def image(self, asset_id: str, path: str, at: float) -> QPixmap | None:
        """The frame at `at` (seconds in the file), or None while it's being made."""
        key = (asset_id, thumbs.frame_grid(at))
        if key in self._images:
            return self._images[key]
        if path and key not in self._busy and self._requests.qsize() < MAX_QUEUE:
            self._busy.add(key)
            self._ensure_thread()
            self._requests.put((key, path, key[1]))
        return None

    def poll(self) -> bool:
        """Load the frames that arrived; True when something new can be drawn (GUI thread)."""
        changed = False
        while True:
            try:
                key, made = self._made.get_nowait()
            except queue.Empty:
                return changed
            self._busy.discard(key)
            pixmap = QPixmap(str(made)) if made is not None else None
            self._images[key] = pixmap if pixmap is not None and not pixmap.isNull() else None
            changed = True

    def clear(self) -> None:
        """Forget everything (a new project shows different frames)."""
        self._images.clear()

    def _ensure_thread(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._work, daemon=True)
            self._thread.start()

    def _work(self) -> None:
        while True:
            key, path, at = self._requests.get()
            try:
                made = thumbs.frame(path, at, self.height)
            except Exception:  # noqa: BLE001 - a frame that can't be made just isn't drawn
                made = None
            self._made.put((key, made))
