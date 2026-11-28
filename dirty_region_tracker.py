"""Dirty-region bookkeeping for partial UI redraws and scroll compensation."""

from __future__ import annotations

import threading
from dataclasses import dataclass


class DirtyRegionError(ValueError):
    """Raised when a dirty-region operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Rect:
    """Axis-aligned damage rectangle in viewport coordinates."""

    x: int
    y: int
    w: int
    h: int

    @property
    def right(self) -> int:
        return self.x + self.w

    @property
    def bottom(self) -> int:
        return self.y + self.h

    def area(self) -> int:
        return self.w * self.h


class DirtyRegionTracker:
    """Collect damage rectangles, merge them, and hand them to the redrawer."""

    def __init__(self, viewport_w: int, viewport_h: int, *,
                 full_redraw_ratio: float = 0.6) -> None:
        self.viewport_w = viewport_w
        self.viewport_h = viewport_h
        self.full_redraw_ratio = full_redraw_ratio
        self._lock = threading.RLock()

    def set_viewport(self, w: int, h: int) -> None:
        raise NotImplementedError

    def add_rect(self, key: str, rect: Rect) -> None:
        raise NotImplementedError

    def add_scroll(self, dx: int, dy: int) -> None:
        raise NotImplementedError

    def flush(self) -> list[Rect]:
        raise NotImplementedError

    def coverage(self) -> float:
        raise NotImplementedError

    def set_budget(self, n: int) -> None:
        raise NotImplementedError

    def budget(self) -> int:
        raise NotImplementedError

    def pending_count(self) -> int:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError

    def reset_stats(self) -> None:
        raise NotImplementedError
