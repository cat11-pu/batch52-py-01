"""2D sprite lighting compositor: shadow polygons, occluder seams, light group masks."""

from __future__ import annotations

import copy
import math
import threading


class LightError(ValueError):
    """Raised when a lighting request is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


_EPS = 1e-9


def _is_number(value) -> bool:
    return (isinstance(value, (int, float))
            and not isinstance(value, bool) and math.isfinite(value))


def _as_point(value):
    if (isinstance(value, (list, tuple)) and len(value) == 2
            and _is_number(value[0]) and _is_number(value[1])):
        return (float(value[0]), float(value[1]))
    return None


def _parse_segment(segment):
    if not isinstance(segment, (list, tuple)) or len(segment) != 2:
        raise LightError("SL_INVALID_SEGMENT", segment)
    start = _as_point(segment[0])
    end = _as_point(segment[1])
    if start is None or end is None:
        raise LightError("SL_INVALID_SEGMENT", segment)
    if math.hypot(end[0] - start[0], end[1] - start[1]) <= 1e-12:
        raise LightError("SL_INVALID_SEGMENT", segment)
    return (start, end)


def _points_close(p, q) -> bool:
    scale = max(1.0, abs(p[0]), abs(p[1]), abs(q[0]), abs(q[1]))
    return math.hypot(p[0] - q[0], p[1] - q[1]) <= _EPS * scale


def _try_merge(seg1, seg2):
    """Merge two collinear segments that share an endpoint, else ``None``."""
    (ax, ay), (bx, by) = seg1
    (cx, cy), (dx, dy) = seg2
    dirx, diry = bx - ax, by - ay
    scale = max(1.0, math.hypot(dirx, diry), math.hypot(dx - cx, dy - cy))
    if abs(dirx * (cy - ay) - diry * (cx - ax)) > _EPS * scale:
        return None
    if abs(dirx * (dy - ay) - diry * (dx - ax)) > _EPS * scale:
        return None
    endpoints = [(ax, ay), (bx, by), (cx, cy), (dx, dy)]
    if not any(_points_close(p, q)
               for p in endpoints[:2] for q in endpoints[2:]):
        return None
    best = None
    best_dist = -1.0
    for p in endpoints:
        for q in endpoints:
            dist = math.hypot(p[0] - q[0], p[1] - q[1])
            if dist > best_dist:
                best_dist = dist
                best = (p, q)
    return best


def _merge_collinear(segments) -> list:
    """Join collinear tiles that share an endpoint so seams leave no gap."""
    merged = list(segments)
    again = True
    while again:
        again = False
        for i in range(len(merged)):
            for j in range(i + 1, len(merged)):
                combined = _try_merge(merged[i], merged[j])
                if combined is not None:
                    merged[i] = combined
                    del merged[j]
                    again = True
                    break
            if again:
                break
    return merged


def _point_segment_distance(px, py, ax, ay, bx, by) -> float:
    dx, dy = bx - ax, by - ay
    length_sq = dx * dx + dy * dy
    if length_sq == 0.0:
        return math.hypot(px - ax, py - ay)
    t = ((px - ax) * dx + (py - ay) * dy) / length_sq
    t = max(0.0, min(1.0, t))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def _extend(lx, ly, x, y, far):
    dx, dy = x - lx, y - ly
    dist = math.hypot(dx, dy)
    if dist == 0.0:
        return None
    scale = far / dist
    return (lx + dx * scale, ly + dy * scale)


def _group_set(value) -> set:
    if isinstance(value, (set, frozenset, list, tuple)):
        return set(value)
    return {value}


def _groups_match(light_group, sprite_group) -> bool:
    return bool(_group_set(light_group) & _group_set(sprite_group))


class SpriteLightCompositor:
    """Collects 2D lights, builds occluder shadows and shades sprites."""

    SNAPSHOT_VERSION = 1
    MAX_LIGHTS = 256

    def __init__(self, *, max_lights_per_sprite: int = 4,
                 shadow_far: float = 1000.0) -> None:
        self.max_lights_per_sprite = max_lights_per_sprite
        self.shadow_far = shadow_far
        self._lock = threading.RLock()
        self._lights: dict[str, dict] = {}
        self._segments: list[tuple] = []
        self._segment_version = 0
        self._shadow_cache: dict[str, tuple] = {}
        self._polygon_builds = 0
        self._composites = 0

    # -- lights ---------------------------------------------------------

    def add_light(self, light_id, pos, radius, group, intensity) -> None:
        point = _as_point(pos)
        if (not isinstance(light_id, str) or not light_id
                or point is None or group is None
                or not _is_number(radius) or radius <= 0
                or not _is_number(intensity) or intensity <= 0):
            raise LightError("SL_INVALID_LIGHT",
                             {"light_id": light_id, "pos": pos,
                              "radius": radius, "intensity": intensity})
        with self._lock:
            if light_id in self._lights:
                raise LightError("SL_DUPLICATE_LIGHT", light_id)
            if len(self._lights) >= self.MAX_LIGHTS:
                raise LightError("SL_TOO_MANY_LIGHTS", light_id)
            self._lights[light_id] = {
                "pos": point,
                "radius": float(radius),
                "group": group,
                "intensity": float(intensity),
            }

    def remove_light(self, light_id) -> bool:
        with self._lock:
            if light_id not in self._lights:
                return False
            del self._lights[light_id]
            self._shadow_cache.pop(light_id, None)
            return True

    def light_of(self, light_id) -> dict:
        with self._lock:
            light = self._lights.get(light_id)
            if light is None:
                raise LightError("SL_UNKNOWN_LIGHT", light_id)
            return copy.deepcopy(light)

    def light_count(self) -> int:
        with self._lock:
            return len(self._lights)

    # -- occluders ------------------------------------------------------

    def set_occluders(self, segments) -> int:
        """Replace the wall segments and invalidate cached shadows."""
        if segments is None:
            raise LightError("SL_INVALID_SEGMENT", segments)
        parsed = [_parse_segment(segment) for segment in segments]
        merged = _merge_collinear(parsed)
        with self._lock:
            self._segments = merged
            self._segment_version += 1
        return len(merged)

    def segment_count(self) -> int:
        with self._lock:
            return len(self._segments)

    def shadow_polygon(self, light_id) -> list:
        """Return one shadow quad per blocking wall segment."""
        with self._lock:
            light = self._lights.get(light_id)
            if light is None:
                raise LightError("SL_UNKNOWN_LIGHT", light_id)
            cached = self._shadow_cache.get(light_id)
            if cached is not None and cached[0] == self._segment_version:
                return copy.deepcopy(cached[1])
            quads = self._build_shadow(light)
            self._shadow_cache[light_id] = (self._segment_version, quads)
            self._polygon_builds += 1
            return copy.deepcopy(quads)

    def _build_shadow(self, light) -> list:
        lx, ly = light["pos"]
        radius = light["radius"]
        quads = []
        for (ax, ay), (bx, by) in self._segments:
            if _point_segment_distance(lx, ly, ax, ay, bx, by) > radius:
                continue
            a_far = _extend(lx, ly, ax, ay, self.shadow_far)
            b_far = _extend(lx, ly, bx, by, self.shadow_far)
            if a_far is None or b_far is None:
                continue
            quads.append(((ax, ay), (bx, by), b_far, a_far))
        return quads

    # -- shading --------------------------------------------------------

    def contribution(self, light_id, point) -> float:
        """Linear falloff from the light centre, zero outside the radius."""
        target = _as_point(point)
        if target is None:
            raise LightError("SL_INVALID_POINT", point)
        with self._lock:
            light = self._lights.get(light_id)
            if light is None:
                raise LightError("SL_UNKNOWN_LIGHT", light_id)
            return self._contribution(light, target)

    @staticmethod
    def _contribution(light, point) -> float:
        lx, ly = light["pos"]
        distance = math.hypot(point[0] - lx, point[1] - ly)
        if distance >= light["radius"]:
            return 0.0
        return light["intensity"] * (1.0 - distance / light["radius"])

    def cull_lights(self, bounds) -> list:
        """Light ids whose circle intersects ``(minx, miny, maxx, maxy)``."""
        if (not isinstance(bounds, (list, tuple)) or len(bounds) != 4
                or not all(_is_number(value) for value in bounds)):
            raise LightError("SL_INVALID_BOUNDS", bounds)
        minx, miny, maxx, maxy = (float(value) for value in bounds)
        if minx > maxx or miny > maxy:
            raise LightError("SL_INVALID_BOUNDS", bounds)
        with self._lock:
            hits = []
            for light_id, light in self._lights.items():
                lx, ly = light["pos"]
                near_x = min(max(lx, minx), maxx)
                near_y = min(max(ly, miny), maxy)
                if math.hypot(lx - near_x, ly - near_y) <= light["radius"]:
                    hits.append(light_id)
            return sorted(hits)

    def composite(self, sprite) -> list:
        """Top contributing lights for one sprite."""
        if not isinstance(sprite, dict):
            raise LightError("SL_INVALID_SPRITE", sprite)
        pos = _as_point(sprite.get("pos"))
        group = sprite.get("group")
        if pos is None or group is None:
            raise LightError("SL_INVALID_SPRITE", sprite)
        with self._lock:
            rows = []
            for light_id in sorted(self._lights):
                light = self._lights[light_id]
                if not _groups_match(light["group"], group):
                    continue
                value = self._contribution(light, pos)
                if value > 0.0:
                    rows.append((light_id, value))
            rows.sort(key=lambda row: (-row[1], row[0]))
            self._composites += 1
            return rows[:self.max_lights_per_sprite]

    def stats(self) -> dict:
        with self._lock:
            return {
                "lights": len(self._lights),
                "segments": len(self._segments),
                "polygon_builds": self._polygon_builds,
                "composites": self._composites,
            }

    # -- persistence ----------------------------------------------------

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "version": self.SNAPSHOT_VERSION,
                "lights": copy.deepcopy(self._lights),
                "occluders": copy.deepcopy(self._segments),
                "segment_version": self._segment_version,
                "polygon_builds": self._polygon_builds,
                "composites": self._composites,
            }

    def restore(self, state) -> None:
        lights, segments, version, builds, composites = self._parse_snapshot(state)
        with self._lock:
            self._lights = lights
            self._segments = segments
            self._segment_version = version
            self._shadow_cache = {}
            self._polygon_builds = builds
            self._composites = composites

    def _parse_snapshot(self, state):
        def invalid(detail):
            raise LightError("SL_SNAPSHOT_INVALID", detail)

        if not isinstance(state, dict):
            invalid(state)
        if state.get("version") != self.SNAPSHOT_VERSION:
            invalid(state.get("version"))
        raw_lights = state.get("lights")
        raw_occluders = state.get("occluders")
        version = state.get("segment_version")
        builds = state.get("polygon_builds")
        composites = state.get("composites")
        if not isinstance(raw_lights, dict) or len(raw_lights) > self.MAX_LIGHTS:
            invalid(raw_lights)
        if not isinstance(raw_occluders, (list, tuple)):
            invalid(raw_occluders)
        for counter in (version, builds, composites):
            if (not isinstance(counter, int) or isinstance(counter, bool)
                    or counter < 0):
                invalid(counter)
        lights = {}
        for light_id, light in raw_lights.items():
            if not isinstance(light_id, str) or not light_id:
                invalid(light_id)
            if not isinstance(light, dict):
                invalid(light)
            point = _as_point(light.get("pos"))
            radius = light.get("radius")
            intensity = light.get("intensity")
            group = light.get("group")
            if (point is None or group is None
                    or not _is_number(radius) or radius <= 0
                    or not _is_number(intensity) or intensity <= 0):
                invalid(light)
            lights[light_id] = {
                "pos": point,
                "radius": float(radius),
                "group": copy.deepcopy(group),
                "intensity": float(intensity),
            }
        segments = []
        for segment in raw_occluders:
            try:
                segments.append(_parse_segment(segment))
            except LightError:
                invalid(segment)
        return lights, _merge_collinear(segments), version, builds, composites
