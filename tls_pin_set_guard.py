"""TLS certificate pin sets: current and backup SPKI hashes, rotation, violation reports."""

from __future__ import annotations

import copy
import threading
import time
from dataclasses import dataclass, replace
from typing import Any


_ALLOWED_MODES = frozenset({"enforce", "report_only"})
_HEX_DIGITS = frozenset("0123456789abcdef")
_SNAPSHOT_VERSION = 1


class TlsPinError(ValueError):
    """Raised when a pin set operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True, slots=True)
class _PinSet:
    version: int
    pins: tuple[str, ...]
    backup: bool
    not_before: Any
    not_after: Any


def _normalize_pin(value: object) -> str:
    if not isinstance(value, str):
        raise TlsPinError("TLS_PIN", value)
    normalized = value.replace(":", "").lower()
    if len(normalized) != 64 or any(char not in _HEX_DIGITS for char in normalized):
        raise TlsPinError("TLS_PIN", value)
    return normalized


def _normalize_pins(pins: object) -> tuple[str, ...]:
    if isinstance(pins, str):
        values: tuple[object, ...] = (pins,)
    else:
        try:
            values = tuple(pins)  # type: ignore[arg-type]
        except TypeError as exc:
            raise TlsPinError("TLS_PIN", pins) from exc
    if not values:
        raise TlsPinError("TLS_SET_EMPTY")
    return tuple(sorted({_normalize_pin(value) for value in values}))


def _normalize_chain(spki_sha256: object) -> tuple[str, ...]:
    if isinstance(spki_sha256, str):
        values: tuple[object, ...] = (spki_sha256,)
    else:
        try:
            values = tuple(spki_sha256)  # type: ignore[arg-type]
        except TypeError as exc:
            raise TlsPinError("TLS_PIN", spki_sha256) from exc
    if not values:
        raise TlsPinError("TLS_PIN", spki_sha256)
    return tuple(_normalize_pin(value) for value in values)


def _validate_window(not_before: object, not_after: object) -> None:
    try:
        ordered = not_before < not_after  # type: ignore[operator]
    except TypeError as exc:
        raise TlsPinError("TLS_WINDOW", (not_before, not_after)) from exc
    if not ordered:
        raise TlsPinError("TLS_WINDOW", (not_before, not_after))


def _validate_host(host: object) -> str:
    if not isinstance(host, str) or not host:
        raise TlsPinError("TLS_NO_POLICY", host)
    return host


def _validate_version(version: object) -> int:
    if type(version) is not int:
        raise TlsPinError("TLS_VERSION", version)
    return version


def _validate_mode(mode: object) -> str:
    if not isinstance(mode, str) or mode not in _ALLOWED_MODES:
        raise TlsPinError("TLS_MODE", mode)
    return mode


class TlsPinSetGuard:
    """Keep per-host pin sets and judge presented certificate chains."""

    def __init__(
        self,
        mode: str = "enforce",
        *,
        max_violations: int = 1000,
        grace_seconds: float = 0,
    ) -> None:
        self.mode = _validate_mode(mode)
        if type(max_violations) is not int or max_violations < 1:
            raise TlsPinError("TLS_SNAPSHOT", max_violations)
        if (
            isinstance(grace_seconds, bool)
            or not isinstance(grace_seconds, (int, float))
            or grace_seconds < 0
        ):
            raise TlsPinError("TLS_WINDOW", grace_seconds)
        self._max_violations = max_violations
        self._grace_seconds = grace_seconds
        self._lock = threading.RLock()
        self._sets: dict[str, dict[int, _PinSet]] = {}
        self._host_modes: dict[str, str] = {}
        self._violations: list[dict[str, Any]] = []
        self._stats = {"evaluations": 0, "allowed": 0, "denied": 0}

    def _host_mode(self, host: str) -> str:
        return self._host_modes.get(host, self.mode)

    @staticmethod
    def _matches(pin_set: _PinSet, chain: tuple[str, ...]) -> bool:
        return any(pin in pin_set.pins for pin in chain)

    def _backup_candidates(
        self,
        pin_sets: list[_PinSet],
        now: Any,
        grace_seconds: float,
    ) -> list[_PinSet]:
        candidates = []
        for pin_set in sorted(
            pin_sets, key=lambda item: item.version, reverse=True
        ):
            if not pin_set.backup:
                continue
            try:
                started = pin_set.not_before <= now
                active = now < pin_set.not_after
                in_grace = grace_seconds > 0 and now < pin_set.not_after + grace_seconds
            except TypeError as exc:
                raise TlsPinError(
                    "TLS_WINDOW", (pin_set.not_before, pin_set.not_after)
                ) from exc
            if started and (active or in_grace):
                candidates.append(pin_set)
        return candidates

    def _evaluate(
        self,
        pin_sets: list[_PinSet],
        chain: tuple[str, ...],
        now: Any,
    ) -> tuple[bool, str, int | None]:
        current = max(
            (pin_set for pin_set in pin_sets if not pin_set.backup),
            key=lambda pin_set: pin_set.version,
        )
        try:
            current_expired = now >= current.not_after
        except TypeError as exc:
            raise TlsPinError(
                "TLS_WINDOW", (current.not_before, current.not_after)
            ) from exc

        if not current_expired:
            if self._matches(current, chain):
                return True, "pin_match", current.version
            return False, "pin_mismatch", None

        for backup in self._backup_candidates(pin_sets, now, self._grace_seconds):
            if self._matches(backup, chain):
                return True, "pin_match", backup.version

        if self._grace_seconds > 0:
            try:
                current_in_grace = now < current.not_after + self._grace_seconds
            except TypeError as exc:
                raise TlsPinError(
                    "TLS_WINDOW", (current.not_before, current.not_after)
                ) from exc
            if current_in_grace and self._matches(current, chain):
                return True, "pin_match", current.version

        return False, "pin_mismatch", None

    def add_pin_set(
        self,
        host,
        version,
        pins,
        not_before,
        not_after,
        backup=False,
    ):
        host = _validate_host(host)
        version = _validate_version(version)
        normalized_pins = _normalize_pins(pins)
        _validate_window(not_before, not_after)
        if not isinstance(backup, bool):
            raise TlsPinError("TLS_VERSION", backup)

        pin_set = _PinSet(
            version=version,
            pins=normalized_pins,
            backup=backup,
            not_before=not_before,
            not_after=not_after,
        )
        with self._lock:
            host_sets = self._sets.get(host)
            if host_sets is not None and version in host_sets:
                raise TlsPinError("TLS_VERSION", version)
            if host_sets is None:
                host_sets = {}
                self._sets[host] = host_sets
            host_sets[version] = pin_set

    def pin_sets(self, host):
        host = _validate_host(host)
        with self._lock:
            host_sets = self._sets.get(host, {})
            return [
                {
                    "version": pin_set.version,
                    "pins": list(pin_set.pins),
                    "backup": pin_set.backup,
                }
                for pin_set in sorted(host_sets.values(), key=lambda item: item.version)
            ]

    def current_version(self, host):
        host = _validate_host(host)
        with self._lock:
            versions = [
                version
                for version, pin_set in self._sets.get(host, {}).items()
                if not pin_set.backup
            ]
            if not versions:
                raise TlsPinError("TLS_NO_POLICY", host)
            return max(versions)

    def promote_backup(self, host, version, not_before=None, not_after=None):
        host = _validate_host(host)
        version = _validate_version(version)

        with self._lock:
            host_sets = self._sets.get(host)
            if not host_sets:
                raise TlsPinError("TLS_NO_POLICY", host)
            target = host_sets.get(version)
            if target is None or not target.backup:
                raise TlsPinError("TLS_VERSION", version)
            if not_before is None and not_after is None:
                not_before = target.not_before
                not_after = target.not_after
            else:
                _validate_window(not_before, not_after)

            promoted = replace(
                target,
                backup=False,
                not_before=not_before,
                not_after=not_after,
            )
            rotated = {
                existing_version: (
                    promoted
                    if existing_version == version
                    else replace(pin_set, backup=True)
                    if not pin_set.backup
                    else pin_set
                )
                for existing_version, pin_set in host_sets.items()
            }
            self._sets[host] = rotated

    def set_mode(self, host, mode):
        host = _validate_host(host)
        mode = _validate_mode(mode)
        with self._lock:
            self._host_modes[host] = mode

    def verify_chain(self, host, spki_sha256, now=None):
        host = _validate_host(host)
        chain = _normalize_chain(spki_sha256)
        evaluation_time = time.time() if now is None else now

        with self._lock:
            host_sets = self._sets.get(host)
            if not host_sets:
                raise TlsPinError("TLS_NO_POLICY", host)
            policy_sets = list(host_sets.values())
            current_versions = [
                pin_set.version
                for pin_set in policy_sets
                if not pin_set.backup
            ]
            if not current_versions:
                raise TlsPinError("TLS_NO_POLICY", host)

            mode = self._host_mode(host)
            base_allowed, reason, matched_version = self._evaluate(
                policy_sets, chain, evaluation_time
            )
            allowed = base_allowed or mode == "report_only"

            self._stats["evaluations"] += 1
            if allowed:
                self._stats["allowed"] += 1
            else:
                self._stats["denied"] += 1

            if not base_allowed:
                self._violations.append(
                    {
                        "host": host,
                        "version": max(current_versions),
                        "reason": reason,
                        "mode": mode,
                        "chain": list(chain),
                        "at": copy.deepcopy(evaluation_time),
                    }
                )
                if len(self._violations) > self._max_violations:
                    del self._violations[: len(self._violations) - self._max_violations]

            return {
                "allowed": allowed,
                "reason": reason,
                "matched_version": matched_version,
                "mode": mode,
            }

    def violations(self, host=None):
        with self._lock:
            if host is None:
                return copy.deepcopy(self._violations)
            return copy.deepcopy(
                [record for record in self._violations if record.get("host") == host]
            )

    def violation_summary(self):
        with self._lock:
            grouped: dict[tuple[str, object], dict[str, Any]] = {}
            for record in self._violations:
                key = (record["host"], record.get("version"))
                item = grouped.get(key)
                if item is None:
                    item = {
                        "host": record["host"],
                        "version": record.get("version"),
                        "count": 0,
                        "last_seen": record.get("at"),
                    }
                    grouped[key] = item
                item["count"] += 1
                item["last_seen"] = record.get("at")
            ordered_keys = sorted(
                grouped,
                key=lambda value: (value[0], repr(value[1])),
            )
            return copy.deepcopy([grouped[key] for key in ordered_keys])

    def violations_summary(self):
        return self.violation_summary()

    def stats(self):
        with self._lock:
            return dict(self._stats)

    def snapshot(self):
        with self._lock:
            hosts = {
                host: [
                    {
                        "version": pin_set.version,
                        "pins": list(pin_set.pins),
                        "backup": pin_set.backup,
                        "not_before": copy.deepcopy(pin_set.not_before),
                        "not_after": copy.deepcopy(pin_set.not_after),
                    }
                    for pin_set in sorted(
                        host_sets.values(), key=lambda item: item.version
                    )
                ]
                for host, host_sets in sorted(self._sets.items())
            }
            modes = {host: self._host_mode(host) for host in sorted(self._sets)}
            for host, mode in self._host_modes.items():
                modes.setdefault(host, mode)
            return {
                "version": _SNAPSHOT_VERSION,
                "hosts": hosts,
                "modes": modes,
                "violations": copy.deepcopy(self._violations),
                "stats": dict(self._stats),
            }

    @staticmethod
    def _snapshot_error(detail: object = None) -> TlsPinError:
        return TlsPinError("TLS_SNAPSHOT", detail)

    def restore(self, state):
        if not isinstance(state, dict):
            raise self._snapshot_error(state)
        required = {"version", "hosts", "modes", "violations", "stats"}
        if not required.issubset(state):
            raise self._snapshot_error(state)
        if type(state["version"]) is not int or state["version"] != _SNAPSHOT_VERSION:
            raise self._snapshot_error(state["version"])

        hosts_state = state["hosts"]
        modes_state = state["modes"]
        violations_state = state["violations"]
        stats_state = state["stats"]
        if not isinstance(hosts_state, dict):
            raise self._snapshot_error(hosts_state)
        if not isinstance(modes_state, dict):
            raise self._snapshot_error(modes_state)
        if not isinstance(violations_state, (list, tuple)):
            raise self._snapshot_error(violations_state)
        if not isinstance(stats_state, dict):
            raise self._snapshot_error(stats_state)

        restored_sets: dict[str, dict[int, _PinSet]] = {}
        try:
            for host, records in hosts_state.items():
                host = _validate_host(host)
                if not isinstance(records, (list, tuple)):
                    raise self._snapshot_error(records)
                host_sets: dict[int, _PinSet] = {}
                for record in records:
                    if not isinstance(record, dict):
                        raise self._snapshot_error(record)
                    missing = {
                        "version",
                        "pins",
                        "backup",
                        "not_before",
                        "not_after",
                    } - set(record)
                    if missing:
                        raise self._snapshot_error(record)
                    version = _validate_version(record["version"])
                    if version in host_sets:
                        raise self._snapshot_error(version)
                    pins = _normalize_pins(record["pins"])
                    backup = record["backup"]
                    if not isinstance(backup, bool):
                        raise self._snapshot_error(backup)
                    _validate_window(record["not_before"], record["not_after"])
                    host_sets[version] = _PinSet(
                        version=version,
                        pins=pins,
                        backup=backup,
                        not_before=copy.deepcopy(record["not_before"]),
                        not_after=copy.deepcopy(record["not_after"]),
                    )
                restored_sets[host] = host_sets

            restored_modes: dict[str, str] = {}
            for host, mode in modes_state.items():
                host = _validate_host(host)
                restored_modes[host] = _validate_mode(mode)

            restored_violations: list[dict[str, Any]] = []
            for record in violations_state:
                if not isinstance(record, dict):
                    raise self._snapshot_error(record)
                _validate_host(record.get("host"))
                restored_violations.append(copy.deepcopy(record))
            if len(restored_violations) > self._max_violations:
                restored_violations = restored_violations[-self._max_violations :]

            required_stats = {"evaluations", "allowed", "denied"}
            if not required_stats.issubset(stats_state):
                raise self._snapshot_error(stats_state)
            restored_stats = {}
            for name in required_stats:
                value = stats_state[name]
                if type(value) is not int or value < 0:
                    raise self._snapshot_error(value)
                restored_stats[name] = value
        except TlsPinError as exc:
            if exc.code == "TLS_SNAPSHOT":
                raise
            raise self._snapshot_error(exc.detail) from exc
        except (TypeError, ValueError, AttributeError) as exc:
            raise self._snapshot_error(state) from exc

        with self._lock:
            for host in self._sets:
                if (
                    self._host_mode(host) == "enforce"
                    and restored_modes.get(host, self.mode) == "report_only"
                ):
                    restored_modes[host] = "enforce"
            self._sets = restored_sets
            self._host_modes = restored_modes
            self._violations = restored_violations
            self._stats = restored_stats
