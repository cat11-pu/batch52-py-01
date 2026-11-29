"""Dirty-region bookkeeping for partial UI redraws and scroll compensation."""

from __future__ import annotations

import heapq
import threading
from dataclasses import dataclass
from typing import Iterable, Sequence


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


_STAT_NAMES = (
    "frames",
    "rects_added",
    "rects_returned",
    "merges",
    "full_redraws",
)


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _rect_key(rect: Rect) -> tuple[int, int, int, int]:
    return rect.y, rect.x, rect.w, rect.h


def _mbr(first: Rect, second: Rect) -> Rect:
    left = min(first.x, second.x)
    top = min(first.y, second.y)
    right = max(first.right, second.right)
    bottom = max(first.bottom, second.bottom)
    return Rect(left, top, right - left, bottom - top)


def _touches_or_overlaps(first_start: int, first_end: int,
                         second_start: int, second_end: int) -> bool:
    return first_start <= second_end and second_start <= first_end


def _overlaps(first_start: int, first_end: int,
              second_start: int, second_end: int) -> bool:
    return first_start < second_end and second_start < first_end


def _mergeable(first: Rect, second: Rect) -> bool:
    """Return whether two damage rectangles belong to one redraw region.

    Positive overlap on either axis is enough when the other axis touches or
    overlaps.  Rectangles that only meet at a corner are deliberately kept
    separate.
    """

    x_touch = _touches_or_overlaps(first.x, first.right,
                                   second.x, second.right)
    y_touch = _touches_or_overlaps(first.y, first.bottom,
                                   second.y, second.bottom)
    x_overlap = _overlaps(first.x, first.right, second.x, second.right)
    y_overlap = _overlaps(first.y, first.bottom, second.y, second.bottom)
    return (x_overlap and y_touch) or (y_overlap and x_touch)


def _merge_regions(rects: Iterable[Rect]) -> tuple[list[Rect], int]:
    """Merge every overlapping or edge-adjacent rectangle deterministically."""

    merged = sorted(rects, key=_rect_key)
    merges = 0

    while True:
        parent = list(range(len(merged)))

        def root(index: int) -> int:
            while parent[index] != index:
                parent[index] = parent[parent[index]]
                index = parent[index]
            return index

        for first_index in range(len(merged)):
            for second_index in range(first_index + 1, len(merged)):
                if _mergeable(merged[first_index], merged[second_index]):
                    first_root = root(first_index)
                    second_root = root(second_index)
                    if first_root != second_root:
                        parent[second_root] = first_root

        components: dict[int, list[Rect]] = {}
        for index, rect in enumerate(merged):
            components.setdefault(root(index), []).append(rect)

        if len(components) == len(merged):
            return merged, merges

        next_rects: list[Rect] = []
        for component in components.values():
            if len(component) == 1:
                next_rects.append(component[0])
                continue
            left = min(rect.x for rect in component)
            top = min(rect.y for rect in component)
            right = max(rect.right for rect in component)
            bottom = max(rect.bottom for rect in component)
            next_rects.append(Rect(left, top, right - left, bottom - top))
            merges += len(component) - 1

        merged = sorted(next_rects, key=_rect_key)


def _fit_budget(rects: Iterable[Rect],
                budget: int) -> tuple[list[Rect], int]:
    """Greedily merge the pair that wastes the least area until within budget."""

    fitted = sorted(rects, key=_rect_key)
    if len(fitted) <= budget:
        return fitted, 0

    next_uid = 0
    nodes: dict[int, Rect] = {}
    for rect in fitted:
        nodes[next_uid] = rect
        next_uid += 1

    heap: list[tuple[int, tuple[int, ...], int, int]] = []

    def push_pair(first_uid: int, second_uid: int) -> None:
        first = nodes[first_uid]
        second = nodes[second_uid]
        if _rect_key(second) < _rect_key(first):
            first, second = second, first
            first_uid, second_uid = second_uid, first_uid
        union = _mbr(first, second)
        waste = union.area() - first.area() - second.area()
        tie_break = _rect_key(first) + _rect_key(second)
        heapq.heappush(
            heap,
            (waste, tie_break, first_uid, second_uid),
        )

    uids = sorted(nodes)
    for first_index, first_uid in enumerate(uids):
        for second_uid in uids[first_index + 1:]:
            push_pair(first_uid, second_uid)

    merges = 0

    while len(nodes) > budget:
        while heap:
            _, _, first_uid, second_uid = heapq.heappop(heap)
            if first_uid in nodes and second_uid in nodes:
                break
        else:
            break

        first = nodes.pop(first_uid)
        second = nodes.pop(second_uid)
        merged_uid = next_uid
        next_uid += 1
        nodes[merged_uid] = _mbr(first, second)
        for other_uid in sorted(nodes):
            if other_uid != merged_uid:
                push_pair(merged_uid, other_uid)
        merges += 1

    return sorted(nodes.values(), key=_rect_key), merges


def _union_area(rects: Sequence[Rect]) -> int:
    """Return the exact area covered by at least one rectangle."""

    if not rects:
        return 0

    events: dict[int, list[tuple[int, int, int]]] = {}
    for rect in rects:
        events.setdefault(rect.x, []).append((1, rect.y, rect.bottom))
        events.setdefault(rect.right, []).append((-1, rect.y, rect.bottom))

    xs = sorted(events)
    active: list[tuple[int, int]] = []
    area = 0

    for x_index in range(len(xs) - 1):
        left = xs[x_index]
        right = xs[x_index + 1]
        for delta, top, bottom in events[left]:
            if delta > 0:
                active.append((top, bottom))
            else:
                active.remove((top, bottom))
        if right <= left or not active:
            continue

        intervals = sorted(active)
        covered_y = 0
        current_top, current_bottom = intervals[0]
        for top, bottom in intervals[1:]:
            if top <= current_bottom:
                current_bottom = max(current_bottom, bottom)
            else:
                covered_y += current_bottom - current_top
                current_top, current_bottom = top, bottom
        covered_y += current_bottom - current_top
        area += (right - left) * covered_y

    return area


class DirtyRegionTracker:
    """Collect damage rectangles, merge them, and hand them to the redrawer."""

    def __init__(self, viewport_w: int, viewport_h: int, *,
                 full_redraw_ratio: float = 0.6) -> None:
        if not (_is_int(viewport_w) and _is_int(viewport_h)
                and viewport_w > 0 and viewport_h > 0):
            raise DirtyRegionError(
                "DIRTY_INVALID_VIEWPORT",
                [viewport_w, viewport_h],
            )

        self.viewport_w = viewport_w
        self.viewport_h = viewport_h
        self.full_redraw_ratio = full_redraw_ratio
        self._lock = threading.RLock()
        self._pending: dict[str, Rect] = {}
        self._scroll_x = 0
        self._scroll_y = 0
        self._budget = 32
        self._stats = {name: 0 for name in _STAT_NAMES}

    def set_viewport(self, w: int, h: int) -> None:
        if not (_is_int(w) and _is_int(h) and w > 0 and h > 0):
            raise DirtyRegionError("DIRTY_INVALID_VIEWPORT", [w, h])

        with self._lock:
            self.viewport_w = w
            self.viewport_h = h
            self._pending.clear()
            self._scroll_x = 0
            self._scroll_y = 0

    def add_rect(self, key: str, rect: Rect) -> None:
        if not isinstance(key, str) or not key:
            raise DirtyRegionError("DIRTY_INVALID_KEY", key)
        if (not isinstance(rect, Rect)
                or not all(_is_int(value) for value in
                           (rect.x, rect.y, rect.w, rect.h))
                or rect.w <= 0 or rect.h <= 0):
            raise DirtyRegionError("DIRTY_INVALID_RECT", rect)

        with self._lock:
            self._pending[key] = rect
            self._stats["rects_added"] += 1

    def add_scroll(self, dx: int, dy: int) -> None:
        if not (_is_int(dx) and _is_int(dy)):
            raise DirtyRegionError("DIRTY_INVALID_SCROLL", [dx, dy])

        with self._lock:
            if self._pending:
                self._pending = {
                    key: Rect(rect.x + dx, rect.y + dy, rect.w, rect.h)
                    for key, rect in self._pending.items()
                }
            self._scroll_x += dx
            self._scroll_y += dy

    def flush(self) -> list[Rect]:
        with self._lock:
            self._stats["frames"] += 1
            pending = sorted(self._pending.values(), key=_rect_key)
            self._pending.clear()
            self._scroll_x = 0
            self._scroll_y = 0

            if not pending:
                return []

            merged, merge_count = _merge_regions(pending)
            self._stats["merges"] += merge_count
            fitted = merged

            viewport_area = self.viewport_w * self.viewport_h
            covered = min(1.0, _union_area(merged) / viewport_area)
            if covered < self.full_redraw_ratio:
                fitted, merge_count = _fit_budget(merged, self._budget)
                self._stats["merges"] += merge_count
                covered = min(1.0, _union_area(fitted) / viewport_area)

            if covered >= self.full_redraw_ratio:
                result = [Rect(0, 0, self.viewport_w, self.viewport_h)]
                self._stats["full_redraws"] += 1
            else:
                result = fitted

            self._stats["rects_returned"] += len(result)
            return result

    def coverage(self) -> float:
        with self._lock:
            if not self._pending:
                return 0.0
            viewport_area = self.viewport_w * self.viewport_h
            covered = _union_area(tuple(self._pending.values()))
            return min(1.0, covered / viewport_area)

    def set_budget(self, n: int) -> None:
        if not _is_int(n) or n < 1:
            raise DirtyRegionError("DIRTY_INVALID_BUDGET", n)
        with self._lock:
            self._budget = n

    def budget(self) -> int:
        with self._lock:
            return self._budget

    def pending_count(self) -> int:
        with self._lock:
            return len(self._pending)

    def snapshot(self) -> dict:
        with self._lock:
            pending = tuple(self._pending.items())
            pending = tuple(sorted(
                pending,
                key=lambda item: _rect_key(item[1]) + (item[0],),
            ))
            return {
                "version": 1,
                "viewport": [self.viewport_w, self.viewport_h],
                "scroll": [self._scroll_x, self._scroll_y],
                "pending": [
                    {
                        "key": key,
                        "rect": [rect.x, rect.y, rect.w, rect.h],
                    }
                    for key, rect in pending
                ],
                "budget": self._budget,
                "stats": dict(self._stats),
            }

    def restore(self, state: dict) -> None:
        with self._lock:
            try:
                parsed = self._parse_snapshot(state)
            except DirtyRegionError:
                raise
            except Exception as exc:
                raise DirtyRegionError(
                    "DIRTY_SNAPSHOT_INVALID",
                    str(exc),
                ) from exc

            viewport, scroll, pending, budget, stats = parsed
            self.viewport_w, self.viewport_h = viewport
            self._scroll_x, self._scroll_y = scroll
            self._pending = pending
            self._budget = budget
            self._stats = stats

    @staticmethod
    def _parse_snapshot(
        state: object,
    ) -> tuple[tuple[int, int], tuple[int, int], dict[str, Rect],
               int, dict[str, int]]:
        def invalid(detail: object = None) -> DirtyRegionError:
            return DirtyRegionError("DIRTY_SNAPSHOT_INVALID", detail)

        if not isinstance(state, dict):
            raise invalid(state)
        if not _is_int(state.get("version")) or state.get("version") != 1:
            raise invalid(state.get("version"))

        viewport = state.get("viewport")
        if (not isinstance(viewport, (list, tuple))
                or len(viewport) != 2
                or not all(_is_int(value) for value in viewport)
                or viewport[0] <= 0 or viewport[1] <= 0):
            raise invalid(viewport)

        scroll = state.get("scroll")
        if (not isinstance(scroll, (list, tuple))
                or len(scroll) != 2
                or not all(_is_int(value) for value in scroll)):
            raise invalid(scroll)

        budget = state.get("budget")
        if not _is_int(budget) or budget < 1:
            raise invalid(budget)

        raw_pending = state.get("pending")
        if not isinstance(raw_pending, list):
            raise invalid(raw_pending)

        pending: dict[str, Rect] = {}
        for item in raw_pending:
            if not isinstance(item, dict):
                raise invalid(item)
            key = item.get("key")
            values = item.get("rect")
            if not isinstance(key, str) or not key or key in pending:
                raise invalid(item)
            if (not isinstance(values, (list, tuple))
                    or len(values) != 4
                    or not all(_is_int(value) for value in values)
                    or values[2] <= 0 or values[3] <= 0):
                raise invalid(item)
            pending[key] = Rect(*values)

        raw_stats = state.get("stats")
        if not isinstance(raw_stats, dict):
            raise invalid(raw_stats)
        if set(raw_stats) != set(_STAT_NAMES):
            raise invalid(raw_stats)
        stats: dict[str, int] = {}
        for name in _STAT_NAMES:
            value = raw_stats[name]
            if not _is_int(value) or value < 0:
                raise invalid(raw_stats)
            stats[name] = value

        return ((viewport[0], viewport[1]), (scroll[0], scroll[1]),
                pending, budget, stats)

    def stats(self) -> dict:
        with self._lock:
            return dict(self._stats)

    def reset_stats(self) -> None:
        with self._lock:
            self._stats = {name: 0 for name in _STAT_NAMES}
