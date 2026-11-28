"""One-shot boot entry selection, consecutive failure fallback and kernel parameter admission."""

from __future__ import annotations

import threading
from dataclasses import dataclass


class BootEntryError(ValueError):
    """Raised when a boot entry operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class BootEntry:
    index: int
    title: str
    params: tuple[str, ...]


@dataclass(frozen=True)
class BootDecision:
    index: int
    params: tuple[str, ...]
    source: str
    failures: int


class BootEntryGuard:
    """Track boot entries, the one-shot selection and the fallback chain."""

    def __init__(self, *, fallback_chain=(0,), max_failures: int = 3,
                 param_whitelist=("root=", "console=", "quiet", "ro"),
                 env_path: str | None = None) -> None:
        self.fallback_chain = tuple(fallback_chain)
        self.max_failures = max_failures
        self.param_whitelist = tuple(param_whitelist)
        self.env_path = env_path
        self._lock = threading.RLock()

    def register_entry(self, index: int, title: str, params=()) -> BootEntry:
        raise NotImplementedError

    def remove_entry(self, index: int) -> BootEntry:
        raise NotImplementedError

    def entries(self) -> tuple[BootEntry, ...]:
        raise NotImplementedError

    def set_next_entry(self, index: int) -> None:
        raise NotImplementedError

    def clear_next_entry(self) -> bool:
        raise NotImplementedError

    def next_entry(self) -> int | None:
        raise NotImplementedError

    def begin_boot(self) -> BootDecision:
        raise NotImplementedError

    def mark_success(self) -> None:
        raise NotImplementedError

    def validate_params(self, params) -> tuple[str, ...]:
        raise NotImplementedError

    def fallback_order(self) -> tuple[int, ...]:
        raise NotImplementedError

    def failures(self) -> int:
        raise NotImplementedError

    def history(self) -> tuple[dict, ...]:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
