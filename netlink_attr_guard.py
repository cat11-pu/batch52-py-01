"""Netlink attribute validation: nested lengths, namespace write modes and dump budget."""

from __future__ import annotations

import copy
import struct
import threading
from dataclasses import dataclass

NLA_F_NESTED = 0x8000
NLA_TYPE_MASK = 0x3FFF
_HEADER_LEN = 4
_ALIGN = 4
_SNAPSHOT_VERSION = 1
_STAT_KEYS = ("policies", "namespaces", "validated", "rejected", "dumped")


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
    if not buffer:
        return ()
    return _parse_layer(bytes(buffer), 0, len(buffer), 1, max_depth)


def _parse_layer(buffer: bytes, start: int, end: int,
                 depth: int, max_depth: int) -> tuple[Attr, ...]:
    attrs: list[Attr] = []
    pos = start
    while pos < end:
        if end - pos < _HEADER_LEN:
            raise NetlinkAttrError("NATTR_TRUNCATED", offset=pos)
        declared_len, raw_type = struct.unpack_from("<HH", buffer, pos)
        if declared_len < _HEADER_LEN:
            raise NetlinkAttrError("NATTR_INVALID_LEN", offset=pos)
        if declared_len > end - pos:
            raise NetlinkAttrError("NATTR_TRUNCATED", offset=pos)
        type_id = raw_type & NLA_TYPE_MASK
        is_nested = bool(raw_type & NLA_F_NESTED)
        payload = buffer[pos + _HEADER_LEN:pos + declared_len]
        children: tuple[Attr, ...] = ()
        if is_nested:
            if depth >= max_depth:
                raise NetlinkAttrError("NATTR_DEPTH_EXCEEDED", offset=pos)
            children = _parse_layer(
                buffer, pos + _HEADER_LEN, pos + declared_len,
                depth + 1, max_depth)
        attrs.append(Attr(type_id, is_nested, payload, pos, children))
        pos += (declared_len + _ALIGN - 1) & ~(_ALIGN - 1)
    return tuple(attrs)


class NetlinkAttrGuard:
    """Validate configuration netlink requests against a policy table."""

    def __init__(self, *, max_depth: int = 3, max_total_len: int = 4096,
                 max_attrs: int = 64, dump_budget: int = 32) -> None:
        self.max_depth = max_depth
        self.max_total_len = max_total_len
        self.max_attrs = max_attrs
        self.dump_budget = dump_budget
        self._lock = threading.RLock()
        self._policies: dict[str, dict] = {}
        self._namespaces: dict[str, str] = {}
        self._validated = 0
        self._rejected = 0
        self._dumped = 0

    def define_policy(self, request_type: str, *, required=(),
                      optional=(), write: bool = False) -> None:
        policy_entry = {
            "required": tuple(sorted(set(required))),
            "optional": tuple(sorted(set(optional))),
            "write": bool(write),
        }
        with self._lock:
            self._policies[request_type] = policy_entry

    def policy(self, request_type: str) -> dict:
        with self._lock:
            entry = self._policies.get(request_type)
            if entry is None:
                raise NetlinkAttrError("NATTR_POLICY_UNKNOWN",
                                       detail=request_type)
            return dict(entry)

    def set_namespace_mode(self, namespace: str, mode: str) -> None:
        if mode not in ("rw", "ro"):
            raise NetlinkAttrError("NATTR_NAMESPACE_INVALID",
                                   detail=(namespace, mode))
        with self._lock:
            self._namespaces[namespace] = mode

    def validate(self, namespace: str, request_type: str, buffer) -> AttrReport:
        with self._lock:
            if len(buffer) > self.max_total_len:
                raise NetlinkAttrError("NATTR_TOO_LARGE",
                                       detail=len(buffer))
            mode = self._namespaces.get(namespace)
            if mode is None:
                raise NetlinkAttrError("NATTR_NAMESPACE_UNKNOWN",
                                       detail=namespace)
            policy_entry = self._policies.get(request_type)
            if policy_entry is None:
                raise NetlinkAttrError("NATTR_POLICY_UNKNOWN",
                                       detail=request_type)
            if policy_entry["write"] and mode != "rw":
                raise NetlinkAttrError("NATTR_NAMESPACE_READONLY",
                                       detail=(namespace, request_type))

            attrs = parse_attrs(buffer, max_depth=self.max_depth)
            if len(attrs) > self.max_attrs:
                raise NetlinkAttrError("NATTR_TOO_MANY", detail=len(attrs))

            required = set(policy_entry["required"])
            optional = set(policy_entry["optional"])
            allowed = required | optional
            seen: set[int] = set()
            failure_code = None
            failure_offset = None
            for attr in attrs:
                if attr.type_id in seen:
                    failure_code = "duplicate_attr"
                    failure_offset = attr.offset
                    break
                seen.add(attr.type_id)
                if attr.type_id not in allowed:
                    failure_code = "unexpected_attr"
                    failure_offset = attr.offset
                    break

            if failure_code is not None:
                self._rejected += 1
                return AttrReport(False, failure_code, request_type,
                                  namespace, attrs, offset=failure_offset)

            missing = tuple(sorted(required - seen))
            if missing:
                self._rejected += 1
                return AttrReport(False, "missing_required", request_type,
                                  namespace, attrs, missing=missing)

            self._validated += 1
            return AttrReport(True, "ok", request_type, namespace, attrs)

    def slice_dump(self, entries, cursor: int = 0) -> DumpPage:
        with self._lock:
            items_tuple = tuple(entries)
            total = len(items_tuple)
            if cursor < 0 or cursor >= total:
                return DumpPage((), None, False)
            end = min(total, cursor + self.dump_budget)
            page_items = items_tuple[cursor:end]
            has_more = end < total
            self._dumped += len(page_items)
            return DumpPage(page_items, end if has_more else None, has_more)

    def policies(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(sorted(self._policies))

    def namespaces(self) -> tuple[tuple[str, str], ...]:
        with self._lock:
            return tuple(sorted(self._namespaces.items()))

    def snapshot(self) -> dict:
        with self._lock:
            return copy.deepcopy({
                "version": _SNAPSHOT_VERSION,
                "policies": self._policies,
                "namespaces": self._namespaces,
                "stats": self._stats_locked(),
            })

    def restore(self, state: dict) -> None:
        policies, namespaces, stats = _validate_snapshot(state)
        with self._lock:
            self._policies = copy.deepcopy(policies)
            self._namespaces = copy.deepcopy(namespaces)
            self._validated = stats["validated"]
            self._rejected = stats["rejected"]
            self._dumped = stats["dumped"]

    def stats(self) -> dict:
        with self._lock:
            return self._stats_locked()

    def _stats_locked(self) -> dict:
        return {
            "policies": len(self._policies),
            "namespaces": len(self._namespaces),
            "validated": self._validated,
            "rejected": self._rejected,
            "dumped": self._dumped,
        }


def _validate_snapshot(state):
    if not isinstance(state, dict):
        raise NetlinkAttrError("NATTR_SNAPSHOT_INVALID")
    if not all(key in state for key in ("version", "policies",
                                        "namespaces", "stats")):
        raise NetlinkAttrError("NATTR_SNAPSHOT_INVALID")
    if not isinstance(state["version"], int):
        raise NetlinkAttrError("NATTR_SNAPSHOT_INVALID")

    policies = state["policies"]
    if not isinstance(policies, dict):
        raise NetlinkAttrError("NATTR_SNAPSHOT_INVALID")
    for request_type, entry in policies.items():
        if not isinstance(request_type, str) or not isinstance(entry, dict):
            raise NetlinkAttrError("NATTR_SNAPSHOT_INVALID")
        if not set(entry) == {"required", "optional", "write"}:
            raise NetlinkAttrError("NATTR_SNAPSHOT_INVALID")
        for field_name in ("required", "optional"):
            field_value = entry[field_name]
            if not isinstance(field_value, tuple) or not all(
                    isinstance(type_id, int) for type_id in field_value):
                raise NetlinkAttrError("NATTR_SNAPSHOT_INVALID")
        if not isinstance(entry["write"], bool):
            raise NetlinkAttrError("NATTR_SNAPSHOT_INVALID")

    namespaces = state["namespaces"]
    if not isinstance(namespaces, dict):
        raise NetlinkAttrError("NATTR_SNAPSHOT_INVALID")
    for namespace, mode in namespaces.items():
        if not isinstance(namespace, str) or mode not in ("rw", "ro"):
            raise NetlinkAttrError("NATTR_SNAPSHOT_INVALID")

    stats = state["stats"]
    if not isinstance(stats, dict) or set(stats) != set(_STAT_KEYS):
        raise NetlinkAttrError("NATTR_SNAPSHOT_INVALID")
    if not all(isinstance(stats[key], int) for key in _STAT_KEYS):
        raise NetlinkAttrError("NATTR_SNAPSHOT_INVALID")

    return policies, namespaces, stats
