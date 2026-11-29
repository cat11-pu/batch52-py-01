"""One-shot boot entry selection, failure fallback and parameter admission."""

from __future__ import annotations

import json
import os
import tempfile
import threading
from dataclasses import dataclass
from typing import Any


_SNAPSHOT_VERSION = 1
_UNSET = object()
_SOURCES = frozenset({"one_shot", "default", "fallback"})
_OUTCOMES = frozenset({"pending", "success", "failure"})
_ENTRY_WAIT_SECONDS = 0.25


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
        self.env_path = os.fspath(env_path) if env_path is not None else None
        self._lock = threading.RLock()
        self._condition = threading.Condition(self._lock)
        self._entries: dict[int, BootEntry] = {}
        self._next_entry: int | None = None
        self._failures = 0
        self._history: list[dict[str, Any]] = []
        self._stats = {"boots": 0, "successes": 0, "fallback_boots": 0}
        if self.env_path is not None and os.path.exists(self.env_path):
            self._load_environment()

    @staticmethod
    def _invalid_index(index: object) -> BootEntryError:
        return BootEntryError(
            "BOOT_ENTRY_INVALID",
            {"index": index, "reason": "index must be a non-negative integer"},
        )

    @classmethod
    def _check_index(cls, index: object) -> None:
        if type(index) is not int or index < 0:
            raise cls._invalid_index(index)

    @staticmethod
    def _check_title(title: object) -> str:
        if not isinstance(title, str) or not title.strip():
            raise BootEntryError(
                "BOOT_ENTRY_INVALID",
                {"title": title, "reason": "title must be a non-blank string"},
            )
        return title

    @staticmethod
    def _normalize_params(params: object) -> tuple[str, ...]:
        if isinstance(params, (str, bytes)) or params is None:
            raise BootEntryError(
                "BOOT_PARAM_INVALID",
                {"params": params, "reason": "params must be an iterable of strings"},
            )
        try:
            items = tuple(params)  # type: ignore[arg-type]
        except TypeError as exc:
            raise BootEntryError(
                "BOOT_PARAM_INVALID",
                {"params": params, "reason": "params must be iterable"},
            ) from exc
        for item in items:
            if not isinstance(item, str) or not item.strip():
                raise BootEntryError(
                    "BOOT_PARAM_INVALID",
                    {"param": item, "reason": "parameter must be a non-blank string"},
                )
        return items

    def _param_allowed(self, param: str) -> bool:
        for allowed in self.param_whitelist:
            if not isinstance(allowed, str) or not allowed:
                continue
            if allowed.endswith("="):
                if param.startswith(allowed):
                    return True
            elif param == allowed:
                return True
        return False

    def _admit_params(self, params: object) -> tuple[str, ...]:
        items = self._normalize_params(params)
        for item in items:
            if not self._param_allowed(item):
                raise BootEntryError(
                    "BOOT_PARAM_NOT_ALLOWED",
                    {"param": item},
                )
        return items

    def _serialized_stats(self, entries: dict[int, BootEntry],
                          stats: dict[str, int]) -> dict[str, int]:
        return {
            "entries": len(entries),
            "boots": stats["boots"],
            "successes": stats["successes"],
            "fallback_boots": stats["fallback_boots"],
        }

    @staticmethod
    def _entry_payload(entry: BootEntry) -> dict[str, Any]:
        return {
            "index": entry.index,
            "title": entry.title,
            "params": list(entry.params),
        }

    def _environment_payload(self, entries: dict[int, BootEntry],
                             next_entry: int | None, failures: int,
                             history: list[dict[str, Any]],
                             stats: dict[str, int]) -> dict[str, Any]:
        return {
            "version": _SNAPSHOT_VERSION,
            "entries": [
                self._entry_payload(entries[index])
                for index in sorted(entries)
            ],
            "next_entry": next_entry,
            "failures": failures,
            "history": [dict(row) for row in history],
            "stats": self._serialized_stats(entries, stats),
        }

    def _write_environment(self, entries: dict[int, BootEntry],
                           next_entry: int | None, failures: int,
                           history: list[dict[str, Any]],
                           stats: dict[str, int]) -> None:
        if self.env_path is None:
            return

        payload = self._environment_payload(
            entries, next_entry, failures, history, stats
        )
        encoded = json.dumps(
            payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        )
        absolute_path = os.path.abspath(self.env_path)
        directory = os.path.dirname(absolute_path) or os.curdir
        basename = os.path.basename(absolute_path)

        temp_path: str | None = None
        try:
            fd, temp_path = tempfile.mkstemp(
                prefix=f".{basename}.", suffix=".tmp", dir=directory
            )
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                stream.write(encoded)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp_path, absolute_path)
            temp_path = None

            try:
                dir_fd = os.open(directory, os.O_RDONLY)
                try:
                    os.fsync(dir_fd)
                finally:
                    os.close(dir_fd)
            except OSError:
                pass
        except Exception as exc:
            if temp_path is not None:
                try:
                    os.unlink(temp_path)
                except OSError:
                    pass
            raise BootEntryError("BOOT_ENV_WRITE_FAILED", str(exc)) from exc

    def _commit(self, *, entries: object = _UNSET,
                next_entry: object = _UNSET, failures: object = _UNSET,
                history: object = _UNSET, stats: object = _UNSET) -> None:
        new_entries = self._entries if entries is _UNSET else entries
        new_next_entry = (
            self._next_entry if next_entry is _UNSET else next_entry
        )
        new_failures = self._failures if failures is _UNSET else failures
        new_history = self._history if history is _UNSET else history
        new_stats = self._stats if stats is _UNSET else stats

        self._write_environment(
            new_entries, new_next_entry, new_failures, new_history, new_stats
        )
        self._entries = new_entries  # type: ignore[assignment]
        self._next_entry = new_next_entry  # type: ignore[assignment]
        self._failures = new_failures  # type: ignore[assignment]
        self._history = new_history  # type: ignore[assignment]
        self._stats = new_stats  # type: ignore[assignment]

    @staticmethod
    def _snapshot_invalid(detail: object) -> BootEntryError:
        return BootEntryError("BOOT_SNAPSHOT_INVALID", detail)

    @classmethod
    def _parse_history(cls, raw_history: object) -> list[dict[str, Any]]:
        if not isinstance(raw_history, (list, tuple)):
            raise cls._snapshot_invalid("history must be a list")
        history: list[dict[str, Any]] = []
        seen_pending = False
        for position, raw_row in enumerate(raw_history):
            if not isinstance(raw_row, dict):
                raise cls._snapshot_invalid("history row must be an object")
            if not {"index", "source", "outcome"}.issubset(raw_row):
                raise cls._snapshot_invalid("history row is missing keys")
            index = raw_row["index"]
            source = raw_row["source"]
            outcome = raw_row["outcome"]
            cls._check_index(index)
            if source not in _SOURCES or outcome not in _OUTCOMES:
                raise cls._snapshot_invalid("history row has invalid values")
            if outcome == "pending":
                if seen_pending or position != len(raw_history) - 1:
                    raise cls._snapshot_invalid("only the latest boot may be pending")
                seen_pending = True
            history.append({
                "index": index,
                "source": source,
                "outcome": outcome,
            })
        return history

    @staticmethod
    def _derived_stats(history: list[dict[str, Any]]) -> dict[str, int]:
        return {
            "boots": len(history),
            "successes": sum(row["outcome"] == "success" for row in history),
            "fallback_boots": sum(row["source"] == "fallback" for row in history),
        }

    @classmethod
    def _parse_stats(cls, raw_stats: object, entries_count: int,
                     history: list[dict[str, Any]]) -> dict[str, int]:
        if not isinstance(raw_stats, dict):
            raise cls._snapshot_invalid("stats must be an object")
        required = {"entries", "boots", "successes", "fallback_boots"}
        if not required.issubset(raw_stats):
            raise cls._snapshot_invalid("stats is missing keys")
        stats: dict[str, int] = {}
        for key in required:
            value = raw_stats[key]
            if type(value) is not int or value < 0:
                raise cls._snapshot_invalid(f"stats.{key} must be non-negative")
            stats[key] = value
        if stats["entries"] != entries_count:
            raise cls._snapshot_invalid("stats.entries does not match entries")
        derived = cls._derived_stats(history)
        if (stats["boots"] != derived["boots"]
                or stats["successes"] != derived["successes"]
                or stats["fallback_boots"] != derived["fallback_boots"]):
            raise cls._snapshot_invalid("stats does not match history")
        return {
            "boots": stats["boots"],
            "successes": stats["successes"],
            "fallback_boots": stats["fallback_boots"],
        }

    def _parse_entries(self, raw_entries: object) -> dict[int, BootEntry]:
        if not isinstance(raw_entries, (list, tuple)):
            raise self._snapshot_invalid("entries must be a list")
        entries: dict[int, BootEntry] = {}
        for raw_entry in raw_entries:
            if not isinstance(raw_entry, dict):
                raise self._snapshot_invalid("entry must be an object")
            if not {"index", "title", "params"}.issubset(raw_entry):
                raise self._snapshot_invalid("entry is missing keys")
            index = raw_entry["index"]
            try:
                self._check_index(index)
                title = self._check_title(raw_entry["title"])
                params = self._admit_params(raw_entry["params"])
            except BootEntryError as exc:
                raise self._snapshot_invalid(exc.detail) from exc
            if index in entries:
                raise self._snapshot_invalid("duplicate entry index")
            entries[index] = BootEntry(index, title, params)
        return entries

    @classmethod
    def _parse_failures(cls, raw_failures: object) -> int:
        if type(raw_failures) is not int or raw_failures < 0:
            raise cls._snapshot_invalid("failures must be a non-negative integer")
        return raw_failures

    @classmethod
    def _parse_next_entry(cls, raw_next_entry: object,
                          entries: dict[int, BootEntry]) -> int | None:
        if raw_next_entry is None:
            return None
        if type(raw_next_entry) is not int or raw_next_entry < 0:
            raise cls._snapshot_invalid("next_entry is invalid")
        if raw_next_entry not in entries:
            raise cls._snapshot_invalid("next_entry does not exist")
        return raw_next_entry

    def _load_environment(self) -> None:
        assert self.env_path is not None
        try:
            with open(self.env_path, "r", encoding="utf-8") as stream:
                payload = json.load(stream)
        except Exception as exc:
            raise BootEntryError("BOOT_ENV_INVALID", str(exc)) from exc

        try:
            if not isinstance(payload, dict):
                raise self._snapshot_invalid("environment must be an object")
            required = {"entries", "next_entry", "failures", "history"}
            if not required.issubset(payload):
                raise self._snapshot_invalid("environment is missing keys")
            if payload.get("version", _SNAPSHOT_VERSION) != _SNAPSHOT_VERSION:
                raise self._snapshot_invalid("unsupported environment version")
            entries = self._parse_entries(payload["entries"])
            next_entry = self._parse_next_entry(payload["next_entry"], entries)
            failures = self._parse_failures(payload["failures"])
            history = self._parse_history(payload["history"])
            if "stats" in payload:
                stats = self._parse_stats(
                    payload["stats"], len(entries), history
                )
            else:
                stats = self._derived_stats(history)
        except BootEntryError as exc:
            raise BootEntryError("BOOT_ENV_INVALID", exc.detail) from exc

        self._entries = entries
        self._next_entry = next_entry
        self._failures = failures
        self._history = history
        self._stats = stats

    def register_entry(self, index: int, title: str, params=()) -> BootEntry:
        with self._lock:
            self._check_index(index)
            if index in self._entries:
                raise BootEntryError("BOOT_ENTRY_DUPLICATE", {"index": index})
            clean_title = self._check_title(title)
            clean_params = self._admit_params(params)
            entry = BootEntry(index, clean_title, clean_params)
            entries = dict(self._entries)
            entries[index] = entry
            self._commit(entries=entries)
            self._condition.notify_all()
            return entry

    def remove_entry(self, index: int) -> BootEntry:
        with self._lock:
            self._check_index(index)
            if index not in self._entries:
                raise BootEntryError("BOOT_ENTRY_UNKNOWN", {"index": index})
            entry = self._entries[index]
            entries = dict(self._entries)
            del entries[index]
            next_entry = (
                None if self._next_entry == index else self._next_entry
            )
            self._commit(entries=entries, next_entry=next_entry)
            return entry

    def entries(self) -> tuple[BootEntry, ...]:
        with self._lock:
            return tuple(self._entries[index] for index in sorted(self._entries))

    def set_next_entry(self, index: int) -> None:
        with self._lock:
            self._check_index(index)
            if index not in self._entries:
                self._condition.wait_for(
                    lambda: index in self._entries,
                    timeout=_ENTRY_WAIT_SECONDS,
                )
            if index not in self._entries:
                raise BootEntryError("BOOT_ENTRY_UNKNOWN", {"index": index})
            self._commit(next_entry=index)

    def clear_next_entry(self) -> bool:
        with self._lock:
            if self._next_entry is None:
                return False
            self._commit(next_entry=None)
            return True

    def next_entry(self) -> int | None:
        with self._lock:
            return self._next_entry

    def _fallback_index(self, failed_index: int | None) -> int | None:
        order = self.fallback_order()
        if not order:
            return None
        if failed_index not in order:
            return order[0]
        position = order.index(failed_index)
        for offset in range(1, len(order) + 1):
            candidate = order[(position + offset) % len(order)]
            if candidate != failed_index:
                return candidate
        return order[0]

    def begin_boot(self) -> BootDecision:
        with self._lock:
            if not self._entries:
                raise BootEntryError("BOOT_NO_ENTRY", None)

            history = [dict(row) for row in self._history]
            failures = self._failures
            previous_index: int | None = None
            if history and history[-1]["outcome"] == "pending":
                previous_index = history[-1]["index"]
                history[-1]["outcome"] = "failure"
                failures += 1

            if failures >= self.max_failures:
                chosen_index = self._fallback_index(previous_index)
            else:
                chosen_index = None

            if chosen_index is not None:
                source = "fallback"
            elif self._next_entry is not None:
                chosen_index = self._next_entry
                source = "one_shot"
            else:
                source = "default"
                if 0 in self._entries:
                    chosen_index = 0
                else:
                    chosen_index = min(self._entries)

            entry = self._entries[chosen_index]
            history.append({
                "index": chosen_index,
                "source": source,
                "outcome": "pending",
            })
            stats = dict(self._stats)
            stats["boots"] += 1
            if source == "fallback":
                stats["fallback_boots"] += 1

            self._commit(
                failures=failures,
                history=history,
                stats=stats,
            )
            return BootDecision(
                index=entry.index,
                params=entry.params,
                source=source,
                failures=failures,
            )

    def mark_success(self) -> None:
        with self._lock:
            if not self._history or self._history[-1]["outcome"] != "pending":
                raise BootEntryError(
                    "BOOT_STATE_INVALID",
                    "there is no pending boot to mark successful",
                )
            history = [dict(row) for row in self._history]
            history[-1]["outcome"] = "success"
            stats = dict(self._stats)
            stats["successes"] += 1
            self._commit(
                next_entry=None,
                failures=0,
                history=history,
                stats=stats,
            )

    def validate_params(self, params) -> tuple[str, ...]:
        with self._lock:
            return self._admit_params(params)

    def fallback_order(self) -> tuple[int, ...]:
        with self._lock:
            seen: set[int] = set()
            order: list[int] = []
            for index in self.fallback_chain:
                if index in self._entries and index not in seen:
                    seen.add(index)
                    order.append(index)
            return tuple(order)

    def failures(self) -> int:
        with self._lock:
            return self._failures

    def history(self) -> tuple[dict, ...]:
        with self._lock:
            return tuple(dict(row) for row in self._history)

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "version": _SNAPSHOT_VERSION,
                "entries": [
                    self._entry_payload(self._entries[index])
                    for index in sorted(self._entries)
                ],
                "next_entry": self._next_entry,
                "failures": self._failures,
                "history": [dict(row) for row in self._history],
                "stats": self.stats(),
            }

    def restore(self, state: dict) -> None:
        with self._lock:
            try:
                if not isinstance(state, dict):
                    raise self._snapshot_invalid("snapshot must be an object")
                required = {
                    "version", "entries", "next_entry", "failures",
                    "history", "stats",
                }
                if not required.issubset(state):
                    raise self._snapshot_invalid("snapshot is missing keys")
                if state["version"] != _SNAPSHOT_VERSION:
                    raise self._snapshot_invalid("unsupported snapshot version")
                entries = self._parse_entries(state["entries"])
                next_entry = self._parse_next_entry(
                    state["next_entry"], entries
                )
                failures = self._parse_failures(state["failures"])
                history = self._parse_history(state["history"])
                stats = self._parse_stats(
                    state["stats"], len(entries), history
                )
            except BootEntryError as exc:
                if exc.code == "BOOT_SNAPSHOT_INVALID":
                    raise
                raise self._snapshot_invalid(exc.detail) from exc
            except Exception as exc:
                raise self._snapshot_invalid(str(exc)) from exc

            self._commit(
                entries=entries,
                next_entry=next_entry,
                failures=failures,
                history=history,
                stats=stats,
            )

    def stats(self) -> dict:
        with self._lock:
            return self._serialized_stats(self._entries, self._stats)
