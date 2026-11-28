"""Combo chain guard: frame-numbered inputs, cancel-window chaining, break cooldown."""

from __future__ import annotations

from dataclasses import dataclass


class ComboError(ValueError):
    """Raised when a frame number or guard operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class ComboSegment:
    """One move of a combo chain, measured in frames."""

    stage: int
    name: str
    startup: int
    active: int
    recovery: int
    cancel_open: int
    cancel_close: int
    damage: int

    @property
    def total_frames(self) -> int:
        return self.startup + self.active + self.recovery


@dataclass(frozen=True)
class BufferEntry:
    """An attack input carrying the frame the player actually pressed."""

    frame: int
    intent: str


@dataclass(frozen=True)
class ChainResult:
    success: bool
    stage: int
    reason: str
    consumed_frame: int
    multiplier: int


class ComboChainGuard:
    """Authoritative combo state machine fed by frame-numbered inputs."""

    def __init__(self, segments, *, buffer_capacity: int = 8,
                 buffer_max_age: int = 12, max_multiplier: int = 250,
                 multiplier_step: int = 25, cooldown_frames: int = 30) -> None:
        self.segments = tuple(segments)
        self.buffer_capacity = buffer_capacity
        self.buffer_max_age = buffer_max_age
        self.max_multiplier = max_multiplier
        self.multiplier_step = multiplier_step
        self.cooldown_frames = cooldown_frames
        self._frame = 0
        self._stage = 0
        self._segment_start = 0
        self._cooldown_until = 0
        self._buffer = []
        self._settled = 0

    # -- input buffering -------------------------------------------------
    def push_input(self, frame: int, intent: str = "attack") -> BufferEntry:
        raise NotImplementedError

    def buffer_snapshot(self) -> tuple:
        raise NotImplementedError

    # -- frame advance ---------------------------------------------------
    def advance(self, frames: int = 1) -> int:
        raise NotImplementedError

    def current_frame(self) -> int:
        raise NotImplementedError

    # -- chain resolution ------------------------------------------------
    def try_chain(self, input_frame: int) -> ChainResult:
        raise NotImplementedError

    def in_cancel_window(self, frame: int | None = None) -> bool:
        raise NotImplementedError

    def current_stage(self) -> int:
        raise NotImplementedError

    def current_segment(self):
        raise NotImplementedError

    def segment_frame(self) -> int:
        raise NotImplementedError

    def multiplier(self) -> int:
        raise NotImplementedError

    # -- break and cooldown ----------------------------------------------
    def break_chain(self) -> int:
        raise NotImplementedError

    def in_cooldown(self) -> bool:
        raise NotImplementedError

    def cooldown_remaining(self) -> int:
        raise NotImplementedError

    # -- server-authoritative hit ----------------------------------------
    def register_hit(self, frame: int | None = None) -> int:
        raise NotImplementedError

    def settle_damage(self) -> int:
        raise NotImplementedError

    # -- persistence ------------------------------------------------------
    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError
