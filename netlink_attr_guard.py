"""Netlink attribute validation: nested lengths, namespace write modes and dump budget."""

from __future__ import annotations

import threading
from dataclasses import dataclass

NLA_F_NESTED = 0x8000
NLA_TYPE_MASK = 0x3FFF


class NetlinkAttrError(ValueError):
    """Raised when an attribute buffer or a policy lookup is refused."""

    def __init__(self, code: str, detail: object = None,
                 offset: int | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail
        self.offset = offset


@dataclass(frozen=True)
class Attr:
    type_id: int
    nested: bool
    payload: bytes
    offset: int
    children: tuple["Attr", ...] = ()


@dataclass(frozen=True)
class AttrReport:
    ok: bool
    code: str
    request_type: str
    namespace: str
    attrs: tuple[Attr, ...]
    missing: tuple[int, ...] = ()
    offset: int | None = None


@dataclass(frozen=True)
class DumpPage:
    items: tuple
    next_cursor: int | None
    has_more: bool


def parse_attrs(buffer, *, max_depth: int = 3) -> tuple[Attr, ...]:
    raise NotImplementedError


class NetlinkAttrGuard:
    """Validate configuration netlink requests against a policy table."""

    def __init__(self, *, max_depth: int = 3, max_total_len: int = 4096,
                 max_attrs: int = 64, dump_budget: int = 32) -> None:
        self.max_depth = max_depth
        self.max_total_len = max_total_len
        self.max_attrs = max_attrs
        self.dump_budget = dump_budget
        self._lock = threading.RLock()

    def define_policy(self, request_type: str, *, required=(),
                      optional=(), write: bool = False) -> None:
        raise NotImplementedError

    def policy(self, request_type: str) -> dict:
        raise NotImplementedError

    def set_namespace_mode(self, namespace: str, mode: str) -> None:
        raise NotImplementedError

    def validate(self, namespace: str, request_type: str, buffer) -> AttrReport:
        raise NotImplementedError

    def slice_dump(self, entries, cursor: int = 0) -> DumpPage:
        raise NotImplementedError

    def policies(self) -> tuple[str, ...]:
        raise NotImplementedError

    def namespaces(self) -> tuple[tuple[str, str], ...]:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
