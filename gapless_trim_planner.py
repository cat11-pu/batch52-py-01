"""Gapless trim planning: encoder delay, tail padding and timestamp rebasing."""

from __future__ import annotations

import threading
from dataclasses import dataclass


class GaplessError(ValueError):
    """Raised when a trim plan or a configuration change is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class TrimPlan:
    """Sample window selected for one track or segment."""

    start_sample: int
    end_sample: int
    output_samples: int
    first_timestamp: int
    duration_ms: float


class GaplessTrimPlanner:
    """Compute gapless sample windows for encoder-delayed, padded streams."""

    def __init__(self, encoder_delay: int = 0, padding: int = 0,
                 sample_rate: int = 44100) -> None:
        self.encoder_delay = encoder_delay
        self.padding = padding
        self.sample_rate = sample_rate
        self._lock = threading.RLock()

    def configure(self, *, encoder_delay: int | None = None,
                  padding: int | None = None,
                  sample_rate: int | None = None) -> None:
        raise NotImplementedError

    def plan(self, decoded_samples: int, trim=None) -> TrimPlan:
        raise NotImplementedError

    def trim_bounds(self, decoded_samples: int,
                    trim=None) -> tuple[int, int]:
        raise NotImplementedError

    def apply_trim(self, decoded_samples: int, trim=None) -> int:
        raise NotImplementedError

    def rebase(self, timestamps: list[int]) -> list[int]:
        raise NotImplementedError

    def declared_delay(self, container_value) -> int:
        raise NotImplementedError

    def split_frames(self, sample_count: int, frame_size: int) -> list[int]:
        raise NotImplementedError

    def chain(self, decoded_list: list[int], trims=None) -> list[TrimPlan]:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def reset(self) -> None:
        raise NotImplementedError
