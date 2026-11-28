"""ROP gadget index: ret-terminated windows, signature normalization, bad bytes."""

from __future__ import annotations

import threading
from dataclasses import dataclass


class RopIndexError(ValueError):
    """Raised when an indexing or query operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Insn:
    """One decoded instruction with its original encoding."""

    addr: int
    mnemonic: str
    operands: tuple[str, ...] = ()
    encoding: bytes = b""


@dataclass(frozen=True)
class GadgetEntry:
    """One deduplicated gadget signature."""

    key: str
    addr: int
    count: int
    effects: frozenset[str]
    bad_mask: int
    length: int


class RopGadgetIndexer:
    """Index ret-terminated instruction windows for later gadget queries."""

    def __init__(self, *, max_entries: int = 4096,
                 max_insns_per_section: int = 1000000,
                 max_gadget_len: int = 4, page_size: int = 1024) -> None:
        self.max_entries = max_entries
        self.max_insns_per_section = max_insns_per_section
        self.max_gadget_len = max_gadget_len
        self.page_size = page_size
        self._lock = threading.RLock()

    def index_section(self, insns, base: int = 0) -> int:
        raise NotImplementedError

    def normalize(self, insns) -> str:
        raise NotImplementedError

    def effects_of(self, insns) -> frozenset[str]:
        raise NotImplementedError

    def bad_bytes(self, addr: int, length: int) -> int:
        raise NotImplementedError

    def query(self, effects=None, forbidden=None) -> tuple[GadgetEntry, ...]:
        raise NotImplementedError

    def page(self, index: int) -> tuple[GadgetEntry, ...]:
        raise NotImplementedError

    def pages(self) -> int:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError
