"""Minimap projection and marker rendering.

Turns world coordinates into minimap coordinates for a round or square panel,
applies the camera heading, clusters markers at low zoom and keeps marker
updates behind a refresh rate limit.
"""

from __future__ import annotations

import math
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from numbers import Real

SNAPSHOT_VERSION = 1

SHAPES = ("circle", "square")
ROTATION_MODES = ("north", "camera")

COUNTER_KEYS = ("added", "removed", "moved", "refreshes", "rejected")


class MinimapError(ValueError):
    """Refused minimap operation."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class MapPoint:
    x: float
    y: float
    angle_deg: float
    clamped: bool


@dataclass(frozen=True)
class MarkerRecord:
    marker_id: str
    pos: tuple
    kind: str
    layer: int


@dataclass(frozen=True)
class MarkerView:
    marker_id: str
    x: float
    y: float
    kind: str
    count: int


class MinimapRenderer:
    """Project world markers onto the minimap panel."""

    def __init__(self, *, radius: float = 100.0, shape: str = "circle",
                 cluster_px: float = 6.0, cluster_zoom: float = 0.5,
                 max_markers: int = 512, refresh_hz: float = 10.0) -> None:
        radius = _finite_number(radius)
        cluster_px = _finite_number(cluster_px)
        cluster_zoom = _finite_number(cluster_zoom)
        refresh_hz = _finite_number(refresh_hz)
        if radius is None or radius <= 0.0:
            raise MinimapError("MINIMAP_INVALID_REQUEST",
                               "radius must be a positive finite number")
        if shape not in SHAPES:
            raise MinimapError("MINIMAP_INVALID_REQUEST", "invalid shape")
        if cluster_px is None or cluster_px < 0.0:
            raise MinimapError("MINIMAP_INVALID_REQUEST",
                               "cluster_px must be non-negative")
        if cluster_zoom is None or cluster_zoom < 0.0:
            raise MinimapError("MINIMAP_INVALID_REQUEST",
                               "cluster_zoom must be non-negative")
        if (isinstance(max_markers, bool)
                or not isinstance(max_markers, int) or max_markers < 0):
            raise MinimapError("MINIMAP_INVALID_REQUEST",
                               "max_markers must be a non-negative integer")
        if refresh_hz is None or refresh_hz <= 0.0:
            raise MinimapError("MINIMAP_INVALID_REQUEST",
                               "refresh_hz must be positive")

        self.radius = radius
        self.shape = shape
        self.cluster_px = cluster_px
        self.cluster_zoom = cluster_zoom
        self.max_markers = max_markers
        self.refresh_hz = refresh_hz
        self._lock = threading.RLock()
        self._center = (0.0, 0.0)
        self._zoom = 1.0
        self._rotation_mode = "north"
        self._rotation_deg = 0.0
        self._markers = {}
        self._layers = {0}
        self._last_refresh = None
        self._pending = {}
        self._counters = {key: 0 for key in COUNTER_KEYS}

    def set_view(self, center, zoom: float, *, rotation_mode: str = "north",
                 rotation_deg: float = 0.0) -> dict:
        with self._lock:
            center = _coerce_position(center)
            zoom = _finite_number(zoom)
            rotation_deg = _finite_number(rotation_deg)
            if center is None:
                self._reject("MINIMAP_INVALID_REQUEST",
                             "center must have two finite coordinates")
            if zoom is None or zoom <= 0.0:
                self._reject("MINIMAP_INVALID_REQUEST",
                             "zoom must be positive")
            if rotation_mode not in ROTATION_MODES:
                self._reject("MINIMAP_INVALID_REQUEST",
                             "invalid rotation_mode")
            if rotation_deg is None:
                self._reject("MINIMAP_INVALID_REQUEST",
                             "rotation_deg must be finite")

            self._center = center
            self._zoom = zoom
            self._rotation_mode = rotation_mode
            self._rotation_deg = rotation_deg
            return self._view_locked()

    def view(self) -> dict:
        with self._lock:
            return self._view_locked()

    def project(self, world_pos) -> MapPoint:
        with self._lock:
            world_pos = _coerce_position(world_pos)
            if world_pos is None:
                self._reject("MINIMAP_INVALID_REQUEST",
                             "world_pos must have two finite coordinates")
            return self._project_locked(world_pos)

    def add_marker(self, marker_id: str, pos, kind: str = "unit",
                   layer: int = 0) -> MarkerRecord:
        with self._lock:
            marker_id = _valid_text(marker_id)
            pos = _coerce_position(pos)
            kind = _valid_text(kind)
            layer = _valid_layer(layer)
            if marker_id is None:
                self._reject("MINIMAP_INVALID_REQUEST",
                             "marker_id must not be empty")
            if pos is None:
                self._reject("MINIMAP_INVALID_REQUEST",
                             "pos must have two finite coordinates")
            if kind is None:
                self._reject("MINIMAP_INVALID_REQUEST",
                             "kind must not be empty")
            if layer is None:
                self._reject("MINIMAP_INVALID_REQUEST",
                             "layer must be a non-negative integer")
            if marker_id in self._markers:
                self._reject("MINIMAP_DUPLICATE_MARKER", marker_id)
            if len(self._markers) >= self.max_markers:
                self._reject("MINIMAP_CAPACITY_EXCEEDED", marker_id)

            record = MarkerRecord(marker_id, pos, kind, layer)
            self._markers[marker_id] = record
            self._pending.pop(marker_id, None)
            self._counters["added"] += 1
            return record

    def remove_marker(self, marker_id: str) -> int:
        with self._lock:
            marker_id = _valid_text(marker_id)
            if marker_id is None:
                self._reject("MINIMAP_INVALID_REQUEST",
                             "marker_id must not be empty")
            if marker_id not in self._markers:
                self._reject("MINIMAP_UNKNOWN_MARKER", marker_id)

            del self._markers[marker_id]
            self._pending.pop(marker_id, None)
            self._counters["removed"] += 1
            return 1

    def move_marker(self, marker_id: str, pos) -> MarkerRecord:
        with self._lock:
            marker_id = _valid_text(marker_id)
            pos = _coerce_position(pos)
            if marker_id is None:
                self._reject("MINIMAP_INVALID_REQUEST",
                             "marker_id must not be empty")
            if pos is None:
                self._reject("MINIMAP_INVALID_REQUEST",
                             "pos must have two finite coordinates")
            if marker_id not in self._markers:
                self._reject("MINIMAP_UNKNOWN_MARKER", marker_id)

            current = self._markers[marker_id]
            record = MarkerRecord(marker_id, pos, current.kind, current.layer)
            self._markers[marker_id] = record
            self._pending.pop(marker_id, None)
            if pos != current.pos:
                self._counters["moved"] += 1
            return record

    def markers(self) -> tuple:
        with self._lock:
            projected = []
            for marker_id in sorted(self._markers):
                record = self._markers[marker_id]
                if record.layer not in self._layers:
                    continue
                projected.append((record, self._project_locked(record.pos)))

            if not projected:
                return ()
            if self._zoom <= self.cluster_zoom and self.cluster_px > 0.0:
                return self._cluster_locked(projected)
            return tuple(
                MarkerView(record.marker_id, point.x, point.y,
                           record.kind, 1)
                for record, point in projected
            )

    def set_layer_visible(self, layer: int, visible: bool) -> None:
        with self._lock:
            layer = _valid_layer(layer)
            if layer is None or not isinstance(visible, bool):
                self._reject("MINIMAP_INVALID_REQUEST",
                             "invalid layer visibility")
            if visible:
                self._layers.add(layer)
            else:
                self._layers.discard(layer)

    def visible_layers(self) -> tuple:
        with self._lock:
            return tuple(sorted(self._layers))

    def refresh(self, batch, now: float) -> int:
        with self._lock:
            now = _finite_number(now)
            if now is None:
                self._reject("MINIMAP_INVALID_REQUEST",
                             "now must be finite")
            try:
                updates = _parse_batch(batch)
            except (TypeError, ValueError, IndexError) as exc:
                self._reject("MINIMAP_INVALID_REQUEST", str(exc))

            interval = 1.0 / self.refresh_hz
            due = (self._last_refresh is None
                   or now >= self._last_refresh + interval)
            if not due:
                for marker_id, pos in updates:
                    if marker_id in self._markers:
                        self._pending[marker_id] = pos
                return 0

            for marker_id, pos in updates:
                if marker_id in self._markers:
                    self._pending[marker_id] = pos

            applied = 0
            for marker_id in sorted(self._pending):
                current = self._markers.get(marker_id)
                if current is None:
                    continue
                pos = self._pending[marker_id]
                applied += 1
                if pos != current.pos:
                    self._markers[marker_id] = MarkerRecord(
                        marker_id, pos, current.kind, current.layer)
                    self._counters["moved"] += 1

            self._pending.clear()
            self._last_refresh = now
            self._counters["refreshes"] += 1
            return applied

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "version": SNAPSHOT_VERSION,
                "view": {
                    "center": [self._center[0], self._center[1]],
                    "zoom": self._zoom,
                    "rotation_mode": self._rotation_mode,
                    "rotation_deg": self._rotation_deg,
                    "radius": self.radius,
                    "shape": self.shape,
                },
                "markers": [
                    {
                        "marker_id": record.marker_id,
                        "pos": [record.pos[0], record.pos[1]],
                        "kind": record.kind,
                        "layer": record.layer,
                    }
                    for record in (
                        self._markers[marker_id]
                        for marker_id in sorted(self._markers)
                    )
                ],
                "layers": sorted(self._layers),
                "counters": dict(self._counters),
            }

    def restore(self, state: dict) -> None:
        with self._lock:
            view, markers, layers, counters = self._validate_snapshot(state)

            self._center = view["center"]
            self._zoom = view["zoom"]
            self._rotation_mode = view["rotation_mode"]
            self._rotation_deg = view["rotation_deg"]
            self.radius = view["radius"]
            self.shape = view["shape"]
            self._markers = markers
            self._layers = layers
            self._last_refresh = None
            self._pending = {}
            self._counters = counters

    def stats(self) -> dict:
        with self._lock:
            result = {"markers": len(self._markers)}
            result.update(self._counters)
            return result

    def _reject(self, code: str, detail: object = None):
        self._counters["rejected"] += 1
        raise MinimapError(code, detail)

    def _view_locked(self) -> dict:
        return {
            "center": self._center,
            "zoom": self._zoom,
            "rotation_mode": self._rotation_mode,
            "rotation_deg": self._rotation_deg,
            "radius": self.radius,
            "shape": self.shape,
        }

    def _project_locked(self, world_pos) -> MapPoint:
        dx = (world_pos[0] - self._center[0]) * self._zoom
        dy = (world_pos[1] - self._center[1]) * self._zoom

        if self._rotation_mode == "camera":
            radians = math.radians(self._rotation_deg % 360.0)
            cosine = math.cos(radians)
            sine = math.sin(radians)
            x = dx * cosine + dy * sine
            y = -dx * sine + dy * cosine
        else:
            x = dx
            y = dy

        clamped = False
        if self.shape == "circle":
            distance = math.hypot(x, y)
            if distance > self.radius:
                scale = self.radius / distance
                x *= scale
                y *= scale
                clamped = True
        else:
            extent = max(abs(x), abs(y))
            if extent > self.radius:
                scale = self.radius / extent
                x *= scale
                y *= scale
                clamped = True

        angle = math.degrees(math.atan2(y, x)) % 360.0
        return MapPoint(x, y, angle, clamped)

    def _cluster_locked(self, projected) -> tuple:
        clusters = []
        cells = {}
        threshold = self.cluster_px

        for record, point in projected:
            cell = (math.floor(point.x / threshold),
                    math.floor(point.y / threshold))
            nearest = None
            for cell_x in range(cell[0] - 1, cell[0] + 2):
                for cell_y in range(cell[1] - 1, cell[1] + 2):
                    for cluster_index in cells.get((cell_x, cell_y), ()):
                        representative = clusters[cluster_index][1]
                        if math.hypot(point.x - representative.x,
                                      point.y - representative.y) < threshold:
                            if nearest is None or cluster_index < nearest:
                                nearest = cluster_index

            if nearest is not None:
                clusters[nearest][2] += 1
                continue

            cluster_index = len(clusters)
            clusters.append([record, point, 1])
            cells.setdefault(cell, []).append(cluster_index)

        return tuple(
            MarkerView(record.marker_id, point.x, point.y, record.kind, count)
            for record, point, count in clusters
        )

    def _validate_snapshot(self, state):
        def invalid(detail):
            raise MinimapError("MINIMAP_SNAPSHOT_INVALID", detail)

        expected_keys = {"version", "view", "markers", "layers", "counters"}
        if not isinstance(state, dict) or set(state) != expected_keys:
            invalid("snapshot must contain exactly the required fields")
        if type(state["version"]) is not int or state["version"] != SNAPSHOT_VERSION:
            invalid("unsupported snapshot version")

        source_view = state["view"]
        view_keys = {"center", "zoom", "rotation_mode", "rotation_deg",
                     "radius", "shape"}
        if not isinstance(source_view, dict) or set(source_view) != view_keys:
            invalid("invalid view")

        center = _coerce_position(source_view.get("center"))
        zoom = _finite_number(source_view.get("zoom"))
        rotation_mode = source_view.get("rotation_mode")
        rotation_deg = _finite_number(source_view.get("rotation_deg"))
        radius = _finite_number(source_view.get("radius"))
        shape = source_view.get("shape")
        if center is None:
            invalid("invalid view center")
        if zoom is None or zoom <= 0.0:
            invalid("invalid view zoom")
        if rotation_mode not in ROTATION_MODES:
            invalid("invalid rotation mode")
        if rotation_deg is None:
            invalid("invalid rotation angle")
        if radius is None or radius <= 0.0:
            invalid("invalid view radius")
        if shape not in SHAPES:
            invalid("invalid view shape")

        source_markers = state["markers"]
        if not isinstance(source_markers, list):
            invalid("markers must be a list")
        marker_keys = {"marker_id", "pos", "kind", "layer"}
        markers = {}
        for item in source_markers:
            if not isinstance(item, dict) or set(item) != marker_keys:
                invalid("invalid marker record")
            marker_id = _valid_text(item["marker_id"])
            pos = _coerce_position(item["pos"])
            kind = _valid_text(item["kind"])
            layer = _valid_layer(item["layer"])
            if marker_id is None or pos is None or kind is None or layer is None:
                invalid("invalid marker fields")
            if marker_id in markers:
                invalid("duplicate marker in snapshot")
            markers[marker_id] = MarkerRecord(marker_id, pos, kind, layer)
        if len(markers) > self.max_markers:
            invalid("snapshot exceeds marker capacity")

        source_layers = state["layers"]
        if not isinstance(source_layers, list):
            invalid("layers must be a list")
        layers = set()
        for layer in source_layers:
            layer = _valid_layer(layer)
            if layer is None or layer in layers:
                invalid("invalid layer entry")
            layers.add(layer)

        source_counters = state["counters"]
        if not isinstance(source_counters, dict):
            invalid("counters must be a dictionary")
        if set(source_counters) != set(COUNTER_KEYS):
            invalid("invalid counter fields")
        counters = {}
        for key in COUNTER_KEYS:
            value = source_counters[key]
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                invalid("invalid counter value")
            counters[key] = value

        view = {
            "center": center,
            "zoom": zoom,
            "rotation_mode": rotation_mode,
            "rotation_deg": rotation_deg,
            "radius": radius,
            "shape": shape,
        }
        return view, markers, layers, counters


def _finite_number(value):
    if isinstance(value, bool) or not isinstance(value, Real):
        return None
    try:
        value = float(value)
    except (OverflowError, TypeError, ValueError):
        return None
    if not math.isfinite(value):
        return None
    return value


def _coerce_position(value):
    if (not isinstance(value, Sequence)
            or isinstance(value, (str, bytes))
            or len(value) != 2):
        return None
    x = _finite_number(value[0])
    y = _finite_number(value[1])
    if x is None or y is None:
        return None
    return (x, y)


def _valid_text(value):
    if not isinstance(value, str) or not value.strip():
        return None
    return value


def _valid_layer(value):
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _parse_batch(batch):
    if isinstance(batch, Mapping):
        source = batch.items()
    else:
        if isinstance(batch, (str, bytes)):
            raise TypeError("batch must be an iterable of pairs or a mapping")
        try:
            source = iter(batch)
        except TypeError as exc:
            raise TypeError(
                "batch must be an iterable of pairs or a mapping") from exc

    updates = []
    for item in source:
        if (not isinstance(item, Sequence)
                or isinstance(item, (str, bytes))
                or len(item) != 2):
            raise ValueError("batch entries must be id/position pairs")
        marker_id = _valid_text(item[0])
        pos = _coerce_position(item[1])
        if marker_id is None:
            raise ValueError("marker_id must not be empty")
        if pos is None:
            raise ValueError("pos must have two finite coordinates")
        updates.append((marker_id, pos))
    return updates
