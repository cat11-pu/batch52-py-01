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

    def __init__(self, *, max_targets: int = 8) -> None:
        self.max_targets = max_targets
        self._lock = threading.RLock()
        self._planes: dict[str, dict] = {}
        self._used_targets: set[int] = set()
        self._rendered = 0

    # -- registration ---------------------------------------------------

    def register(self, plane_id, normal, offset, priority: int = 0) -> int:
        """Register a mirror plane and return the render target it owns."""
        raise NotImplementedError

    def unregister(self, plane_id) -> bool:
        raise NotImplementedError

    def plane_of(self, plane_id) -> dict:
        raise NotImplementedError

    def plane_count(self) -> int:
        raise NotImplementedError

    def distance_to_plane(self, plane_id, point) -> float:
        """Signed distance from ``point`` to the registered plane."""
        raise NotImplementedError

    # -- camera ---------------------------------------------------------

    def camera_for(self, plane_id, camera) -> MirrorCamera:
        """Build the mirror camera for one plane from a plain camera dict."""
        raise NotImplementedError

    # -- frame scheduling -----------------------------------------------

    def render_target(self, plane_id) -> int:
        raise NotImplementedError

    def begin_frame(self, budget: int) -> list:
        """Return the plane ids refreshed this frame, hardest priority first."""
        raise NotImplementedError

    def state_of(self, plane_id) -> str:
        """One of idle, visible, hidden, rendered or stale."""
        raise NotImplementedError

    def target_owners(self) -> dict:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError

    # -- persistence ----------------------------------------------------

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state) -> None:
        raise NotImplementedError
