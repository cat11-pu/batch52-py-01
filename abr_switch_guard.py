"""Adaptive bitrate switching guard: ladder, buffer floor, keyframe alignment, PTS rebasing."""

from __future__ import annotations

import threading
from dataclasses import dataclass


class AbrError(ValueError):
    """Raised when an adaptive bitrate operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Rendition:
    """One bitrate rung of the live ladder."""

    rendition_id: str
    bitrate_kbps: int
    width: int
    height: int
    fps: float
    time_base: int


@dataclass(frozen=True)
class SwitchPlan:
    """Advice produced by the bandwidth and buffer policy."""

    target: str
    reason: str
    upgrade: bool
    budget_kbps: int
    buffer_ms: float


class AbrSwitchGuard:
    """Tracks the ladder, keyframe index, pending switch and output timeline."""

    SNAPSHOT_VERSION = 1

    def __init__(self, *, buffer_floor_ms: float = 1200.0,
                 bandwidth_safety: float = 0.85,
                 keyframe_retention: int = 128) -> None:
        self.buffer_floor_ms = buffer_floor_ms
        self.bandwidth_safety = bandwidth_safety
        self.keyframe_retention = keyframe_retention
        self._lock = threading.RLock()

    # -- ladder ---------------------------------------------------------

    def register_rendition(self, rendition_id, *, bitrate_kbps, width, height,
                           fps=30.0, time_base=0) -> Rendition:
        """Register one rung and return its immutable record."""
        raise NotImplementedError

    def renditions(self) -> list[Rendition]:
        """Return the ladder ordered by bitrate and then by rendition id."""
        raise NotImplementedError

    def set_active(self, rendition_id) -> Rendition:
        """Force the current rung, clearing any pending switch and timeline anchors."""
        raise NotImplementedError

    def active(self):
        """Return the current rendition id, or None before one is selected."""
        raise NotImplementedError

    # -- decision -------------------------------------------------------

    def plan_switch(self, bandwidth_kbps, *, buffer_ms=None) -> SwitchPlan:
        """Advise a target rung from the bandwidth budget and the buffer level."""
        raise NotImplementedError

    # -- keyframe index -------------------------------------------------

    def observe_keyframe(self, rendition_id, *, pts) -> list[int]:
        """Record a keyframe timestamp and return the sorted index copy."""
        raise NotImplementedError

    def keyframe_index(self, rendition_id) -> list[int]:
        """Return the sorted keyframe index copy of one rung."""
        raise NotImplementedError

    # -- switch lifecycle ----------------------------------------------

    def request_switch(self, rendition_id, *, at_pts) -> dict:
        """Create a pending switch anchored on a keyframe of the target rung."""
        raise NotImplementedError

    def pending_switch(self):
        """Return a copy of the pending switch, or None when idle."""
        raise NotImplementedError

    def cancel_switch(self, *, reason="timeout") -> dict:
        """Drop the pending switch and keep playing the current rung."""
        raise NotImplementedError

    # -- frames and buffer ---------------------------------------------

    def on_frame(self, rendition_id, *, pts, duration_ms=40.0, keyframe=False) -> dict:
        """Feed one decoded frame and return its placement on the output timeline."""
        raise NotImplementedError

    def on_render(self, played_ms) -> float:
        """Consume playback time from the buffer and return the remaining level."""
        raise NotImplementedError

    def buffered_ms(self) -> float:
        """Return the current buffered media duration in milliseconds."""
        raise NotImplementedError

    # -- reporting and restart -----------------------------------------

    def stats(self) -> dict:
        """Return the eight operation counters."""
        raise NotImplementedError

    def snapshot(self) -> dict:
        """Return a detached nine-field state snapshot."""
        raise NotImplementedError

    def restore(self, state) -> None:
        """Replace the whole state from a snapshot, refusing malformed input."""
        raise NotImplementedError
