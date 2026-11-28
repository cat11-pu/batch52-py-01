"""DNP3 Secure Authentication guard for an outstation.

Critical function code coverage, per-master receive sequence window and
update key generations.
"""

from __future__ import annotations

import hashlib
import hmac
import threading
import time
from dataclasses import dataclass, field

FUNC_READ = 1
FUNC_WRITE = 2
FUNC_SELECT_BEFORE_OPERATE = 3
FUNC_OPERATE = 4
FUNC_DIRECT_OPERATE = 5
FUNC_DIRECT_OPERATE_NR = 6
FUNC_COLD_RESTART = 13
FUNC_WARM_RESTART = 14
FUNC_RESPONSE = 129

_CRITICAL_FUNCTIONS = frozenset({
    FUNC_SELECT_BEFORE_OPERATE,
    FUNC_OPERATE,
    FUNC_DIRECT_OPERATE,
    FUNC_DIRECT_OPERATE_NR,
    FUNC_COLD_RESTART,
    FUNC_WARM_RESTART,
})

_SNAPSHOT_STATS = (
    "accepted",
    "rejected",
    "mac_failures",
    "replay",
    "locked_masters",
    "key_updates",
)


class Dnp3AuthError(ValueError):
    """Raised when an authentication request cannot be evaluated."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Alert:
    master: str
    code: str
    seq: int
    at: int


@dataclass(frozen=True)
class AuthResult:
    accepted: bool
    reason: str
    authenticated: bool
    critical: bool


@dataclass
class _MasterState:
    highest: int = 0
    seen: set[int] = field(default_factory=set)
    failures: int = 0
    locked: bool = False


class Dnp3SecureAuthGuard:
    """Outstation-side secure authentication admission."""

    def __init__(self, *, key: bytes = b"initial-key", window_size: int = 32,
                 max_failures: int = 3) -> None:
        if not isinstance(window_size, int) or isinstance(window_size, bool) \
                or window_size <= 0:
            raise Dnp3AuthError("DNP3_INVALID_CONFIG",
                                "window_size must be a positive integer")
        if not isinstance(max_failures, int) or isinstance(max_failures, bool) \
                or max_failures <= 0:
            raise Dnp3AuthError("DNP3_INVALID_CONFIG",
                                "max_failures must be a positive integer")
        key_bytes = self._coerce_key(key)
        self.key = key_bytes
        self.window_size = window_size
        self.max_failures = max_failures
        self._lock = threading.RLock()
        self._generation = 1
        self._current_key_id = "key-1"
        self._keys: dict[str, bytes] = {self._current_key_id: key_bytes}
        self._retired_at: dict[str, int | float | None] = {
            self._current_key_id: None,
        }
        self._masters: dict[str, _MasterState] = {}
        self._alerts: list[Alert] = []
        self._stats = {
            "accepted": 0,
            "rejected": 0,
            "mac_failures": 0,
            "replay": 0,
            "locked_masters": 0,
            "key_updates": 0,
        }

    @staticmethod
    def _coerce_key(key: bytes) -> bytes:
        if isinstance(key, bytes):
            return key
        if isinstance(key, (bytearray, memoryview)):
            return bytes(key)
        raise Dnp3AuthError("DNP3_INVALID_CONFIG", "key must be bytes")

    @staticmethod
    def _valid_int(value: object) -> bool:
        return isinstance(value, int) and not isinstance(value, bool)

    @staticmethod
    def _valid_number(value: object) -> bool:
        return isinstance(value, (int, float)) and not isinstance(value, bool)

    @staticmethod
    def compute_mac(key: bytes, master: str, function_code: int,
                    seq: int) -> str:
        if isinstance(key, str):
            key_bytes = key.encode("utf-8")
        elif isinstance(key, (bytearray, memoryview)):
            key_bytes = bytes(key)
        elif isinstance(key, bytes):
            key_bytes = key
        else:
            raise Dnp3AuthError("DNP3_INVALID_REQUEST", "key must be bytes")
        message = f"{master}|{function_code}|{seq}".encode("utf-8")
        return hmac.new(key_bytes, message, hashlib.sha256).hexdigest()

    def requires_auth(self, function_code: int) -> bool:
        return function_code in _CRITICAL_FUNCTIONS

    def _get_state(self, master: str) -> _MasterState:
        state = self._masters.get(master)
        if state is None:
            state = _MasterState()
            self._masters[master] = state
        return state

    def _prune(self, state: _MasterState) -> None:
        lowest = state.highest - self.window_size + 1
        if lowest > 0:
            state.seen = {seq for seq in state.seen if seq >= lowest}

    def _record_rejection(self, *, master: str, seq: int, now: int,
                          code: str, mac_failure: bool = False,
                          replay: bool = False, failure: bool = False,
                          authenticated: bool = False,
                          critical: bool = True) -> AuthResult:
        state = self._get_state(master)
        self._stats["rejected"] += 1
        if mac_failure:
            self._stats["mac_failures"] += 1
        if replay:
            self._stats["replay"] += 1
        self._alerts.append(Alert(master=master, code=code, seq=seq, at=now))
        if failure:
            state.failures += 1
            if state.failures >= self.max_failures:
                state.locked = True
        return AuthResult(
            accepted=False,
            reason=code,
            authenticated=authenticated,
            critical=critical,
        )

    def _resolve_key(self, key_id: str) -> tuple[str, bytes, int | float | None]:
        if key_id == "current":
            key_id = self._current_key_id
        key = self._keys.get(key_id)
        if key is None:
            raise KeyError(key_id)
        return key_id, key, self._retired_at.get(key_id)

    def _mac_matches(self, expected: str, provided: object) -> bool:
        if not isinstance(provided, str):
            return False
        try:
            return hmac.compare_digest(expected, provided)
        except TypeError:
            return False

    def verify(self, *, master: str, function_code: int, seq: int,
               mac: str | None = None, key_id: str = "current",
               now: int = 0) -> AuthResult:
        if not isinstance(master, str) or not master:
            raise Dnp3AuthError("DNP3_INVALID_REQUEST",
                                "master must be a non-empty string")
        if not self._valid_int(function_code):
            raise Dnp3AuthError("DNP3_INVALID_REQUEST",
                                "function_code must be an integer")
        if not self._valid_int(seq) or seq < 0:
            raise Dnp3AuthError("DNP3_INVALID_REQUEST",
                                "seq must be a non-negative integer")
        if not isinstance(key_id, str) or not key_id:
            raise Dnp3AuthError("DNP3_INVALID_REQUEST",
                                "key_id must be a non-empty string")
        if not self._valid_number(now):
            raise Dnp3AuthError("DNP3_INVALID_REQUEST",
                                "now must be a number")

        with self._lock:
            critical = self.requires_auth(function_code)
            if critical and not mac:
                return self._record_rejection(
                    master=master,
                    seq=seq,
                    now=now,
                    code="DNP3_AUTH_REQUIRED",
                    failure=True,
                )

            existing = self._masters.get(master)
            if existing is not None and existing.locked:
                return self._record_rejection(
                    master=master,
                    seq=seq,
                    now=now,
                    code="DNP3_MASTER_LOCKED",
                    critical=critical,
                )

            if not critical:
                self._stats["accepted"] += 1
                return AuthResult(
                    accepted=True,
                    reason="OK",
                    authenticated=False,
                    critical=False,
                )

            try:
                _, verification_key, retired_at = self._resolve_key(key_id)
            except KeyError:
                self._record_rejection(
                    master=master,
                    seq=seq,
                    now=now,
                    code="DNP3_UNKNOWN_KEY",
                )
                raise Dnp3AuthError(
                    "DNP3_UNKNOWN_KEY",
                    {"key_id": key_id, "master": master, "seq": seq},
                ) from None

            if key_id != "current" and key_id != self._current_key_id:
                packet_time = now if now > 0 else time.time()
                if retired_at is not None and packet_time > retired_at:
                    return self._record_rejection(
                        master=master,
                        seq=seq,
                        now=now,
                        code="DNP3_MAC_INVALID",
                        mac_failure=True,
                        failure=True,
                    )

            expected = self.compute_mac(verification_key, master,
                                        function_code, seq)
            if not self._mac_matches(expected, mac):
                return self._record_rejection(
                    master=master,
                    seq=seq,
                    now=now,
                    code="DNP3_MAC_INVALID",
                    mac_failure=True,
                    failure=True,
                )

            state = self._get_state(master)
            if seq in state.seen:
                return self._record_rejection(
                    master=master,
                    seq=seq,
                    now=now,
                    code="DNP3_SEQ_REPLAY",
                    replay=True,
                    authenticated=True,
                )

            lowest = state.highest - self.window_size + 1
            if state.seen and seq < lowest:
                return self._record_rejection(
                    master=master,
                    seq=seq,
                    now=now,
                    code="DNP3_SEQ_OUT_OF_WINDOW",
                    authenticated=True,
                )

            state.seen.add(seq)
            if not state.seen or seq > state.highest:
                state.highest = max(state.highest, seq)
            self._prune(state)
            self._stats["accepted"] += 1
            return AuthResult(
                accepted=True,
                reason="OK",
                authenticated=True,
                critical=True,
            )

    def update_key(self, new_key: bytes,
                   *, now: int | float | None = None) -> str:
        key_bytes = self._coerce_key(new_key)
        if now is not None and not self._valid_number(now):
            raise Dnp3AuthError("DNP3_INVALID_REQUEST",
                                "now must be a number")
        with self._lock:
            retired_id = self._current_key_id
            self._retired_at[retired_id] = (
                time.time() if now is None else now
            )
            self._generation += 1
            self._current_key_id = f"key-{self._generation}"
            self._keys[self._current_key_id] = key_bytes
            self._retired_at[self._current_key_id] = None
            self.key = key_bytes
            self._stats["key_updates"] += 1
            return self._current_key_id

    def current_key_id(self) -> str:
        with self._lock:
            return self._current_key_id

    def unlock(self, master: str) -> bool:
        if not isinstance(master, str) or not master:
            raise Dnp3AuthError("DNP3_INVALID_REQUEST",
                                "master must be a non-empty string")
        with self._lock:
            state = self._masters.get(master)
            if state is None:
                return False
            state.locked = False
            state.failures = 0
            return True

    def locked(self, master: str) -> bool:
        with self._lock:
            state = self._masters.get(master)
            return bool(state is not None and state.locked)

    def status(self, master: str) -> dict:
        with self._lock:
            state = self._masters.get(master)
            if state is None:
                return {
                    "highest": 0,
                    "seen": 0,
                    "failures": 0,
                    "locked": False,
                }
            return {
                "highest": state.highest,
                "seen": len(state.seen),
                "failures": state.failures,
                "locked": state.locked,
            }

    def alerts(self) -> list[Alert]:
        with self._lock:
            return list(self._alerts)

    def stats(self) -> dict:
        with self._lock:
            result = dict(self._stats)
            result["locked_masters"] = sum(
                1 for state in self._masters.values() if state.locked
            )
            return result

    def snapshot(self) -> dict:
        with self._lock:
            stats = dict(self._stats)
            stats["locked_masters"] = sum(
                1 for state in self._masters.values() if state.locked
            )
            return {
                "version": 1,
                "window_size": self.window_size,
                "max_failures": self.max_failures,
                "generation": self._generation,
                "current_key_id": self._current_key_id,
                "keys": {
                    key_id: key.hex()
                    for key_id, key in self._keys.items()
                },
                "key_retired_at": dict(self._retired_at),
                "masters": {
                    master: {
                        "highest": state.highest,
                        "seen": sorted(state.seen),
                        "failures": state.failures,
                        "locked": state.locked,
                    }
                    for master, state in self._masters.items()
                },
                "alerts": [
                    {
                        "master": alert.master,
                        "code": alert.code,
                        "seq": alert.seq,
                        "at": alert.at,
                    }
                    for alert in self._alerts
                ],
                "stats": stats,
            }

    def restore(self, state: dict) -> None:
        with self._lock:
            try:
                parsed = self._parse_snapshot(state)
            except Dnp3AuthError:
                raise Dnp3AuthError(
                    "DNP3_SNAPSHOT_INVALID",
                    "snapshot structure is invalid",
                ) from None
            except (KeyError, TypeError, ValueError, OverflowError) as exc:
                raise Dnp3AuthError(
                    "DNP3_SNAPSHOT_INVALID",
                    str(exc),
                ) from None
            except Exception as exc:
                raise Dnp3AuthError(
                    "DNP3_SNAPSHOT_INVALID",
                    str(exc),
                ) from None

            (window_size, max_failures, generation, current_key_id,
             keys, retired_at, masters, alerts, stats) = parsed
            self.window_size = window_size
            self.max_failures = max_failures
            self._generation = generation
            self._current_key_id = current_key_id
            self._keys = keys
            self._retired_at = retired_at
            self.key = keys[current_key_id]
            self._masters = masters
            self._alerts = alerts
            self._stats = stats

    def _parse_snapshot(self, state: object):
        if not isinstance(state, dict):
            raise ValueError("snapshot must be a mapping")

        window_size = state["window_size"]
        max_failures = state["max_failures"]
        if not self._valid_int(window_size) or window_size <= 0:
            raise ValueError("invalid window_size")
        if not self._valid_int(max_failures) or max_failures <= 0:
            raise ValueError("invalid max_failures")

        stats_in = state["stats"]
        if not isinstance(stats_in, dict):
            raise ValueError("stats must be a mapping")
        stats = {}
        for name in _SNAPSHOT_STATS:
            value = stats_in[name]
            if not self._valid_int(value) or value < 0:
                raise ValueError(f"invalid stats.{name}")
            stats[name] = value
        for name, value in stats_in.items():
            if name not in stats:
                stats[name] = value

        alerts_in = state["alerts"]
        if not isinstance(alerts_in, (list, tuple)):
            raise ValueError("alerts must be a sequence")
        alerts = []
        for item in alerts_in:
            if isinstance(item, Alert):
                master, code, seq, at = (
                    item.master, item.code, item.seq, item.at)
            elif isinstance(item, dict):
                master = item["master"]
                code = item["code"]
                seq = item["seq"]
                at = item["at"]
            else:
                raise ValueError("invalid alert entry")
            if not isinstance(master, str) or not isinstance(code, str):
                raise ValueError("invalid alert text")
            if not self._valid_int(seq) or seq < 0:
                raise ValueError("invalid alert sequence")
            if not self._valid_number(at):
                raise ValueError("invalid alert time")
            alerts.append(Alert(master=master, code=code, seq=seq, at=at))

        keys_in = state["keys"]
        if not isinstance(keys_in, dict) or not keys_in:
            raise ValueError("keys must be a non-empty mapping")
        keys: dict[str, bytes] = {}
        for key_id, key_value in keys_in.items():
            if not isinstance(key_id, str) or not key_id:
                raise ValueError("invalid key id")
            if isinstance(key_value, bytes):
                keys[key_id] = key_value
            elif isinstance(key_value, (bytearray, memoryview)):
                keys[key_id] = bytes(key_value)
            elif isinstance(key_value, str):
                keys[key_id] = bytes.fromhex(key_value)
            else:
                raise ValueError("invalid key material")

        current_key_id = state["current_key_id"]
        if not isinstance(current_key_id, str) or current_key_id not in keys:
            raise ValueError("invalid current_key_id")

        generation = state.get("generation")
        if generation is None:
            generation = self._generation_from_key_ids(keys)
        if not self._valid_int(generation) or generation < 1:
            raise ValueError("invalid generation")
        if generation < self._generation_from_key_ids(keys):
            raise ValueError("generation precedes key ids")

        retired_in = state.get("key_retired_at", {})
        if not isinstance(retired_in, dict):
            raise ValueError("key_retired_at must be a mapping")
        retired_at: dict[str, int | float | None] = {}
        for key_id in keys:
            if key_id in retired_in:
                value = retired_in[key_id]
                if value is not None and not self._valid_number(value):
                    raise ValueError("invalid key retirement time")
                retired_at[key_id] = value
            else:
                retired_at[key_id] = None
        for key_id in retired_in:
            if key_id not in keys:
                raise ValueError("retirement for unknown key")

        masters_in = state["masters"]
        if not isinstance(masters_in, dict):
            raise ValueError("masters must be a mapping")
        masters: dict[str, _MasterState] = {}
        for master, raw in masters_in.items():
            if not isinstance(master, str) or not master:
                raise ValueError("invalid master")
            if not isinstance(raw, dict):
                raise ValueError("invalid master state")
            highest = raw["highest"]
            failures = raw["failures"]
            locked = raw["locked"]
            if not self._valid_int(highest) or highest < 0:
                raise ValueError("invalid highest")
            if not self._valid_int(failures) or failures < 0:
                raise ValueError("invalid failures")
            if not isinstance(locked, bool):
                raise ValueError("invalid locked flag")
            seen_in = raw["seen"]
            if not isinstance(seen_in, (list, tuple, set, frozenset)):
                raise ValueError("invalid seen window")
            seen_values = list(seen_in)
            if any(not self._valid_int(seq) or seq < 0
                   for seq in seen_values):
                raise ValueError("invalid seen sequence")
            if len(set(seen_values)) != len(seen_values):
                raise ValueError("duplicate seen sequence")
            if seen_values and max(seen_values) > highest:
                raise ValueError("seen sequence above highest")
            lowest = highest - window_size + 1
            if any(seq < lowest for seq in seen_values):
                raise ValueError("seen sequence outside window")
            if len(seen_values) > window_size:
                raise ValueError("seen window too large")
            masters[master] = _MasterState(
                highest=highest,
                seen=set(seen_values),
                failures=failures,
                locked=locked,
            )

        return (window_size, max_failures, generation, current_key_id,
                keys, retired_at, masters, alerts, stats)

    @staticmethod
    def _generation_from_key_ids(keys: dict[str, bytes]) -> int:
        generation = 1
        for key_id in keys:
            if key_id.startswith("key-"):
                try:
                    generation = max(generation, int(key_id[4:]))
                except ValueError:
                    continue
        return generation
