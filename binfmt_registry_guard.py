"""binfmt_misc registry: masked magic matching, registration order, fix-binary handles."""

from __future__ import annotations

import os
import re
import threading
from dataclasses import dataclass

ALLOWED_FLAGS = "FOC"
DEFAULT_NAMESPACE = "default"
SNAPSHOT_VERSION = 1

_NAME_RE = re.compile(r"[A-Za-z0-9._-]{1,64}\Z")
_NAMESPACE_RE = re.compile(r"[A-Za-z0-9._-]+\Z")
_HEX_RE = re.compile(r"(?:[0-9A-Fa-f]{2})*\Z")
_STAT_KEYS = (
    "registrations",
    "unregistrations",
    "matches",
    "no_match",
    "replaced",
    "handles",
    "closed",
)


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


@dataclass(frozen=True)
class _HandleRecord:
    handle_id: int
    path: str
    entry_name: str
    namespace: str
    interpreter: str
    argv: tuple[str, ...]
    pinned: bool
    entry_index: int

    def public(self) -> OpenHandle:
        return OpenHandle(
            handle_id=self.handle_id,
            path=self.path,
            entry_name=self.entry_name,
            namespace=self.namespace,
            interpreter=self.interpreter,
            argv=self.argv,
            pinned=self.pinned,
        )


class BinfmtRegistryGuard:
    """Register binary format handlers and resolve executables to an interpreter."""

    def __init__(self, *, max_entries: int = 128) -> None:
        if type(max_entries) is not int or max_entries < 0:
            raise BinfmtError("BINFMT_ENTRY_INVALID", "max_entries must be non-negative")
        self.max_entries = max_entries
        self._lock = threading.RLock()
        self._namespaces: dict[str, dict] = {}
        self._handles: dict[int, _HandleRecord] = {}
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

    @staticmethod
    def _invalid_entry(detail: object) -> BinfmtError:
        return BinfmtError("BINFMT_ENTRY_INVALID", detail)

    @classmethod
    def _validate_name(cls, name: object, *, field: str) -> str:
        if not isinstance(name, str) or _NAME_RE.fullmatch(name) is None:
            raise cls._invalid_entry(f"{field} must match [A-Za-z0-9._-]{{1,64}}")
        return name

    @classmethod
    def _validate_namespace(cls, namespace: object) -> str:
        if not isinstance(namespace, str) or _NAMESPACE_RE.fullmatch(namespace) is None:
            raise cls._invalid_entry("namespace must match [A-Za-z0-9._-]+")
        return namespace

    @classmethod
    def _validate_interpreter(cls, interpreter: object) -> str:
        if not isinstance(interpreter, str) or not interpreter or not os.path.isabs(interpreter):
            raise BinfmtError(
                "BINFMT_INTERPRETER_INVALID",
                "interpreter must be an absolute path",
            )
        return interpreter

    @staticmethod
    def _normalise_flags(flags: object) -> str:
        if (
            not isinstance(flags, str)
            or any(flag not in ALLOWED_FLAGS for flag in flags)
            or len(set(flags)) != len(flags)
        ):
            raise BinfmtError(
                "BINFMT_FLAG_INVALID",
                "flags must be a unique subset of F, C and O",
            )
        return "".join(sorted(flags))

    @staticmethod
    def _as_bytes(value: object, *, field: str) -> bytes:
        if isinstance(value, bytes):
            return value
        if isinstance(value, (bytearray, memoryview)):
            return bytes(value)
        raise BinfmtRegistryGuard._invalid_entry(f"{field} must be bytes")

    @classmethod
    def _prepare_definition(
        cls,
        *,
        name: object,
        namespace: object,
        interpreter: object,
        magic: object,
        mask: object,
        extension: object,
        flags: object,
        offset: object,
    ) -> tuple[str, str, str, bytes | None, bytes | None, str | None, str, int]:
        valid_name = cls._validate_name(name, field="name")
        valid_namespace = cls._validate_namespace(namespace)
        valid_interpreter = cls._validate_interpreter(interpreter)
        valid_flags = cls._normalise_flags(flags)

        if type(offset) is not int or offset < 0:
            raise cls._invalid_entry("offset must be a non-negative integer")
        valid_offset = offset

        magic_bytes = None if magic is None else cls._as_bytes(magic, field="magic")
        mask_bytes = None if mask is None else cls._as_bytes(mask, field="mask")

        if magic_bytes is not None and extension is not None:
            raise cls._invalid_entry("magic and extension are mutually exclusive")
        if magic_bytes is None and extension is None:
            raise cls._invalid_entry("either magic or extension is required")

        if magic_bytes is not None:
            if mask_bytes is None:
                mask_bytes = b"\xff" * len(magic_bytes)
            elif len(mask_bytes) > len(magic_bytes):
                raise cls._invalid_entry("mask cannot be longer than magic")
            else:
                mask_bytes = mask_bytes.rjust(len(magic_bytes), b"\xff")
        else:
            if mask_bytes is not None:
                raise cls._invalid_entry("mask is only valid with magic")
            if not isinstance(extension, str) or not extension.startswith("."):
                raise cls._invalid_entry("extension must start with a dot")

        return (
            valid_name,
            valid_namespace,
            valid_interpreter,
            magic_bytes,
            mask_bytes,
            extension,
            valid_flags,
            valid_offset,
        )

    def register(self, name: str, *, interpreter: str, magic: bytes | None = None,
                 mask: bytes | None = None, extension: str | None = None,
                 flags: str = "", offset: int = 0,
                 namespace: str = DEFAULT_NAMESPACE) -> Entry:
        (
            valid_name,
            valid_namespace,
            valid_interpreter,
            magic_bytes,
            mask_bytes,
            valid_extension,
            valid_flags,
            valid_offset,
        ) = self._prepare_definition(
            name=name,
            namespace=namespace,
            interpreter=interpreter,
            magic=magic,
            mask=mask,
            extension=extension,
            flags=flags,
            offset=offset,
        )

        with self._lock:
            table = self._namespaces.get(valid_namespace)
            old_entries = () if table is None else tuple(table["entries"])
            previous = next((item for item in old_entries if item.name == valid_name), None)
            if previous is None and len(old_entries) >= self.max_entries:
                raise BinfmtError(
                    "BINFMT_CAPACITY_EXCEEDED",
                    f"namespace {valid_namespace!r} is at capacity",
                )

            index = 0 if table is None else table["next_index"]
            entry = Entry(
                index=index,
                name=valid_name,
                namespace=valid_namespace,
                interpreter=valid_interpreter,
                magic=magic_bytes,
                mask=mask_bytes,
                extension=valid_extension,
                flags=valid_flags,
                offset=valid_offset,
            )
            new_entries = [item for item in old_entries if item.name != valid_name]
            new_entries.append(entry)
            self._namespaces[valid_namespace] = {
                "next_index": index + 1,
                "entries": new_entries,
            }
            self._counters["registrations"] += 1
            if previous is not None:
                self._counters["replaced"] += 1
            return entry

    def unregister(self, name: str, *, namespace: str = DEFAULT_NAMESPACE) -> Entry:
        valid_name = self._validate_name(name, field="name")
        valid_namespace = self._validate_namespace(namespace)
        with self._lock:
            table = self._namespaces.get(valid_namespace)
            if table is None:
                raise BinfmtError("BINFMT_UNKNOWN_ENTRY", name)
            for position, entry in enumerate(table["entries"]):
                if entry.name == valid_name:
                    new_entries = list(table["entries"])
                    removed = new_entries.pop(position)
                    self._namespaces[valid_namespace] = {
                        "next_index": table["next_index"],
                        "entries": new_entries,
                    }
                    self._counters["unregistrations"] += 1
                    return removed
            raise BinfmtError("BINFMT_UNKNOWN_ENTRY", name)

    def get(self, name: str, *, namespace: str = DEFAULT_NAMESPACE) -> Entry:
        valid_name = self._validate_name(name, field="name")
        valid_namespace = self._validate_namespace(namespace)
        with self._lock:
            table = self._namespaces.get(valid_namespace)
            if table is not None:
                for entry in table["entries"]:
                    if entry.name == valid_name:
                        return entry
            raise BinfmtError("BINFMT_UNKNOWN_ENTRY", name)

    def entries(self, *, namespace: str = DEFAULT_NAMESPACE) -> tuple[Entry, ...]:
        valid_namespace = self._validate_namespace(namespace)
        with self._lock:
            table = self._namespaces.get(valid_namespace)
            return () if table is None else tuple(table["entries"])

    def namespaces(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(sorted(self._namespaces))

    def match_entry(self, path: str, header: bytes, *, namespace: str = DEFAULT_NAMESPACE,
              executable: bool = True) -> Match | None:
        valid_namespace = self._validate_namespace(namespace)
        if not isinstance(path, str):
            raise self._invalid_entry("path must be a string")
        if not isinstance(header, (bytes, bytearray, memoryview)):
            raise self._invalid_entry("header must be bytes")
        with self._lock:
            return self._match_locked(
                path,
                bytes(header),
                valid_namespace,
                executable=executable,
            )

    def _match_locked(
        self,
        path: str,
        header: bytes,
        namespace: str,
        *,
        executable: bool,
    ) -> Match | None:
        if not executable:
            self._counters["no_match"] += 1
            return None

        table = self._namespaces.get(namespace)
        if table is not None:
            for entry in table["entries"]:
                via = None
                if entry.magic is not None:
                    if self._magic_matches(entry, header):
                        via = "magic"
                elif path.endswith(entry.extension):
                    via = "extension"

                if via is not None:
                    argv = (
                        entry.interpreter,
                        "@fd" if "O" in entry.flags else path,
                    )
                    self._counters["matches"] += 1
                    return Match(entry=entry, via=via, argv=argv)

        self._counters["no_match"] += 1
        return None

    @staticmethod
    def _magic_matches(entry: Entry, header: bytes) -> bool:
        magic = entry.magic
        mask = entry.mask
        if magic is None or mask is None:
            return False
        window = header[entry.offset:entry.offset + len(magic)]
        if len(window) != len(magic):
            return False
        return all(
            (actual & mask_byte) == (expected & mask_byte)
            for actual, expected, mask_byte in zip(window, magic, mask)
        )

    def open_binary(self, path: str, header: bytes, *, namespace: str = DEFAULT_NAMESPACE,
                    executable: bool = True) -> OpenHandle:
        valid_namespace = self._validate_namespace(namespace)
        if not isinstance(path, str):
            raise self._invalid_entry("path must be a string")
        if not isinstance(header, (bytes, bytearray, memoryview)):
            raise self._invalid_entry("header must be bytes")

        with self._lock:
            if len(self._handles) >= self.max_entries:
                raise BinfmtError(
                    "BINFMT_CAPACITY_EXCEEDED",
                    "open handle limit reached",
                )

            match = self._match_locked(
                path,
                bytes(header),
                valid_namespace,
                executable=executable,
            )
            if match is None:
                raise BinfmtError("BINFMT_NO_MATCH", path)

            handle_id = self._next_handle
            self._next_handle += 1
            record = _HandleRecord(
                handle_id=handle_id,
                path=path,
                entry_name=match.entry.name,
                namespace=valid_namespace,
                interpreter=match.entry.interpreter,
                argv=match.argv,
                pinned="F" in match.entry.flags,
                entry_index=match.entry.index,
            )
            self._handles[handle_id] = record
            self._counters["handles"] += 1
            return record.public()

    def handle(self, handle_id: int) -> OpenHandle:
        if type(handle_id) is not int or handle_id <= 0:
            raise BinfmtError("BINFMT_UNKNOWN_HANDLE", handle_id)
        with self._lock:
            record = self._handles.get(handle_id)
            if record is None:
                raise BinfmtError("BINFMT_UNKNOWN_HANDLE", handle_id)
            if not record.pinned and not self._entry_is_current(record):
                raise BinfmtError("BINFMT_HANDLE_STALE", handle_id)
            return record.public()

    def _entry_is_current(self, record: _HandleRecord) -> bool:
        table = self._namespaces.get(record.namespace)
        if table is None:
            return False
        return any(
            entry.index == record.entry_index and entry.name == record.entry_name
            for entry in table["entries"]
        )

    def close_handle(self, handle_id: int) -> OpenHandle:
        if type(handle_id) is not int or handle_id <= 0:
            raise BinfmtError("BINFMT_UNKNOWN_HANDLE", handle_id)
        with self._lock:
            record = self._handles.pop(handle_id, None)
            if record is None:
                raise BinfmtError("BINFMT_UNKNOWN_HANDLE", handle_id)
            self._counters["closed"] += 1
            return record.public()

    def snapshot(self) -> dict:
        with self._lock:
            namespaces = {}
            for namespace in sorted(self._namespaces):
                table = self._namespaces[namespace]
                namespaces[namespace] = {
                    "next_index": table["next_index"],
                    "entries": [
                        {
                            "index": entry.index,
                            "name": entry.name,
                            "namespace": entry.namespace,
                            "interpreter": entry.interpreter,
                            "magic": None if entry.magic is None else entry.magic.hex(),
                            "mask": None if entry.mask is None else entry.mask.hex(),
                            "extension": entry.extension,
                            "flags": entry.flags,
                            "offset": entry.offset,
                        }
                        for entry in table["entries"]
                    ],
                }

            handles = {
                handle_id: {
                    "handle_id": record.handle_id,
                    "path": record.path,
                    "entry_name": record.entry_name,
                    "namespace": record.namespace,
                    "interpreter": record.interpreter,
                    "argv": list(record.argv),
                    "pinned": record.pinned,
                    "entry_index": record.entry_index,
                }
                for handle_id, record in sorted(self._handles.items())
            }
            return {
                "version": SNAPSHOT_VERSION,
                "namespaces": namespaces,
                "handles": handles,
                "stats": dict(self._counters),
            }

    def restore(self, state: dict) -> None:
        try:
            namespaces, handles, next_handle, counters = self._decode_snapshot(state)
        except BinfmtError as exc:
            if exc.code in {"BINFMT_SNAPSHOT_INVALID", "BINFMT_CAPACITY_EXCEEDED"}:
                raise
            raise BinfmtError("BINFMT_SNAPSHOT_INVALID", exc.detail) from exc
        except (KeyError, TypeError, ValueError) as exc:
            raise BinfmtError("BINFMT_SNAPSHOT_INVALID", str(exc)) from exc

        with self._lock:
            self._namespaces = namespaces
            self._handles = handles
            self._next_handle = next_handle
            self._counters = counters

    def stats(self) -> dict:
        with self._lock:
            return dict(self._counters)

    @staticmethod
    def _snapshot_invalid(detail: object) -> BinfmtError:
        return BinfmtError("BINFMT_SNAPSHOT_INVALID", detail)

    @classmethod
    def _decode_hex(cls, value: object, *, field: str) -> bytes | None:
        if value is None:
            return None
        if not isinstance(value, str) or _HEX_RE.fullmatch(value) is None:
            raise cls._snapshot_invalid(f"{field} must be an even-length hex string")
        return bytes.fromhex(value)

    def _decode_snapshot(
        self,
        state: object,
    ) -> tuple[dict[str, dict], dict[int, _HandleRecord], int, dict[str, int]]:
        if not isinstance(state, dict):
            raise self._snapshot_invalid("snapshot must be a dict")
        for required in ("version", "namespaces", "handles", "stats"):
            if required not in state:
                raise self._snapshot_invalid(f"missing snapshot field {required!r}")

        if type(state["version"]) is not int or state["version"] != SNAPSHOT_VERSION:
            raise self._snapshot_invalid("unsupported snapshot version")

        raw_stats = state["stats"]
        if not isinstance(raw_stats, dict):
            raise self._snapshot_invalid("stats must be a dict")
        counters = {}
        for key in _STAT_KEYS:
            if key not in raw_stats:
                raise self._snapshot_invalid(f"missing stats field {key!r}")
            value = raw_stats[key]
            if type(value) is not int or value < 0:
                raise self._snapshot_invalid(f"stats field {key!r} must be non-negative")
            counters[key] = value

        raw_namespaces = state["namespaces"]
        if not isinstance(raw_namespaces, dict):
            raise self._snapshot_invalid("namespaces must be a dict")

        namespaces: dict[str, dict] = {}
        for raw_namespace, raw_table in raw_namespaces.items():
            try:
                namespace = self._validate_namespace(raw_namespace)
            except BinfmtError as exc:
                raise self._snapshot_invalid(exc.detail) from exc
            if not isinstance(raw_table, dict):
                raise self._snapshot_invalid("namespace table must be a dict")
            if "next_index" not in raw_table or "entries" not in raw_table:
                raise self._snapshot_invalid("namespace table fields are incomplete")

            next_index = raw_table["next_index"]
            if type(next_index) is not int or next_index < 0:
                raise self._snapshot_invalid("next_index must be a non-negative integer")
            raw_entries = raw_table["entries"]
            if not isinstance(raw_entries, list):
                raise self._snapshot_invalid("entries must be a list")
            if len(raw_entries) > self.max_entries:
                raise BinfmtError(
                    "BINFMT_CAPACITY_EXCEEDED",
                    f"namespace {namespace!r} exceeds capacity",
                )

            entries = []
            names = set()
            last_index = -1
            for raw_entry in raw_entries:
                entry = self._decode_entry(raw_entry, namespace)
                if entry.name in names:
                    raise self._snapshot_invalid("duplicate entry name in snapshot")
                if entry.index <= last_index or entry.index >= next_index:
                    raise self._snapshot_invalid("invalid entry index ordering")
                names.add(entry.name)
                last_index = entry.index
                entries.append(entry)
            namespaces[namespace] = {
                "next_index": next_index,
                "entries": entries,
            }

        raw_handles = state["handles"]
        if not isinstance(raw_handles, dict):
            raise self._snapshot_invalid("handles must be a dict")
        if len(raw_handles) > self.max_entries:
            raise BinfmtError(
                "BINFMT_CAPACITY_EXCEEDED",
                "snapshot exceeds open handle capacity",
            )

        handles: dict[int, _HandleRecord] = {}
        for raw_handle_id, raw_handle in raw_handles.items():
            handle_id = self._decode_handle_id(raw_handle_id)
            if handle_id in handles:
                raise self._snapshot_invalid("duplicate handle id in snapshot")
            handles[handle_id] = self._decode_handle(raw_handle, handle_id)

        next_handle = max(
            counters["handles"],
            max(handles, default=0),
        ) + 1
        return namespaces, handles, next_handle, counters

    def _decode_entry(self, raw_entry: object, namespace: str) -> Entry:
        if not isinstance(raw_entry, dict):
            raise self._snapshot_invalid("entry must be a dict")
        required = (
            "index",
            "name",
            "namespace",
            "interpreter",
            "magic",
            "mask",
            "extension",
            "flags",
            "offset",
        )
        if any(key not in raw_entry for key in required):
            raise self._snapshot_invalid("entry fields are incomplete")

        index = raw_entry["index"]
        if type(index) is not int or index < 0:
            raise self._snapshot_invalid("entry index must be a non-negative integer")

        if raw_entry["namespace"] != namespace:
            raise self._snapshot_invalid("entry namespace does not match its table")

        magic = self._decode_hex(raw_entry["magic"], field="magic")
        mask = self._decode_hex(raw_entry["mask"], field="mask")
        try:
            (
                valid_name,
                valid_namespace,
                valid_interpreter,
                magic,
                mask,
                extension,
                flags,
                offset,
            ) = self._prepare_definition(
                name=raw_entry["name"],
                namespace=raw_entry["namespace"],
                interpreter=raw_entry["interpreter"],
                magic=magic,
                mask=mask,
                extension=raw_entry["extension"],
                flags=raw_entry["flags"],
                offset=raw_entry["offset"],
            )
        except BinfmtError as exc:
            raise self._snapshot_invalid(exc.detail) from exc

        return Entry(
            index=index,
            name=valid_name,
            namespace=valid_namespace,
            interpreter=valid_interpreter,
            magic=magic,
            mask=mask,
            extension=extension,
            flags=flags,
            offset=offset,
        )

    @staticmethod
    def _decode_handle_id(raw_handle_id: object) -> int:
        if type(raw_handle_id) is int and raw_handle_id > 0:
            return raw_handle_id
        if (
            isinstance(raw_handle_id, str)
            and raw_handle_id.isascii()
            and raw_handle_id.isdigit()
        ):
            handle_id = int(raw_handle_id)
            if handle_id > 0:
                return handle_id
        raise BinfmtRegistryGuard._snapshot_invalid(
            "handle ids must be positive integers",
        )

    def _decode_handle(self, raw_handle: object, handle_id: int) -> _HandleRecord:
        if not isinstance(raw_handle, dict):
            raise self._snapshot_invalid("handle must be a dict")
        required = (
            "handle_id",
            "path",
            "entry_name",
            "namespace",
            "interpreter",
            "argv",
            "pinned",
            "entry_index",
        )
        if any(key not in raw_handle for key in required):
            raise self._snapshot_invalid("handle fields are incomplete")
        if raw_handle["handle_id"] != handle_id:
            raise self._snapshot_invalid("handle id does not match its key")

        path = raw_handle["path"]
        if not isinstance(path, str):
            raise self._snapshot_invalid("handle path must be a string")
        try:
            entry_name = self._validate_name(raw_handle["entry_name"], field="entry_name")
            namespace = self._validate_namespace(raw_handle["namespace"])
        except BinfmtError as exc:
            raise self._snapshot_invalid(exc.detail) from exc
        try:
            interpreter = self._validate_interpreter(raw_handle["interpreter"])
        except BinfmtError as exc:
            raise self._snapshot_invalid(exc.detail) from exc

        raw_argv = raw_handle["argv"]
        if not isinstance(raw_argv, (list, tuple)) or not all(
            isinstance(argument, str) for argument in raw_argv
        ):
            raise self._snapshot_invalid("handle argv must be a sequence of strings")
        argv = tuple(raw_argv)
        if not argv or argv[0] != interpreter:
            raise self._snapshot_invalid("handle argv must begin with its interpreter")

        pinned = raw_handle["pinned"]
        if type(pinned) is not bool:
            raise self._snapshot_invalid("handle pinned flag must be a boolean")
        entry_index = raw_handle["entry_index"]
        if type(entry_index) is not int or entry_index < 0:
            raise self._snapshot_invalid("handle entry_index must be non-negative")

        return _HandleRecord(
            handle_id=handle_id,
            path=path,
            entry_name=entry_name,
            namespace=namespace,
            interpreter=interpreter,
            argv=argv,
            pinned=pinned,
            entry_index=entry_index,
        )
