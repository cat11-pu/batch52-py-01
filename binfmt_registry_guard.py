"""binfmt_misc registry: masked magic matching, registration order, fix-binary handles."""

from __future__ import annotations

import threading
from dataclasses import dataclass

ALLOWED_FLAGS = "FOC"
DEFAULT_NAMESPACE = "default"
SNAPSHOT_VERSION = 1


class BinfmtError(ValueError):
    """Raised when a registry operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Entry:
    index: int
    name: str
    namespace: str
    interpreter: str
    magic: bytes | None
    mask: bytes | None
    extension: str | None
    flags: str
    offset: int


@dataclass(frozen=True)
class Match:
    entry: Entry
    via: str
    argv: tuple[str, ...]


@dataclass(frozen=True)
class OpenHandle:
    handle_id: int
    path: str
    entry_name: str
    namespace: str
    interpreter: str
    argv: tuple[str, ...]
    pinned: bool


class BinfmtRegistryGuard:
    """Register binary format handlers and resolve executables to an interpreter."""

    def __init__(self, *, max_entries: int = 128) -> None:
        self.max_entries = max_entries
        self._lock = threading.RLock()
        self._namespaces: dict[str, dict] = {}
        self._handles: dict[int, dict] = {}
        self._next_handle = 1
        self._counters = {
            "registrations": 0,
            "unregistrations": 0,
            "matches": 0,
            "no_match": 0,
            "replaced": 0,
            "handles": 0,
            "closed": 0,
        }

    def register(self, name: str, *, interpreter: str, magic: bytes | None = None,
                 mask: bytes | None = None, extension: str | None = None,
                 flags: str = "", offset: int = 0,
                 namespace: str = DEFAULT_NAMESPACE) -> Entry:
        raise NotImplementedError

    def unregister(self, name: str, *, namespace: str = DEFAULT_NAMESPACE) -> Entry:
        raise NotImplementedError

    def get(self, name: str, *, namespace: str = DEFAULT_NAMESPACE) -> Entry:
        raise NotImplementedError

    def entries(self, *, namespace: str = DEFAULT_NAMESPACE) -> tuple[Entry, ...]:
        raise NotImplementedError

    def namespaces(self) -> tuple[str, ...]:
        raise NotImplementedError

    def match_entry(self, path: str, header: bytes, *, namespace: str = DEFAULT_NAMESPACE,
              executable: bool = True) -> Match | None:
        raise NotImplementedError

    def open_binary(self, path: str, header: bytes, *, namespace: str = DEFAULT_NAMESPACE,
                    executable: bool = True) -> OpenHandle:
        raise NotImplementedError

    def handle(self, handle_id: int) -> OpenHandle:
        raise NotImplementedError

    def close_handle(self, handle_id: int) -> OpenHandle:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
