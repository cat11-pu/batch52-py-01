"""ROP gadget index: ret-terminated windows, signature normalization, bad bytes."""

from __future__ import annotations

import re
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


_RET_MNEMONICS = frozenset({"ret", "retq", "retn"})
_SNAPSHOT_KEYS = frozenset({"version", "entries", "stats"})
_STATS_KEYS = frozenset(
    {"entries", "repeats", "overflow", "incomplete", "sections"}
)

_REGISTER_TOKEN = (
    r"(?:"
    r"r(?:1[0-5]|[89])(?:d|w|b)?"
    r"|r(?:[abcd]x|[sb]p|[sd]i|ip)"
    r"|e(?:[abcd]x|[sb]p|[sd]i|ip)"
    r"|(?:[abcd]x|[sb]p|[sd]i|ip)"
    r"|(?:[abcd][lh]|[sd]il|[sb]pl)"
    r"|xmm(?:3[01]|[12]\d|\d)"
    r"|ymm(?:3[01]|[12]\d|\d)"
    r"|zmm(?:3[01]|[12]\d|\d)"
    r"|mm[0-7]"
    r"|k[0-7]"
    r"|st(?:\([0-7]\)|[0-7])?"
    r"|(?:cs|ds|es|fs|gs|ss)"
    r"|(?:cr|dr)[0-8]"
    r"|tr[0-7]"
    r"|mxcsr|eflags|rflags"
    r")"
)
_REGISTER_RE = re.compile(
    rf"(?<![A-Za-z0-9_]){_REGISTER_TOKEN}(?![A-Za-z0-9_])", re.IGNORECASE
)
_REGISTER_FULL_RE = re.compile(rf"^{_REGISTER_TOKEN}$", re.IGNORECASE)

_IMMEDIATE_TOKEN = (
    r"[-+]?(?:0[xX][0-9a-fA-F]+|0[bB][01]+|0[oO][0-7]+|\d+)"
)
_IMMEDIATE_RE = re.compile(
    rf"(?<![A-Za-z0-9_]){_IMMEDIATE_TOKEN}(?![A-Za-z0-9_])"
)
_IMMEDIATE_FULL_RE = re.compile(rf"^{_IMMEDIATE_TOKEN}$")

_READ_ONLY_MEMORY_OPS = frozenset(
    {
        "bt", "cmp", "test", "prefetch", "prefetchnta", "prefetcht0",
        "prefetcht1", "prefetcht2", "clflush", "clflushopt", "clwb",
    }
)
_WRITE_MEMORY_OPS = frozenset({"mov", "movabs", "movbe"})
_READ_MODIFY_WRITE_OPS = frozenset(
    {
        "adc", "add", "and", "bts", "btr", "btc", "cmpxchg", "dec",
        "inc", "neg", "not", "or", "rcl", "rcr", "rol", "ror", "sal",
        "sar", "sbb", "shl", "shr", "sub", "xadd", "xor",
    }
)
_BRANCH_MEMORY_OPS = frozenset({"call", "jmp"})
_STRING_READ_OPS = frozenset(
    {"lods", "lodsb", "lodsw", "lodsd", "lodsq", "scas", "scasb",
     "scasw", "scasd", "scasq", "cmps", "cmpsb", "cmpsw", "cmpsd",
     "cmpsq"}
)
_STRING_WRITE_OPS = frozenset(
    {"stos", "stosb", "stosw", "stosd", "stosq", "movs", "movsb",
     "movsw", "movsd", "movsq"}
)
_SUFFIXABLE_MNEMONICS = (
    _READ_ONLY_MEMORY_OPS
    | _WRITE_MEMORY_OPS
    | _READ_MODIFY_WRITE_OPS
    | _BRANCH_MEMORY_OPS
    | _STRING_READ_OPS
    | _STRING_WRITE_OPS
    | frozenset({"lea", "pop", "push"})
)


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _normalize_operand(operand: str) -> str:
    text = operand.strip().lower()
    if not text:
        return ""
    if _REGISTER_FULL_RE.fullmatch(text):
        return "R"
    if _IMMEDIATE_FULL_RE.fullmatch(text):
        return "IMM"

    text = _REGISTER_RE.sub("R", text)
    text = _IMMEDIATE_RE.sub("IMM", text)
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(r"\s*([\[\],+*\-])\s*", r"\1", text)
    return text


def _byte_value_mask(data: bytes) -> int:
    mask = 0
    for value in data:
        mask |= 1 << value
    return mask


def _address_mask(addr: int) -> int:
    width = max(8, (addr.bit_length() + 7) // 8)
    return _byte_value_mask(addr.to_bytes(width, "little"))


def _gadget_length(insns: tuple[Insn, ...]) -> int:
    encoded = sum(len(item.encoding) for item in insns)
    return encoded if encoded else len(insns)


def _is_register_operand(operand: str) -> bool:
    return bool(_REGISTER_FULL_RE.fullmatch(operand.strip().lower()))


def _has_memory_operand(operand: str) -> bool:
    text = operand.strip()
    return "[" in text and "]" in text


def _mnemonic_family(mnemonic: str) -> str:
    words = mnemonic.strip().lower().split()
    family = words[-1] if words else ""
    if family in _RET_MNEMONICS:
        return family
    if len(family) > 2 and family[-1] in "bwlq":
        base = family[:-1]
        if base in _SUFFIXABLE_MNEMONICS:
            return base
    return family


def _memory_effects(mnemonic: str, operands: tuple[str, ...]) -> set[str]:
    family = _mnemonic_family(mnemonic)
    memory_positions = [
        index for index, operand in enumerate(operands)
        if _has_memory_operand(operand)
    ]
    effects: set[str] = set()

    if family == "lea":
        return effects

    if family in _STRING_READ_OPS:
        effects.add("read:mem")
    if family in _STRING_WRITE_OPS:
        effects.add("write:mem")

    if not memory_positions:
        return effects

    if family == "push" or family in _BRANCH_MEMORY_OPS:
        effects.add("read:mem")
        return effects

    if family == "pop":
        effects.add("write:mem")
        return effects

    if family == "xchg":
        effects.update({"read:mem", "write:mem"})
        return effects

    if family in _READ_ONLY_MEMORY_OPS:
        effects.add("read:mem")
        return effects

    if family in _WRITE_MEMORY_OPS:
        if 0 in memory_positions:
            effects.add("write:mem")
        if any(index != 0 for index in memory_positions):
            effects.add("read:mem")
        return effects

    if family in _READ_MODIFY_WRITE_OPS:
        effects.update({"read:mem", "write:mem"})
        return effects

    effects.add("read:mem")
    return effects


def _effects_of(insns: tuple[Insn, ...]) -> frozenset[str]:
    effects: set[str] = set()
    for item in insns:
        mnemonic = _mnemonic_family(item.mnemonic)
        operands = tuple(operand.strip().lower() for operand in item.operands)

        if mnemonic in _RET_MNEMONICS:
            effects.add("ret")

        if mnemonic == "pop" and operands:
            if _is_register_operand(operands[0]):
                effects.add(f"pop:{operands[0]}")

        if mnemonic == "xor" and len(operands) >= 2:
            if (_is_register_operand(operands[0])
                    and operands[0] == operands[1]):
                effects.add(f"zero:{operands[0]}")

        if mnemonic == "syscall":
            effects.add("syscall")

        effects.update(_memory_effects(item.mnemonic, operands))
    return frozenset(effects)


def _coerce_effects(value) -> frozenset[str]:
    if value is None:
        return frozenset()
    if isinstance(value, str):
        return frozenset({value})
    try:
        return frozenset(str(item) for item in value)
    except TypeError as exc:
        raise RopIndexError("ROP_INVALID_EFFECTS", value) from exc


def _forbidden_mask(value) -> int:
    if value is None:
        return 0
    if isinstance(value, int) and not isinstance(value, bool):
        values = (value,)
    elif isinstance(value, str):
        values = (ord(char) for char in value)
    elif isinstance(value, (bytes, bytearray, memoryview)):
        values = bytes(value)
    else:
        try:
            values = tuple(value)
        except TypeError as exc:
            raise RopIndexError("ROP_INVALID_FORBIDDEN", value) from exc

    mask = 0
    for item in values:
        if not _is_int(item) or not 0 <= item <= 0xFF:
            raise RopIndexError("ROP_INVALID_FORBIDDEN", item)
        mask |= 1 << item
    return mask


class RopGadgetIndexer:
    """Index ret-terminated instruction windows for later gadget queries."""

    def __init__(self, *, max_entries: int = 4096,
                 max_insns_per_section: int = 1000000,
                 max_gadget_len: int = 4, page_size: int = 1024) -> None:
        if (not _is_int(max_entries) or max_entries < 0
                or not _is_int(max_insns_per_section)
                or max_insns_per_section < 0
                or not _is_int(max_gadget_len) or max_gadget_len < 0
                or not _is_int(page_size) or page_size <= 0):
            raise RopIndexError("ROP_INVALID_CONFIG")
        self.max_entries = max_entries
        self.max_insns_per_section = max_insns_per_section
        self.max_gadget_len = max_gadget_len
        self.page_size = page_size
        self._lock = threading.RLock()
        self._entries: dict[str, GadgetEntry] = {}
        self._coverage: dict[tuple[int, int], int] = {}
        self._repeats = 0
        self._overflow = 0
        self._sections = 0
        self._incomplete = False

    def index_section(self, insns, base: int = 0) -> int:
        if not _is_int(base) or base < 0:
            raise RopIndexError("ROP_INSN_INVALID", base)

        try:
            materialized = tuple(insns)
        except TypeError as exc:
            raise RopIndexError("ROP_INSN_INVALID", insns) from exc

        if len(materialized) > self.max_insns_per_section:
            raise RopIndexError(
                "ROP_SECTION_TOO_LARGE",
                {
                    "instructions": len(materialized),
                    "limit": self.max_insns_per_section,
                },
            )

        prepared = tuple(self._validate_insn(item) for item in materialized)
        windows: list[tuple[Insn, ...]] = []
        previous_ret = -1
        for end, item in enumerate(prepared):
            if _mnemonic_family(item.mnemonic) not in _RET_MNEMONICS:
                continue
            earliest = max(
                0,
                previous_ret + 1,
                end - self.max_gadget_len + 1,
            )
            for start in range(earliest, end + 1):
                windows.append(prepared[start:end + 1])
            previous_ret = end

        added = 0
        with self._lock:
            for window in windows:
                key = self._normalize_insns(window)
                effects = _effects_of(window)
                addr = window[0].addr
                mask = _address_mask(addr)
                for instruction in window:
                    mask |= _byte_value_mask(instruction.encoding)
                length = _gadget_length(window)

                existing = self._entries.get(key)
                if existing is not None:
                    self._repeats += 1
                    if addr < existing.addr:
                        canonical_addr = addr
                        canonical_length = length
                    else:
                        canonical_addr = existing.addr
                        canonical_length = existing.length
                    self._entries[key] = GadgetEntry(
                        key=key,
                        addr=canonical_addr,
                        count=existing.count + 1,
                        effects=existing.effects | effects,
                        bad_mask=existing.bad_mask | mask,
                        length=canonical_length,
                    )
                    self._add_coverage(addr, length, mask)
                    continue

                if len(self._entries) >= self.max_entries:
                    self._overflow += 1
                    self._incomplete = True
                    continue

                self._entries[key] = GadgetEntry(
                    key=key,
                    addr=addr,
                    count=1,
                    effects=effects,
                    bad_mask=mask,
                    length=length,
                )
                self._add_coverage(addr, length, mask)
                added += 1

            self._sections += 1
        return added

    def normalize(self, insns) -> str:
        prepared = self._prepare_public_insns(insns)
        return self._normalize_insns(prepared)

    def effects_of(self, insns) -> frozenset[str]:
        prepared = self._prepare_public_insns(insns)
        return _effects_of(prepared)

    def bad_bytes(self, addr: int, length: int) -> int:
        if (not _is_int(addr) or addr < 0
                or not _is_int(length) or length < 0):
            raise RopIndexError(
                "ROP_RANGE_UNKNOWN", {"addr": addr, "length": length}
            )

        end = addr + length
        with self._lock:
            covering = [
                (size, start, mask)
                for (start, size), mask in self._coverage.items()
                if start <= addr and end <= start + size
            ]
        if not covering:
            raise RopIndexError(
                "ROP_RANGE_UNKNOWN", {"addr": addr, "length": length}
            )
        return min(covering)[2]

    def query(self, effects=None, forbidden=None) -> tuple[GadgetEntry, ...]:
        required = _coerce_effects(effects)
        forbidden_mask = _forbidden_mask(forbidden)
        with self._lock:
            entries = self._sorted_entries_locked()
            return tuple(
                entry for entry in entries
                if required <= entry.effects
                and not (entry.bad_mask & forbidden_mask)
            )

    def page(self, index: int) -> tuple[GadgetEntry, ...]:
        if not _is_int(index) or index < 0:
            raise RopIndexError("ROP_PAGE_OUT_OF_RANGE", index)
        with self._lock:
            entries = self._sorted_entries_locked()
            page_count = (
                (len(entries) + self.page_size - 1) // self.page_size
            )
            if index >= page_count:
                raise RopIndexError(
                    "ROP_PAGE_OUT_OF_RANGE",
                    {"index": index, "pages": page_count},
                )
            start = index * self.page_size
            return tuple(entries[start:start + self.page_size])

    def pages(self) -> int:
        with self._lock:
            return (len(self._entries) + self.page_size - 1) // self.page_size

    def stats(self) -> dict:
        with self._lock:
            return self._stats_locked()

    def snapshot(self) -> dict:
        with self._lock:
            entries = [
                {
                    "key": entry.key,
                    "addr": entry.addr,
                    "count": entry.count,
                    "effects": sorted(entry.effects),
                    "bad_mask": entry.bad_mask,
                    "length": entry.length,
                }
                for entry in self._sorted_entries_locked()
            ]
            return {
                "version": 1,
                "entries": entries,
                "stats": self._stats_locked(),
            }

    def restore(self, state: dict) -> None:
        try:
            entries, stats = self._validate_snapshot(state)
        except (TypeError, ValueError, KeyError, OverflowError) as exc:
            if isinstance(exc, RopIndexError):
                raise
            raise RopIndexError("ROP_SNAPSHOT_INVALID", state) from exc

        coverage = {
            (entry.addr, entry.length): entry.bad_mask
            for entry in entries.values()
        }
        with self._lock:
            self._entries = entries
            self._coverage = coverage
            self._repeats = stats["repeats"]
            self._overflow = stats["overflow"]
            self._sections = stats["sections"]
            self._incomplete = stats["incomplete"]

    def _validate_insn(self, item: object) -> Insn:
        if not isinstance(item, Insn):
            raise RopIndexError("ROP_INSN_INVALID", item)
        if not _is_int(item.addr) or item.addr < 0:
            raise RopIndexError("ROP_INSN_INVALID", item)
        if not isinstance(item.mnemonic, str) or not item.mnemonic.strip():
            raise RopIndexError("ROP_INSN_INVALID", item)

        raw_operands = item.operands
        if isinstance(raw_operands, str):
            raise RopIndexError("ROP_INSN_INVALID", item)
        try:
            operands = tuple(raw_operands)
        except TypeError as exc:
            raise RopIndexError("ROP_INSN_INVALID", item) from exc
        if any(not isinstance(operand, str) for operand in operands):
            raise RopIndexError("ROP_INSN_INVALID", item)

        encoding = item.encoding
        if encoding is None:
            encoding = b""
        if not isinstance(encoding, (bytes, bytearray, memoryview)):
            raise RopIndexError("ROP_INSN_INVALID", item)
        return Insn(
            addr=item.addr,
            mnemonic=item.mnemonic,
            operands=operands,
            encoding=bytes(encoding),
        )

    def _prepare_public_insns(self, insns) -> tuple[Insn, ...]:
        try:
            materialized = tuple(insns)
        except TypeError as exc:
            raise RopIndexError("ROP_INSN_INVALID", insns) from exc
        return tuple(self._validate_insn(item) for item in materialized)

    def _normalize_insns(self, insns: tuple[Insn, ...]) -> str:
        parts = []
        for item in insns:
            mnemonic = item.mnemonic.strip().lower()
            operands = ", ".join(
                normalized for operand in item.operands
                if (normalized := _normalize_operand(operand))
            )
            parts.append(f"{mnemonic} {operands}".strip())
        return " ; ".join(parts)

    def _add_coverage(self, addr: int, length: int, mask: int) -> None:
        range_key = (addr, length)
        self._coverage[range_key] = self._coverage.get(range_key, 0) | mask

    def _sorted_entries_locked(self) -> list[GadgetEntry]:
        return sorted(
            self._entries.values(),
            key=lambda entry: (entry.addr, entry.key),
        )

    def _stats_locked(self) -> dict:
        return {
            "entries": len(self._entries),
            "repeats": self._repeats,
            "overflow": self._overflow,
            "incomplete": self._incomplete,
            "sections": self._sections,
        }

    def _validate_snapshot(
        self, state: object,
    ) -> tuple[dict[str, GadgetEntry], dict]:
        if not isinstance(state, dict) or set(state) != _SNAPSHOT_KEYS:
            raise RopIndexError("ROP_SNAPSHOT_INVALID", state)
        if state["version"] != 1 or isinstance(state["version"], bool):
            raise RopIndexError("ROP_SNAPSHOT_INVALID", state)

        raw_entries = state["entries"]
        raw_stats = state["stats"]
        if not isinstance(raw_entries, (list, tuple)):
            raise RopIndexError("ROP_SNAPSHOT_INVALID", state)
        if not isinstance(raw_stats, dict) or set(raw_stats) != _STATS_KEYS:
            raise RopIndexError("ROP_SNAPSHOT_INVALID", state)

        if (not _is_int(raw_stats["entries"])
                or raw_stats["entries"] < 0
                or not _is_int(raw_stats["repeats"])
                or raw_stats["repeats"] < 0
                or not _is_int(raw_stats["overflow"])
                or raw_stats["overflow"] < 0
                or not isinstance(raw_stats["incomplete"], bool)
                or not _is_int(raw_stats["sections"])
                or raw_stats["sections"] < 0):
            raise RopIndexError("ROP_SNAPSHOT_INVALID", state)
        if raw_stats["entries"] != len(raw_entries):
            raise RopIndexError("ROP_SNAPSHOT_INVALID", state)
        if raw_stats["incomplete"] != (raw_stats["overflow"] > 0):
            raise RopIndexError("ROP_SNAPSHOT_INVALID", state)
        if len(raw_entries) > self.max_entries:
            raise RopIndexError("ROP_SNAPSHOT_INVALID", state)

        entries: dict[str, GadgetEntry] = {}
        entry_keys = frozenset(
            {"key", "addr", "count", "effects", "bad_mask", "length"}
        )
        for raw in raw_entries:
            if not isinstance(raw, dict) or set(raw) != entry_keys:
                raise RopIndexError("ROP_SNAPSHOT_INVALID", state)
            key = raw["key"]
            addr = raw["addr"]
            count = raw["count"]
            effects = raw["effects"]
            bad_mask = raw["bad_mask"]
            length = raw["length"]
            if not isinstance(key, str) or not key:
                raise RopIndexError("ROP_SNAPSHOT_INVALID", state)
            if not _is_int(addr) or addr < 0:
                raise RopIndexError("ROP_SNAPSHOT_INVALID", state)
            if not _is_int(count) or count <= 0:
                raise RopIndexError("ROP_SNAPSHOT_INVALID", state)
            if not _is_int(bad_mask) or bad_mask < 0:
                raise RopIndexError("ROP_SNAPSHOT_INVALID", state)
            if not _is_int(length) or length < 0:
                raise RopIndexError("ROP_SNAPSHOT_INVALID", state)
            if isinstance(effects, str) or not isinstance(
                effects, (list, tuple, set, frozenset)
            ):
                raise RopIndexError("ROP_SNAPSHOT_INVALID", state)
            if any(not isinstance(effect, str) for effect in effects):
                raise RopIndexError("ROP_SNAPSHOT_INVALID", state)
            if key in entries:
                raise RopIndexError("ROP_SNAPSHOT_INVALID", state)
            entries[key] = GadgetEntry(
                key=key,
                addr=addr,
                count=count,
                effects=frozenset(effects),
                bad_mask=bad_mask,
                length=length,
            )

        stats = {
            "entries": raw_stats["entries"],
            "repeats": raw_stats["repeats"],
            "overflow": raw_stats["overflow"],
            "incomplete": raw_stats["incomplete"],
            "sections": raw_stats["sections"],
        }
        return entries, stats
