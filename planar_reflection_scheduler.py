"""Planar reflection scheduler: mirrored cameras, oblique clip planes, shared targets."""

from __future__ import annotations

import math
import threading
from dataclasses import dataclass


class ReflectionError(ValueError):
    """Raised when a reflection request is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class MirrorCamera:
    """Camera sampled below a mirror plane."""

    position: tuple
    forward: tuple
    up: tuple
    oblique_clip: tuple
    visible: bool


class PlanarReflectionScheduler:
    """Decides which mirror planes get a reflection pass each frame."""

    SNAPSHOT_VERSION = 1
    STATES = ("idle", "visible", "hidden", "rendered", "stale")

    def __init__(self, *, max_targets: int = 8) -> None:
        self.max_targets = max_targets
        self._lock = threading.Lock()
        self._planes: dict[str, dict] = {}
        self._group_target: dict[tuple, int] = {}
        self._used_targets: set[int] = set()
        self._rendered = 0

    # -- helpers ----------------------------------------------------------

    @staticmethod
    def _vec3(value, code, detail):
        try:
            x, y, z = value
            vec = (float(x), float(y), float(z))
        except (TypeError, ValueError):
            raise ReflectionError(code, detail) from None
        if any(math.isnan(v) or math.isinf(v) for v in vec):
            raise ReflectionError(code, detail)
        return vec

    @staticmethod
    def _number(value, code, detail):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ReflectionError(code, detail)
        result = float(value)
        if math.isnan(result) or math.isinf(result):
            raise ReflectionError(code, detail)
        return result

    def _plane_locked(self, plane_id) -> dict:
        try:
            return self._planes[plane_id]
        except KeyError:
            raise ReflectionError("PR_UNKNOWN_PLANE", plane_id) from None

    @staticmethod
    def _normalize(normal, code):
        vec = PlanarReflectionScheduler._vec3(normal, code, "normal")
        length = math.sqrt(vec[0] ** 2 + vec[1] ** 2 + vec[2] ** 2)
        if length == 0.0:
            raise ReflectionError(code, "zero normal")
        return (vec[0] / length, vec[1] / length, vec[2] / length)

    @staticmethod
    def _plane_key(normal, offset) -> tuple:
        """Canonical key for the geometric plane, sign-independent."""
        for component in normal:
            if component != 0.0:
                if component < 0.0:
                    return ((-normal[0], -normal[1], -normal[2]), -offset)
                return (normal, offset)
        return (normal, offset)

    # -- registration ---------------------------------------------------

    def register(self, plane_id, normal, offset, priority: int = 0) -> int:
        """Register a mirror plane and return the render target it owns."""
        if not isinstance(plane_id, str) or not plane_id:
            raise ReflectionError("PR_INVALID_PLANE", "plane_id")
        unit = self._normalize(normal, "PR_INVALID_PLANE")
        offset = self._number(offset, "PR_INVALID_PLANE", "offset")
        self._number(priority, "PR_INVALID_PLANE", "priority")
        key = self._plane_key(unit, offset)
        with self._lock:
            if plane_id in self._planes:
                raise ReflectionError("PR_DUPLICATE_PLANE", plane_id)
            target = self._group_target.get(key)
            if target is None:
                for candidate in range(self.max_targets):
                    if candidate not in self._used_targets:
                        target = candidate
                        break
                else:
                    raise ReflectionError("PR_TARGET_EXHAUSTED", plane_id)
                self._group_target[key] = target
                self._used_targets.add(target)
            self._planes[plane_id] = {
                "id": plane_id,
                "normal": unit,
                "offset": offset,
                "priority": priority,
                "key": key,
                "target": target,
                "state": "idle",
                "active": False,
            }
            return target

    def unregister(self, plane_id) -> bool:
        with self._lock:
            plane = self._plane_locked(plane_id)
            del self._planes[plane_id]
            if not any(p["key"] == plane["key"] for p in self._planes.values()):
                self._group_target.pop(plane["key"], None)
                self._used_targets.discard(plane["target"])
            return True

    def plane_of(self, plane_id) -> dict:
        with self._lock:
            return dict(self._plane_locked(plane_id))

    def plane_count(self) -> int:
        with self._lock:
            return len(self._planes)

    def distance_to_plane(self, plane_id, point) -> float:
        """Signed distance from ``point`` to the registered plane."""
        point = self._vec3(point, "PR_INVALID_PLANE", "point")
        with self._lock:
            plane = self._plane_locked(plane_id)
            normal = plane["normal"]
            return (normal[0] * point[0] + normal[1] * point[1]
                    + normal[2] * point[2] - plane["offset"])

    # -- camera ---------------------------------------------------------

    def camera_for(self, plane_id, camera) -> MirrorCamera:
        """Build the mirror camera for one plane from a plain camera dict."""
        try:
            position = self._vec3(camera["position"], "PR_INVALID_PLANE", "position")
            forward = self._vec3(camera["forward"], "PR_INVALID_PLANE", "forward")
            up = self._vec3(camera["up"], "PR_INVALID_PLANE", "up")
        except (TypeError, KeyError):
            raise ReflectionError("PR_INVALID_PLANE", "camera") from None
        with self._lock:
            plane = self._plane_locked(plane_id)
            normal = plane["normal"]
            offset = plane["offset"]
            distance = (normal[0] * position[0] + normal[1] * position[1]
                        + normal[2] * position[2] - offset)
            visible = distance > 0.0

            def mirror(vec, dist):
                return (vec[0] - 2.0 * dist * normal[0],
                        vec[1] - 2.0 * dist * normal[1],
                        vec[2] - 2.0 * dist * normal[2])

            mirrored_position = mirror(position, distance)
            mirrored_forward = mirror(
                forward, sum(n * f for n, f in zip(normal, forward)))
            mirrored_up = mirror(
                up, sum(n * u for n, u in zip(normal, up)))
            plane["state"] = "visible" if visible else "hidden"
            plane["active"] = visible
            return MirrorCamera(
                position=mirrored_position,
                forward=mirrored_forward,
                up=mirrored_up,
                oblique_clip=(normal[0], normal[1], normal[2], -offset),
                visible=visible,
            )

    # -- frame scheduling -----------------------------------------------

    def render_target(self, plane_id) -> int:
        with self._lock:
            return self._plane_locked(plane_id)["target"]

    def begin_frame(self, budget: int) -> list:
        """Return the plane ids refreshed this frame, hardest priority first."""
        if isinstance(budget, bool) or not isinstance(budget, int) or budget < 0:
            raise ReflectionError("PR_INVALID_BUDGET", budget)
        with self._lock:
            groups: dict[tuple, list] = {}
            for plane in self._planes.values():
                if plane["active"]:
                    groups.setdefault(plane["key"], []).append(plane)
            ordered = sorted(
                groups.values(),
                key=lambda members: (
                    -max(m["priority"] for m in members),
                    min(m["id"] for m in members),
                ),
            )
            for members in ordered:
                for plane in members:
                    plane["state"] = "stale"
            refreshed = []
            for members in ordered[:budget]:
                for plane in sorted(members, key=lambda m: m["id"]):
                    plane["state"] = "rendered"
                    refreshed.append(plane["id"])
            self._rendered = len(refreshed)
            return refreshed

    def state_of(self, plane_id) -> str:
        """One of idle, visible, hidden, rendered or stale."""
        with self._lock:
            return self._plane_locked(plane_id)["state"]

    def target_owners(self) -> dict:
        with self._lock:
            return {pid: plane["target"] for pid, plane in self._planes.items()}

    def stats(self) -> dict:
        with self._lock:
            return {
                "planes": len(self._planes),
                "targets": len(self._used_targets),
                "rendered": self._rendered,
            }

    # -- persistence ----------------------------------------------------

    def snapshot(self) -> dict:
        with self._lock:
            planes = [
                {
                    "id": plane["id"],
                    "normal": tuple(plane["normal"]),
                    "offset": plane["offset"],
                    "priority": plane["priority"],
                    "target": plane["target"],
                    "state": plane["state"],
                    "active": plane["active"],
                }
                for plane in sorted(
                    self._planes.values(), key=lambda p: p["id"])
            ]
            next_target = max(self._used_targets) + 1 if self._used_targets else 0
            return {
                "version": self.SNAPSHOT_VERSION,
                "planes": planes,
                "next_target": next_target,
                "rendered": self._rendered,
            }

    def restore(self, state) -> None:
        invalid = ReflectionError("PR_SNAPSHOT_INVALID", "malformed state")
        if not isinstance(state, dict):
            raise invalid
        if state.get("version") != self.SNAPSHOT_VERSION:
            raise invalid
        entries = state.get("planes")
        next_target = state.get("next_target")
        rendered = state.get("rendered")
        if not isinstance(entries, list):
            raise invalid
        if (isinstance(next_target, bool) or not isinstance(next_target, int)
                or not 0 <= next_target <= self.max_targets):
            raise invalid
        if isinstance(rendered, bool) or not isinstance(rendered, int) or rendered < 0:
            raise invalid

        planes: dict[str, dict] = {}
        for entry in entries:
            if not isinstance(entry, dict):
                raise invalid
            try:
                plane_id = entry["id"]
                normal = entry["normal"]
                offset = entry["offset"]
                priority = entry["priority"]
                target = entry["target"]
                plane_state = entry["state"]
                active = entry["active"]
            except KeyError:
                raise invalid from None
            if not isinstance(plane_id, str) or not plane_id or plane_id in planes:
                raise invalid
            try:
                unit = self._normalize(normal, "PR_SNAPSHOT_INVALID")
                offset = self._number(offset, "PR_SNAPSHOT_INVALID", "offset")
                self._number(priority, "PR_SNAPSHOT_INVALID", "priority")
            except ReflectionError:
                raise invalid from None
            if (isinstance(target, bool) or not isinstance(target, int)
                    or not 0 <= target < self.max_targets):
                raise invalid
            if plane_state not in self.STATES or not isinstance(active, bool):
                raise invalid
            planes[plane_id] = {
                "id": plane_id,
                "normal": unit,
                "offset": offset,
                "priority": priority,
                "key": self._plane_key(unit, offset),
                "target": target,
                "state": plane_state,
                "active": active,
            }
        group_target: dict[tuple, int] = {}
        used_targets: set[int] = set()
        for plane in planes.values():
            known = group_target.get(plane["key"])
            if known is None:
                if plane["target"] in used_targets:
                    raise invalid
                group_target[plane["key"]] = plane["target"]
                used_targets.add(plane["target"])
            elif known != plane["target"]:
                raise invalid
        expected_next = max(used_targets) + 1 if used_targets else 0
        if next_target != expected_next:
            raise invalid

        with self._lock:
            self._planes = planes
            self._group_target = group_target
            self._used_targets = used_targets
            self._rendered = rendered
