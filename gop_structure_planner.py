"""GOP structure planning: IDR alignment, B-pyramid depth and decode timestamp offsets."""

from __future__ import annotations

import threading
from dataclasses import dataclass


class GopStructureError(ValueError):
    """Raised when a GOP plan or a configuration change is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class FramePlan:
    """One planned frame: type, pyramid level, decode timestamp and owning GOP."""

    index: int
    frame_type: str
    level: int
    dts: int
    gop: int
    disposable: bool


class GopStructurePlanner:
    """Plan frame types and decode timestamp offsets for a segmented encoder."""

    def __init__(self, keyframe_interval: int = 60, max_b: int = 0,
                 pyramid_depth: int = 1, ref_frames: int = 2,
                 closed_gop: bool = True) -> None:
        self.keyframe_interval = keyframe_interval
        self.max_b = max_b
        self.pyramid_depth = pyramid_depth
        self.ref_frames = ref_frames
        self.closed_gop = closed_gop
        self._lock = threading.RLock()

    def configure(self, *, keyframe_interval: int | None = None,
                  max_b: int | None = None, pyramid_depth: int | None = None,
                  ref_frames: int | None = None,
                  closed_gop: bool | None = None) -> None:
        raise NotImplementedError

    def effective_depth(self) -> int:
        raise NotImplementedError

    def gop_starts(self, frame_count: int, segment_starts=()) -> list[int]:
        raise NotImplementedError

    def gop_bounds(self, frame_count: int,
                   segment_starts=()) -> list[tuple[int, int]]:
        raise NotImplementedError

    def gop_index(self, index: int, frame_count: int,
                  segment_starts=()) -> int:
        raise NotImplementedError

    def frame_type(self, index: int, frame_count: int,
                   segment_starts=()) -> str:
        raise NotImplementedError

    def frame_types(self, frame_count: int, segment_starts=()) -> list[str]:
        raise NotImplementedError

    def reorder_level(self, index: int, frame_count: int,
                      segment_starts=()) -> int:
        raise NotImplementedError

    def dts_offset(self, index: int, frame_count: int,
                   segment_starts=()) -> int:
        raise NotImplementedError

    def plan(self, frame_count: int, segment_starts=()) -> list[FramePlan]:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def reset(self) -> None:
        raise NotImplementedError
