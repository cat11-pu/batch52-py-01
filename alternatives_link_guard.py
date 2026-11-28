"""Alternative link groups: priority arbitration, manual pinning, transactional switching."""

from __future__ import annotations

import threading
from dataclasses import dataclass

MODES = ("auto", "manual")
MAX_PRIORITY = 32767
NAME_MAX = 64
SNAPSHOT_VERSION = 1


class AlternativesError(ValueError):
    """Raised when a link group operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Candidate:
    group: str
    path: str
    priority: int
    slaves: tuple[tuple[str, str], ...]
    index: int


@dataclass(frozen=True)
class LinkTarget:
    name: str
    link_path: str
    target: str | None


@dataclass(frozen=True)
class LinkState:
    group: str
    mode: str
    master_link: str
    master_target: str | None
    slaves: tuple[LinkTarget, ...]
    generation: int


@dataclass(frozen=True)
class GroupState:
    name: str
    master_link: str
    slaves: tuple[tuple[str, str], ...]
    mode: str
    selection: str | None
    generation: int


@dataclass(frozen=True)
class SwitchResult:
    group: str
    status: str
    previous_target: str | None
    target: str | None
    generation: int


class AlternativesGuard:
    """Pick a candidate per link group and keep master plus slave links in step."""

    def __init__(self, *, max_groups: int = 128, max_candidates: int = 64) -> None:
        self.max_groups = max_groups
        self.max_candidates = max_candidates
        self._lock = threading.RLock()
        self._groups: dict[str, dict] = {}
        self._targets: dict[str, tuple[bool, bool]] = {}
        self._counters = {"installs": 0, "replaced": 0, "switches": 0,
                          "recalculations": 0, "refused": 0}

    def register_group(self, name: str, *, master_link: str,
                       slaves: dict | None = None) -> GroupState:
        raise NotImplementedError

    def unregister_group(self, name: str) -> GroupState:
        raise NotImplementedError

    def install_candidate(self, group: str, path: str, *, priority: int,
                          slaves: dict | None = None) -> Candidate:
        raise NotImplementedError

    def remove_candidate(self, group: str, path: str) -> Candidate:
        raise NotImplementedError

    def candidates(self, group: str) -> tuple[Candidate, ...]:
        raise NotImplementedError

    def selected(self, group: str) -> Candidate | None:
        raise NotImplementedError

    def set_target_state(self, path: str, *, exists: bool = True,
                         executable: bool = True) -> None:
        raise NotImplementedError

    def links(self, group: str) -> LinkState:
        raise NotImplementedError

    def recalculate(self, group: str) -> SwitchResult:
        raise NotImplementedError

    def switch(self, group: str, path: str) -> SwitchResult:
        raise NotImplementedError

    def set_mode(self, group: str, mode: str) -> LinkState:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
