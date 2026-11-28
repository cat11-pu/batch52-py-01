"""clone/clone3 flag admission: mutex masks, per-profile namespace sets, thread-group checks."""

from __future__ import annotations

import threading
from dataclasses import dataclass

CLONE_VM = 0x00000100
CLONE_FS = 0x00000200
CLONE_FILES = 0x00000400
CLONE_SIGHAND = 0x00000800
CLONE_PARENT = 0x00008000
CLONE_THREAD = 0x00010000
CLONE_NEWNS = 0x00020000
CLONE_NEWCGROUP = 0x02000000
CLONE_NEWUTS = 0x04000000
CLONE_NEWIPC = 0x08000000
CLONE_NEWUSER = 0x10000000
CLONE_NEWPID = 0x20000000
CLONE_NEWNET = 0x40000000

KNOWN_FLAGS = {
    "CLONE_VM": CLONE_VM,
    "CLONE_FS": CLONE_FS,
    "CLONE_FILES": CLONE_FILES,
    "CLONE_SIGHAND": CLONE_SIGHAND,
    "CLONE_PARENT": CLONE_PARENT,
    "CLONE_THREAD": CLONE_THREAD,
    "CLONE_NEWNS": CLONE_NEWNS,
    "CLONE_NEWCGROUP": CLONE_NEWCGROUP,
    "CLONE_NEWUTS": CLONE_NEWUTS,
    "CLONE_NEWIPC": CLONE_NEWIPC,
    "CLONE_NEWUSER": CLONE_NEWUSER,
    "CLONE_NEWPID": CLONE_NEWPID,
    "CLONE_NEWNET": CLONE_NEWNET,
}

KNOWN_MASK = 0
for _value in KNOWN_FLAGS.values():
    KNOWN_MASK |= _value

NAMESPACE_FLAGS = (
    "CLONE_NEWNS",
    "CLONE_NEWCGROUP",
    "CLONE_NEWUTS",
    "CLONE_NEWIPC",
    "CLONE_NEWUSER",
    "CLONE_NEWPID",
    "CLONE_NEWNET",
)

# Kernel-level invalid pairs; they are refused for every profile.
MUTEX_PAIRS = (
    ("CLONE_NEWPID", "CLONE_THREAD"),
    ("CLONE_THREAD", "CLONE_PARENT"),
)

SNAPSHOT_VERSION = 1


class CloneFlagError(ValueError):
    """Raised when a flag table or a counter operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class FlagVerdict:
    allowed: bool
    code: str
    conflicts: tuple[str, ...]
    reason: str


@dataclass(frozen=True)
class ProfileRule:
    name: str
    namespaces: tuple[str, ...]
    forbidden: tuple[tuple[str, str], ...]


class CloneFlagGuard:
    """Decide whether a clone flag mask may create a process under a profile."""

    def __init__(self, *, max_concurrent: int = 8,
                 profiles: dict[str, ProfileRule] | None = None) -> None:
        self.max_concurrent = max_concurrent
        self._lock = threading.RLock()

    def parse_flags(self, names) -> int:
        raise NotImplementedError

    def format_flags(self, mask: int) -> str:
        raise NotImplementedError

    def flag_names(self, mask: int) -> tuple[str, ...]:
        raise NotImplementedError

    def describe_profile(self, name: str) -> ProfileRule:
        raise NotImplementedError

    def check_flags(self, flags: int, *, profile: str = "sandbox-default",
                    target_is_thread: bool = False) -> FlagVerdict:
        raise NotImplementedError

    def explain(self, flags: int, *, profile: str = "sandbox-default") -> tuple[str, ...]:
        raise NotImplementedError

    def admit(self, flags: int, *, profile: str = "sandbox-default") -> FlagVerdict:
        raise NotImplementedError

    def finish(self, profile: str) -> None:
        raise NotImplementedError

    def rate_stats(self) -> dict:
        raise NotImplementedError

    def install_profiles(self, profiles: dict[str, ProfileRule]) -> int:
        raise NotImplementedError

    def table_generation(self) -> int:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError
