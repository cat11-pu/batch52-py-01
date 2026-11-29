"""Combo chain guard: frame-numbered inputs, cancel-window chaining, break cooldown."""

from __future__ import annotations

from dataclasses import dataclass
import threading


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
        if not self.segments:
            raise ComboError("SEGMENTS_INVALID", "at least one segment is required")
        if any(seg.stage != index + 1 for index, seg in enumerate(self.segments)):
            raise ComboError("SEGMENTS_INVALID", "segment stages must be 1-based and ordered")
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
        self._lock = threading.RLock()

    def _validate_input_frame(self, frame: int) -> None:
        if not isinstance(frame, int) or isinstance(frame, bool) or frame < 0 or frame > self._frame:
            raise ComboError("INPUT_FRAME_INVALID", frame)

    def _multiplier_for_stage(self, stage: int) -> int:
        if stage <= 0:
            return 0
        value = 100 + self.multiplier_step * (stage - 1)
        return min(value, self.max_multiplier)

    def _frame_in_active_window(self, frame: int) -> bool:
        if self._stage <= 0:
            return False
        segment = self.segments[self._stage - 1]
        window_open = self._segment_start + segment.cancel_open
        window_close = self._segment_start + segment.cancel_close
        return window_open <= frame <= window_close

    # -- input buffering -------------------------------------------------
    def push_input(self, frame: int, intent: str = "attack") -> BufferEntry:
        with self._lock:
            self._validate_input_frame(frame)
            entry = BufferEntry(frame=frame, intent=intent)
            self._buffer.append(entry)
            # Fixed capacity: evict the entry with the smallest frame (oldest
            # by frame age), never a still-valid opener carried by a later press.
            if len(self._buffer) > self.buffer_capacity:
                oldest_index = min(
                    range(len(self._buffer)),
                    key=lambda index: self._buffer[index].frame,
                )
                del self._buffer[oldest_index]
            self._buffer.sort(key=lambda item: item.frame)
            return entry

    def buffer_snapshot(self) -> tuple:
        with self._lock:
            return tuple(sorted(self._buffer, key=lambda item: item.frame))

    # -- frame advance ---------------------------------------------------
    def advance(self, frames: int = 1) -> int:
        with self._lock:
            if not isinstance(frames, int) or isinstance(frames, bool) or frames < 0:
                raise ComboError("ADVANCE_FRAMES_INVALID", frames)
            self._frame += frames
            # Drop entries whose frame age has exceeded the configured budget.
            age_limit = self._frame - self.buffer_max_age
            self._buffer = [
                entry for entry in self._buffer if entry.frame >= age_limit
            ]
            self._finish_segment_if_complete()
            return self._frame

    def _finish_segment_if_complete(self) -> None:
        if self._stage <= 0:
            return
        segment = self.segments[self._stage - 1]
        if self._frame - self._segment_start >= segment.total_frames:
            self._stage = 0
            self._segment_start = 0

    def current_frame(self) -> int:
        with self._lock:
            return self._frame

    # -- chain resolution ------------------------------------------------
    def try_chain(self, input_frame: int) -> ChainResult:
        with self._lock:
            if (not isinstance(input_frame, int)
                    or isinstance(input_frame, bool)
                    or input_frame < 0):
                raise ComboError("INPUT_FRAME_INVALID", input_frame)
            # A press cannot start a combo in the future. Inside an active
            # segment, a frame inside the cancel window is still honored even
            # if the server clock has not caught up with it yet.
            if input_frame > self._frame and not self._frame_in_active_window(
                    input_frame):
                raise ComboError("INPUT_FRAME_INVALID", input_frame)
            current_multiplier = self._multiplier_for_stage(self._stage)
            if self._frame < self._cooldown_until:
                return ChainResult(
                    success=False,
                    stage=self._stage,
                    reason="cooldown",
                    consumed_frame=-1,
                    multiplier=current_multiplier,
                )
            if self._stage == 0:
                self._stage = 1
                # The input's own frame is the segment origin even when the
                # network delivers it on a later server frame.
                self._segment_start = input_frame
                return ChainResult(
                    success=True,
                    stage=1,
                    reason="started",
                    consumed_frame=input_frame,
                    multiplier=self._multiplier_for_stage(1),
                )
            segment = self.segments[self._stage - 1]
            window_open = self._segment_start + segment.cancel_open
            window_close = self._segment_start + segment.cancel_close
            if not window_open <= input_frame <= window_close:
                return ChainResult(
                    success=False,
                    stage=self._stage,
                    reason="outside_cancel_window",
                    consumed_frame=-1,
                    multiplier=current_multiplier,
                )
            if self._stage >= len(self.segments):
                return ChainResult(
                    success=False,
                    stage=self._stage,
                    reason="no_next_stage",
                    consumed_frame=-1,
                    multiplier=current_multiplier,
                )
            self._stage += 1
            self._segment_start = input_frame
            return ChainResult(
                success=True,
                stage=self._stage,
                reason="chained",
                consumed_frame=input_frame,
                multiplier=self._multiplier_for_stage(self._stage),
            )

    def in_cancel_window(self, frame: int | None = None) -> bool:
        with self._lock:
            probe = self._frame if frame is None else frame
            return self._frame_in_active_window(probe)

    def current_stage(self) -> int:
        with self._lock:
            return self._stage

    def current_segment(self):
        with self._lock:
            if self._stage <= 0:
                return None
            return self.segments[self._stage - 1]

    def segment_frame(self) -> int:
        with self._lock:
            if self._stage <= 0:
                return 0
            return self._frame - self._segment_start

    def multiplier(self) -> int:
        with self._lock:
            return self._multiplier_for_stage(self._stage)

    # -- break and cooldown ----------------------------------------------
    def break_chain(self) -> int:
        with self._lock:
            self._stage = 0
            self._segment_start = 0
            self._cooldown_until = self._frame + self.cooldown_frames
            return self.cooldown_frames

    def in_cooldown(self) -> bool:
        with self._lock:
            return self._frame < self._cooldown_until

    def cooldown_remaining(self) -> int:
        with self._lock:
            return max(0, self._cooldown_until - self._frame)

    # -- server-authoritative hit ----------------------------------------
    def register_hit(self, frame: int | None = None) -> int:
        with self._lock:
            if self._stage <= 0:
                return 0
            hit_frame = self._frame if frame is None else frame
            segment = self.segments[self._stage - 1]
            relative_frame = hit_frame - self._segment_start
            active_open = segment.startup
            active_close = segment.startup + segment.active
            if not active_open <= relative_frame < active_close:
                return 0
            damage = (
                segment.damage * self._multiplier_for_stage(self._stage)
            ) // 100
            self._settled += damage
            return damage

    def settle_damage(self) -> int:
        with self._lock:
            return self._settled

    # -- persistence ------------------------------------------------------
    def snapshot(self) -> dict:
        with self._lock:
            return {
                "frame": self._frame,
                "stage": self._stage,
                "segment_start": self._segment_start,
                "cooldown_until": self._cooldown_until,
                "settled": self._settled,
                "buffer": [
                    {"frame": entry.frame, "intent": entry.intent}
                    for entry in sorted(self._buffer, key=lambda item: item.frame)
                ],
                "config": {
                    "segments": [
                        {
                            "stage": segment.stage,
                            "name": segment.name,
                            "startup": segment.startup,
                            "active": segment.active,
                            "recovery": segment.recovery,
                            "cancel_open": segment.cancel_open,
                            "cancel_close": segment.cancel_close,
                            "damage": segment.damage,
                        }
                        for segment in self.segments
                    ],
                    "buffer_capacity": self.buffer_capacity,
                    "buffer_max_age": self.buffer_max_age,
                    "max_multiplier": self.max_multiplier,
                    "multiplier_step": self.multiplier_step,
                    "cooldown_frames": self.cooldown_frames,
                },
            }

    def restore(self, state: dict) -> None:
        with self._lock:
            try:
                if not isinstance(state, dict):
                    raise ComboError("SNAPSHOT_INVALID", "state must be a dict")

                def strict_int(key: str) -> int:
                    value = state[key]
                    if not isinstance(value, int) or isinstance(value, bool):
                        raise ComboError("SNAPSHOT_INVALID", key)
                    return value

                frame = strict_int("frame")
                stage = strict_int("stage")
                segment_start = strict_int("segment_start")
                cooldown_until = strict_int("cooldown_until")
                settled = strict_int("settled")
                if frame < 0 or stage < 0 or stage > len(self.segments):
                    raise ComboError("SNAPSHOT_INVALID", "frame/stage range")
                if segment_start < 0 or segment_start > frame:
                    raise ComboError("SNAPSHOT_INVALID", "segment_start range")
                if cooldown_until < 0 or settled < 0:
                    raise ComboError("SNAPSHOT_INVALID", "cooldown/settled range")

                raw_buffer = state["buffer"]
                if not isinstance(raw_buffer, list):
                    raise ComboError("SNAPSHOT_INVALID", "buffer must be a list")
                if len(raw_buffer) > self.buffer_capacity:
                    raise ComboError("SNAPSHOT_INVALID", "buffer exceeds capacity")
                restored_buffer = []
                for item in raw_buffer:
                    if isinstance(item, BufferEntry):
                        entry = item
                    elif isinstance(item, dict):
                        entry_frame = item["frame"]
                        entry_intent = item["intent"]
                        if (not isinstance(entry_frame, int)
                                or isinstance(entry_frame, bool)
                                or entry_frame < 0 or entry_frame > frame
                                or not isinstance(entry_intent, str)):
                            raise ComboError("SNAPSHOT_INVALID", "buffer entry")
                        entry = BufferEntry(frame=entry_frame, intent=entry_intent)
                    elif isinstance(item, (tuple, list)) and len(item) == 2:
                        entry_frame, entry_intent = item
                        if (not isinstance(entry_frame, int)
                                or isinstance(entry_frame, bool)
                                or entry_frame < 0 or entry_frame > frame
                                or not isinstance(entry_intent, str)):
                            raise ComboError("SNAPSHOT_INVALID", "buffer entry")
                        entry = BufferEntry(frame=entry_frame, intent=entry_intent)
                    else:
                        raise ComboError("SNAPSHOT_INVALID", "buffer entry shape")
                    restored_buffer.append(entry)
                restored_buffer.sort(key=lambda buffered: buffered.frame)

                config = state.get("config")
                if config is not None:
                    if not isinstance(config, dict):
                        raise ComboError("SNAPSHOT_INVALID", "config shape")
                    expected = self.snapshot()["config"]
                    if config != expected:
                        raise ComboError("SNAPSHOT_INVALID", "config mismatch")
            except KeyError as error:
                raise ComboError("SNAPSHOT_INVALID", str(error)) from error
            except ComboError:
                raise
            except Exception as error:  # defensive: never mutate on bad payloads
                raise ComboError("SNAPSHOT_INVALID", str(error)) from error

            self._frame = frame
            self._stage = stage
            self._segment_start = segment_start
            self._cooldown_until = cooldown_until
            self._settled = settled
            self._buffer = restored_buffer
