"""Deterministic lightmap chart packing with symmetric padding."""

from __future__ import annotations

import copy
import math
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from numbers import Real


_SNAPSHOT_VERSION = 1
_STATS_KEYS = ("charts_added", "packs", "failures", "removed")


class PackError(ValueError):
    """Raised when a chart table or packing request is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class ChartSpec:
    """A chart registered for atlas packing, in scaled pixels."""

    chart_id: str
    width: int
    height: int
    scale: float
    rotatable: bool


@dataclass(frozen=True)
class ChartPlacement:
    """Where a chart landed inside the atlas."""

    chart_id: str
    x: int
    y: int
    width: int
    height: int
    rotated: bool


@dataclass(frozen=True)
class _Rect:
    x: int
    y: int
    width: int
    height: int

    @property
    def right(self) -> int:
        return self.x + self.width

    @property
    def bottom(self) -> int:
        return self.y + self.height

    def contains(self, other: "_Rect") -> bool:
        return (
            self.x <= other.x
            and self.y <= other.y
            and self.right >= other.right
            and self.bottom >= other.bottom
        )

    def intersects(self, other: "_Rect") -> bool:
        return (
            self.x < other.right
            and self.right > other.x
            and self.y < other.bottom
            and self.bottom > other.y
        )


class LightmapChartPacker:
    """Pack lightmap charts into a fixed-size atlas."""

    def __init__(self, *, padding: int = 2, max_charts: int = 256) -> None:
        if not self._is_nonnegative_int(padding):
            raise PackError("CHART_INVALID", {"field": "padding"})
        if not self._is_nonnegative_int(max_charts):
            raise PackError("CHART_LIMIT", {"max_charts": max_charts})

        self.padding = padding
        self.max_charts = max_charts
        self._max_charts = max_charts
        self._lock = threading.RLock()
        self._charts: dict[str, ChartSpec] = {}
        self._assignments: dict[str, ChartPlacement] = {}
        self._atlas: tuple[int, int] | None = None
        self._stats: dict[str, int] = {key: 0 for key in _STATS_KEYS}

    def add_chart(
        self,
        chart_id: str,
        w: int,
        h: int,
        scale: float = 1.0,
        rotatable: bool = False,
    ) -> ChartSpec:
        with self._lock:
            if (
                isinstance(chart_id, str)
                and chart_id.strip()
                and chart_id in self._charts
            ):
                raise PackError(
                    "CHART_DUPLICATE", {"chart_id": chart_id}
                )
            spec = self._make_spec(chart_id, w, h, scale, rotatable)
            if spec.chart_id in self._charts:
                raise PackError("CHART_DUPLICATE", {"chart_id": spec.chart_id})
            if len(self._charts) >= self._max_charts:
                raise PackError(
                    "CHART_LIMIT",
                    {
                        "chart_id": spec.chart_id,
                        "max_charts": self._max_charts,
                    },
                )
            self._charts[spec.chart_id] = spec
            self._stats["charts_added"] += 1
            return spec

    def remove_chart(self, chart_id: str) -> bool:
        with self._lock:
            if not isinstance(chart_id, str) or chart_id not in self._charts:
                return False
            del self._charts[chart_id]
            self._assignments.pop(chart_id, None)
            self._stats["removed"] += 1
            return True

    def charts(self) -> list[ChartSpec]:
        with self._lock:
            return [self._charts[key] for key in sorted(self._charts)]

    def pack(self, max_size) -> dict[str, ChartPlacement]:
        return self._pack(max_size)

    def repack(self, max_size) -> dict[str, ChartPlacement]:
        return self._pack(max_size)

    def occupancy(self) -> float:
        with self._lock:
            if self._atlas is None or not self._assignments:
                return 0.0
            atlas_width, atlas_height = self._atlas
            used = sum(
                (placement.width + 2 * self.padding)
                * (placement.height + 2 * self.padding)
                for placement in self._assignments.values()
            )
            return used / (atlas_width * atlas_height)

    def assignments(self) -> dict[str, ChartPlacement]:
        with self._lock:
            return {
                key: self._assignments[key]
                for key in sorted(self._assignments)
            }

    def snapshot(self) -> dict:
        with self._lock:
            state = {
                "version": _SNAPSHOT_VERSION,
                "padding": self.padding,
                "max_charts": self._max_charts,
                "charts": self.charts(),
                "assignments": self.assignments(),
                "atlas": (
                    [self._atlas[0], self._atlas[1]]
                    if self._atlas is not None
                    else [0, 0]
                ),
                "stats": self.stats(),
            }
            return copy.deepcopy(state)

    def restore(self, state: dict) -> None:
        with self._lock:
            try:
                parsed = self._parse_snapshot(state)
            except PackError as exc:
                if exc.code == "PACK_SNAPSHOT_INVALID":
                    raise
                raise PackError(
                    "PACK_SNAPSHOT_INVALID", exc.detail
                ) from exc
            except Exception as exc:
                raise PackError("PACK_SNAPSHOT_INVALID", str(exc)) from exc

            padding, max_charts, charts, placements, atlas, stats = parsed
            self.padding = padding
            self.max_charts = max_charts
            self._max_charts = max_charts
            self._charts = charts
            self._assignments = placements
            self._atlas = atlas
            self._stats = stats

    def stats(self) -> dict:
        with self._lock:
            return dict(self._stats)

    def reset_stats(self) -> None:
        with self._lock:
            self._stats = {key: 0 for key in _STATS_KEYS}

    def _pack(self, max_size) -> dict[str, ChartPlacement]:
        with self._lock:
            try:
                atlas_width, atlas_height = self._normalize_atlas(max_size)
            except PackError:
                self._stats["failures"] += 1
                raise

            ordered_charts = sorted(
                self._charts.values(),
                key=lambda chart: (
                    -(chart.width * chart.height),
                    chart.chart_id,
                ),
            )
            try:
                placements = self._arrange_charts(
                    ordered_charts, atlas_width, atlas_height
                )
            except PackError:
                self._stats["failures"] += 1
                raise

            self._assignments = placements
            self._atlas = (atlas_width, atlas_height)
            self._stats["packs"] += 1
            return self.assignments()

    def _arrange_charts(
        self,
        charts: list[ChartSpec],
        atlas_width: int,
        atlas_height: int,
    ) -> dict[str, ChartPlacement]:
        free_rectangles = [_Rect(0, 0, atlas_width, atlas_height)]
        placements: dict[str, ChartPlacement] = {}

        for chart in charts:
            orientations = [(False, chart.width, chart.height)]
            if chart.rotatable and chart.width != chart.height:
                orientations.append((True, chart.height, chart.width))

            best: tuple[tuple[int, ...], ChartPlacement, _Rect] | None = None
            for free in sorted(
                free_rectangles,
                key=lambda rect: (rect.y, rect.x, rect.width, rect.height),
            ):
                for rotated, width, height in orientations:
                    footprint_width = width + 2 * self.padding
                    footprint_height = height + 2 * self.padding
                    if (
                        footprint_width > free.width
                        or footprint_height > free.height
                    ):
                        continue

                    remaining_width = free.width - footprint_width
                    remaining_height = free.height - footprint_height
                    score = (
                        min(remaining_width, remaining_height),
                        max(remaining_width, remaining_height),
                        free.y,
                        free.x,
                        int(rotated),
                    )
                    placement = ChartPlacement(
                        chart_id=chart.chart_id,
                        x=free.x + self.padding,
                        y=free.y + self.padding,
                        width=width,
                        height=height,
                        rotated=rotated,
                    )
                    occupied = _Rect(
                        free.x,
                        free.y,
                        footprint_width,
                        footprint_height,
                    )
                    if best is None or score < best[0]:
                        best = (score, placement, occupied)

            if best is None:
                raise PackError(
                    "PACK_FAILED", {"chart_id": chart.chart_id}
                )

            _, placement, occupied = best
            placements[chart.chart_id] = placement
            free_rectangles = self._split_free_rectangles(
                free_rectangles, occupied
            )

        return {
            key: placements[key]
            for key in sorted(placements)
        }

    @staticmethod
    def _split_free_rectangles(
        free_rectangles: list[_Rect],
        occupied: _Rect,
    ) -> list[_Rect]:
        fragments: list[_Rect] = []
        for free in free_rectangles:
            if not free.intersects(occupied):
                fragments.append(free)
                continue

            if occupied.x > free.x:
                fragments.append(
                    _Rect(
                        free.x,
                        free.y,
                        occupied.x - free.x,
                        free.height,
                    )
                )
            if occupied.right < free.right:
                fragments.append(
                    _Rect(
                        occupied.right,
                        free.y,
                        free.right - occupied.right,
                        free.height,
                    )
                )
            if occupied.y > free.y:
                fragments.append(
                    _Rect(
                        free.x,
                        free.y,
                        free.width,
                        occupied.y - free.y,
                    )
                )
            if occupied.bottom < free.bottom:
                fragments.append(
                    _Rect(
                        free.x,
                        occupied.bottom,
                        free.width,
                        free.bottom - occupied.bottom,
                    )
                )

        unique: dict[tuple[int, int, int, int], _Rect] = {}
        for rect in fragments:
            if rect.width > 0 and rect.height > 0:
                unique[(rect.x, rect.y, rect.width, rect.height)] = rect

        candidates = sorted(
            unique.values(),
            key=lambda rect: (rect.x, rect.y, rect.width, rect.height),
        )
        pruned = [
            rect
            for index, rect in enumerate(candidates)
            if not any(
                index != other_index and other.contains(rect)
                for other_index, other in enumerate(candidates)
            )
        ]
        return sorted(
            pruned,
            key=lambda rect: (rect.y, rect.x, rect.width, rect.height),
        )

    @classmethod
    def _make_spec(
        cls,
        chart_id: str,
        width,
        height,
        scale,
        rotatable,
    ) -> ChartSpec:
        if not isinstance(chart_id, str) or not chart_id.strip():
            raise PackError(
                "CHART_INVALID", {"field": "chart_id", "value": chart_id}
            )
        if not cls._is_positive_number(width):
            raise PackError(
                "CHART_INVALID",
                {"chart_id": chart_id, "field": "width", "value": width},
            )
        if not cls._is_positive_number(height):
            raise PackError(
                "CHART_INVALID",
                {"chart_id": chart_id, "field": "height", "value": height},
            )
        if not cls._is_positive_number(scale):
            raise PackError(
                "CHART_INVALID",
                {"chart_id": chart_id, "field": "scale", "value": scale},
            )
        if not isinstance(rotatable, bool):
            raise PackError(
                "CHART_INVALID",
                {
                    "chart_id": chart_id,
                    "field": "rotatable",
                    "value": rotatable,
                },
            )

        scale_value = float(scale)
        try:
            scaled_width = math.ceil(float(width) * scale_value)
            scaled_height = math.ceil(float(height) * scale_value)
        except (OverflowError, ValueError) as exc:
            raise PackError(
                "CHART_INVALID",
                {"chart_id": chart_id, "reason": str(exc)},
            ) from exc
        if scaled_width <= 0 or scaled_height <= 0:
            raise PackError(
                "CHART_INVALID",
                {"chart_id": chart_id, "field": "scaled_size"},
            )

        return ChartSpec(
            chart_id=chart_id,
            width=scaled_width,
            height=scaled_height,
            scale=scale_value,
            rotatable=rotatable,
        )

    @staticmethod
    def _normalize_atlas(max_size) -> tuple[int, int]:
        if isinstance(max_size, bool):
            raise PackError(
                "ATLAS_INVALID_SIZE", {"max_size": max_size}
            )
        if isinstance(max_size, int):
            atlas_width = atlas_height = max_size
        elif isinstance(max_size, tuple) and len(max_size) == 2:
            atlas_width, atlas_height = max_size
        else:
            raise PackError(
                "ATLAS_INVALID_SIZE", {"max_size": max_size}
            )

        if (
            not LightmapChartPacker._is_positive_int(atlas_width)
            or not LightmapChartPacker._is_positive_int(atlas_height)
        ):
            raise PackError(
                "ATLAS_INVALID_SIZE", {"max_size": max_size}
            )
        return atlas_width, atlas_height

    def _parse_snapshot(self, state):
        snapshot = copy.deepcopy(state)
        if not isinstance(snapshot, Mapping):
            raise PackError("PACK_SNAPSHOT_INVALID", "state must be a mapping")

        expected_keys = {
            "version",
            "padding",
            "max_charts",
            "charts",
            "assignments",
            "atlas",
            "stats",
        }
        if set(snapshot.keys()) != expected_keys:
            raise PackError(
                "PACK_SNAPSHOT_INVALID", "invalid snapshot keys"
            )
        if (
            not isinstance(snapshot["version"], int)
            or isinstance(snapshot["version"], bool)
            or snapshot["version"] != _SNAPSHOT_VERSION
        ):
            raise PackError(
                "PACK_SNAPSHOT_INVALID", "unsupported version"
            )

        padding = snapshot["padding"]
        max_charts = snapshot["max_charts"]
        if not self._is_nonnegative_int(padding):
            raise PackError(
                "PACK_SNAPSHOT_INVALID", "invalid padding"
            )
        if not self._is_nonnegative_int(max_charts):
            raise PackError(
                "PACK_SNAPSHOT_INVALID", "invalid max_charts"
            )

        raw_charts = snapshot["charts"]
        if not isinstance(raw_charts, (list, tuple)):
            raise PackError(
                "PACK_SNAPSHOT_INVALID", "charts must be a sequence"
            )
        charts: dict[str, ChartSpec] = {}
        for raw_chart in raw_charts:
            chart = self._parse_spec(raw_chart)
            if chart.chart_id in charts:
                raise PackError(
                    "PACK_SNAPSHOT_INVALID", "duplicate chart_id"
                )
            charts[chart.chart_id] = chart
        if len(charts) > max_charts:
            raise PackError(
                "PACK_SNAPSHOT_INVALID", "chart limit exceeded"
            )

        atlas = self._parse_atlas(snapshot["atlas"])
        raw_assignments = snapshot["assignments"]
        if not isinstance(raw_assignments, Mapping):
            raise PackError(
                "PACK_SNAPSHOT_INVALID", "assignments must be a mapping"
            )
        placements: dict[str, ChartPlacement] = {}
        occupied_footprints: list[_Rect] = []
        for key, raw_placement in sorted(
            raw_assignments.items(), key=lambda item: str(item[0])
        ):
            if not isinstance(key, str):
                raise PackError(
                    "PACK_SNAPSHOT_INVALID", "invalid assignment key"
                )
            placement = self._parse_placement(raw_placement)
            if placement.chart_id != key:
                raise PackError(
                    "PACK_SNAPSHOT_INVALID", "assignment key mismatch"
                )
            chart = charts.get(placement.chart_id)
            if chart is None:
                raise PackError(
                    "PACK_SNAPSHOT_INVALID", "assignment for unknown chart"
                )
            if placement.rotated and not chart.rotatable:
                raise PackError(
                    "PACK_SNAPSHOT_INVALID",
                    "rotated placement for fixed chart",
                )
            expected_size = (
                (chart.height, chart.width)
                if placement.rotated
                else (chart.width, chart.height)
            )
            if (placement.width, placement.height) != expected_size:
                raise PackError(
                    "PACK_SNAPSHOT_INVALID", "placement size mismatch"
                )
            if (
                placement.x < padding
                or placement.y < padding
                or placement.x + placement.width + padding > atlas[0]
                or placement.y + placement.height + padding > atlas[1]
            ):
                raise PackError(
                    "PACK_SNAPSHOT_INVALID", "placement outside atlas"
                )

            footprint = _Rect(
                placement.x - padding,
                placement.y - padding,
                placement.width + 2 * padding,
                placement.height + 2 * padding,
            )
            if any(
                footprint.intersects(existing)
                for existing in occupied_footprints
            ):
                raise PackError(
                    "PACK_SNAPSHOT_INVALID", "placements overlap"
                )
            occupied_footprints.append(footprint)
            placements[key] = placement

        if placements and (atlas[0] <= 0 or atlas[1] <= 0):
            raise PackError(
                "PACK_SNAPSHOT_INVALID", "assignments without atlas"
            )

        raw_stats = snapshot["stats"]
        if not isinstance(raw_stats, Mapping):
            raise PackError(
                "PACK_SNAPSHOT_INVALID", "stats must be a mapping"
            )
        if set(raw_stats.keys()) != set(_STATS_KEYS):
            raise PackError(
                "PACK_SNAPSHOT_INVALID", "invalid stats keys"
            )
        stats: dict[str, int] = {}
        for key in _STATS_KEYS:
            value = raw_stats[key]
            if not self._is_nonnegative_int(value):
                raise PackError(
                    "PACK_SNAPSHOT_INVALID", "invalid stat value"
                )
            stats[key] = value

        return (
            padding,
            max_charts,
            {
                key: charts[key]
                for key in sorted(charts)
            },
            {
                key: placements[key]
                for key in sorted(placements)
            },
            atlas if atlas != (0, 0) else None,
            stats,
        )

    @classmethod
    def _parse_spec(cls, raw) -> ChartSpec:
        if isinstance(raw, ChartSpec):
            values = {
                "chart_id": raw.chart_id,
                "width": raw.width,
                "height": raw.height,
                "scale": raw.scale,
                "rotatable": raw.rotatable,
            }
        elif isinstance(raw, Mapping):
            expected = {
                "chart_id", "width", "height", "scale", "rotatable"
            }
            if set(raw.keys()) != expected:
                raise PackError(
                    "PACK_SNAPSHOT_INVALID", "invalid chart fields"
                )
            values = dict(raw)
        else:
            raise PackError(
                "PACK_SNAPSHOT_INVALID", "invalid chart entry"
            )

        chart_id = values["chart_id"]
        width = values["width"]
        height = values["height"]
        scale = values["scale"]
        rotatable = values["rotatable"]
        if not isinstance(chart_id, str) or not chart_id.strip():
            raise PackError(
                "PACK_SNAPSHOT_INVALID", "invalid chart_id"
            )
        if not cls._is_positive_int(width):
            raise PackError(
                "PACK_SNAPSHOT_INVALID", "invalid chart width"
            )
        if not cls._is_positive_int(height):
            raise PackError(
                "PACK_SNAPSHOT_INVALID", "invalid chart height"
            )
        if not cls._is_positive_number(scale):
            raise PackError(
                "PACK_SNAPSHOT_INVALID", "invalid chart scale"
            )
        if not isinstance(rotatable, bool):
            raise PackError(
                "PACK_SNAPSHOT_INVALID", "invalid chart rotatable"
            )
        return ChartSpec(
            chart_id=chart_id,
            width=width,
            height=height,
            scale=float(scale),
            rotatable=rotatable,
        )

    @classmethod
    def _parse_placement(cls, raw) -> ChartPlacement:
        if isinstance(raw, ChartPlacement):
            values = {
                "chart_id": raw.chart_id,
                "x": raw.x,
                "y": raw.y,
                "width": raw.width,
                "height": raw.height,
                "rotated": raw.rotated,
            }
        elif isinstance(raw, Mapping):
            expected = {
                "chart_id", "x", "y", "width", "height", "rotated"
            }
            if set(raw.keys()) != expected:
                raise PackError(
                    "PACK_SNAPSHOT_INVALID", "invalid placement fields"
                )
            values = dict(raw)
        else:
            raise PackError(
                "PACK_SNAPSHOT_INVALID", "invalid placement entry"
            )

        chart_id = values["chart_id"]
        x = values["x"]
        y = values["y"]
        width = values["width"]
        height = values["height"]
        rotated = values["rotated"]
        if not isinstance(chart_id, str) or not chart_id.strip():
            raise PackError(
                "PACK_SNAPSHOT_INVALID", "invalid placement chart_id"
            )
        if not cls._is_nonnegative_int(x):
            raise PackError(
                "PACK_SNAPSHOT_INVALID", "invalid placement x"
            )
        if not cls._is_nonnegative_int(y):
            raise PackError(
                "PACK_SNAPSHOT_INVALID", "invalid placement y"
            )
        if not cls._is_positive_int(width):
            raise PackError(
                "PACK_SNAPSHOT_INVALID", "invalid placement width"
            )
        if not cls._is_positive_int(height):
            raise PackError(
                "PACK_SNAPSHOT_INVALID", "invalid placement height"
            )
        if not isinstance(rotated, bool):
            raise PackError(
                "PACK_SNAPSHOT_INVALID", "invalid placement rotated"
            )
        return ChartPlacement(
            chart_id=chart_id,
            x=x,
            y=y,
            width=width,
            height=height,
            rotated=rotated,
        )

    @staticmethod
    def _parse_atlas(raw) -> tuple[int, int]:
        if not isinstance(raw, (list, tuple)) or len(raw) != 2:
            raise PackError(
                "PACK_SNAPSHOT_INVALID", "invalid atlas"
            )
        width, height = raw
        if not LightmapChartPacker._is_nonnegative_int(
            width
        ) or not LightmapChartPacker._is_nonnegative_int(height):
            raise PackError(
                "PACK_SNAPSHOT_INVALID", "invalid atlas"
            )
        if (width == 0) != (height == 0):
            raise PackError(
                "PACK_SNAPSHOT_INVALID", "invalid atlas"
            )
        return width, height

    @staticmethod
    def _is_positive_number(value) -> bool:
        if isinstance(value, bool) or not isinstance(value, Real):
            return False
        try:
            return math.isfinite(float(value)) and float(value) > 0
        except (OverflowError, ValueError):
            return False

    @staticmethod
    def _is_nonnegative_int(value) -> bool:
        return (
            isinstance(value, int)
            and not isinstance(value, bool)
            and value >= 0
        )

    @staticmethod
    def _is_positive_int(value) -> bool:
        return (
            isinstance(value, int)
            and not isinstance(value, bool)
            and value > 0
        )
