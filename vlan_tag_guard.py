"""VLAN tag admission guard for switch ports.

Checks tag depth, the allowed VLAN list, native VLAN consistency and emits
egress tagging per port mode.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass

PORT_MODES = ("access", "trunk")

VLAN_INVALID_CONFIG = "VLAN_INVALID_CONFIG"
VLAN_PORT_UNKNOWN = "VLAN_PORT_UNKNOWN"
VLAN_TAG_UNEXPECTED = "VLAN_TAG_UNEXPECTED"
VLAN_NOT_ALLOWED = "VLAN_NOT_ALLOWED"
VLAN_NATIVE_MISMATCH = "VLAN_NATIVE_MISMATCH"
VLAN_TAG_LIMIT = "VLAN_TAG_LIMIT"
VLAN_SNAPSHOT_INVALID = "VLAN_SNAPSHOT_INVALID"

_STAT_KEYS = (
    "admitted",
    "dropped",
    "learned",
    "pvid_changes",
    "sessions",
)


class VlanTagError(ValueError):
    """Raised when a port configuration or a frame is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class PortPolicy:
    port: int
    mode: str
    pvid: int
    allowed: tuple[int, ...]


@dataclass(frozen=True)
class MacEntry:
    vlan: int
    updated: int


@dataclass(frozen=True)
class Verdict:
    action: str
    reason: str
    effective_vlan: int
    stripped: tuple[int, ...]
    egress: tuple[int, ...]


class VlanTagGuard:
    """Port-level VLAN admission policy."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._ports: dict[int, PortPolicy] = {}
        self._macs: dict[int, dict[str, MacEntry]] = {}
        self._sessions: dict[int, dict[str, int]] = {}
        self._stats = {key: 0 for key in _STAT_KEYS}

    def configure_port(self, port: int, *, mode: str, pvid: int,
                       allowed=()) -> PortPolicy:
        with self._lock:
            try:
                port = _validate_port(port)
                if mode not in PORT_MODES:
                    raise ValueError("mode must be access or trunk")
                pvid = _validate_vlan(pvid, "pvid")
                allowed_vlans = _normalize_vlans(allowed)
            except (TypeError, ValueError) as exc:
                raise VlanTagError(VLAN_INVALID_CONFIG, str(exc)) from None
            if port in self._ports:
                raise VlanTagError(
                    VLAN_INVALID_CONFIG,
                    f"port {port} is already configured",
                )
            policy = PortPolicy(port, mode, pvid, allowed_vlans)
            self._ports[port] = policy
            self._macs[port] = {}
            self._sessions[port] = {}
            return policy

    def port_config(self, port: int) -> PortPolicy:
        with self._lock:
            return self._require_port(port)

    def set_allowed(self, port: int, vlans) -> PortPolicy:
        with self._lock:
            policy = self._require_port(port)
            try:
                allowed = _normalize_vlans(vlans)
            except (TypeError, ValueError) as exc:
                raise VlanTagError(VLAN_INVALID_CONFIG, str(exc)) from None
            updated = PortPolicy(
                policy.port,
                policy.mode,
                policy.pvid,
                allowed,
            )
            self._ports[policy.port] = updated
            return updated

    def set_pvid(self, port: int, pvid: int) -> int:
        with self._lock:
            policy = self._require_port(port)
            try:
                pvid = _validate_vlan(pvid, "pvid")
            except (TypeError, ValueError) as exc:
                raise VlanTagError(VLAN_INVALID_CONFIG, str(exc)) from None
            if pvid == policy.pvid:
                return 0

            stale_macs = [
                mac
                for mac, entry in self._macs.get(port, {}).items()
                if entry.vlan == policy.pvid
            ]
            for mac in stale_macs:
                del self._macs[port][mac]

            stale_sessions = [
                session_id
                for session_id, vlan in self._sessions.get(port, {}).items()
                if vlan == policy.pvid
            ]
            for session_id in stale_sessions:
                del self._sessions[port][session_id]

            self._stats["sessions"] = max(
                0,
                self._stats["sessions"] - len(stale_sessions),
            )
            self._stats["pvid_changes"] += 1
            self._ports[port] = PortPolicy(
                policy.port,
                policy.mode,
                pvid,
                policy.allowed,
            )
            return len(stale_macs) + len(stale_sessions)

    def admit_frame(self, port: int, tags) -> Verdict:
        with self._lock:
            policy = self._require_port(port)
            tag_tuple = _coerce_tags(tags)

            if len(tag_tuple) > 2:
                return self._drop(VLAN_TAG_LIMIT)

            if policy.mode == "access":
                if tag_tuple:
                    return self._drop(VLAN_TAG_UNEXPECTED)
                return self._forward(policy, policy.pvid, ())

            if not tag_tuple:
                if policy.pvid not in policy.allowed:
                    return self._drop(VLAN_NOT_ALLOWED)
                return self._forward(policy, policy.pvid, ())

            if len(tag_tuple) == 1:
                vlan = tag_tuple[0]
                if vlan not in policy.allowed:
                    return self._drop(VLAN_NOT_ALLOWED)
                return self._forward(policy, vlan, ())

            outer, inner = tag_tuple
            if outer != policy.pvid:
                return self._drop(VLAN_NATIVE_MISMATCH)
            if inner not in policy.allowed:
                return self._drop(VLAN_NOT_ALLOWED)
            return self._forward(policy, inner, (outer,))

    def egress_tags(self, port: int, vlan: int) -> tuple[int, ...]:
        with self._lock:
            policy = self._require_port(port)
            try:
                vlan = _validate_vlan(vlan, "vlan")
            except (TypeError, ValueError) as exc:
                raise VlanTagError(VLAN_INVALID_CONFIG, str(exc)) from None
            return _egress_for_policy(policy, vlan)

    def learn_mac(self, port: int, mac: str, vlan: int, now: int = 0) -> None:
        with self._lock:
            self._require_port(port)
            try:
                vlan = _validate_vlan(vlan, "vlan")
                if not isinstance(mac, str):
                    raise ValueError("mac must be a string")
                if not _is_int(now):
                    raise ValueError("now must be an integer")
            except (TypeError, ValueError) as exc:
                raise VlanTagError(VLAN_INVALID_CONFIG, str(exc)) from None
            entry = self._macs[port].get(mac)
            self._macs[port][mac] = MacEntry(
                entry.vlan if entry is not None else vlan,
                now,
            )
            self._stats["learned"] += 1

    def learned_macs(self, port: int) -> list[tuple[str, int]]:
        with self._lock:
            self._require_port(port)
            return [
                (mac, self._macs[port][mac].vlan)
                for mac in sorted(self._macs[port])
            ]

    def open_session(self, port: int, session_id: str, vlan: int) -> None:
        with self._lock:
            self._require_port(port)
            try:
                if not isinstance(session_id, str):
                    raise ValueError("session_id must be a string")
                vlan = _validate_vlan(vlan, "vlan")
            except (TypeError, ValueError) as exc:
                raise VlanTagError(VLAN_INVALID_CONFIG, str(exc)) from None
            if session_id not in self._sessions[port]:
                self._stats["sessions"] += 1
            self._sessions[port][session_id] = vlan

    def sessions_for(self, port: int) -> list[str]:
        with self._lock:
            self._require_port(port)
            return sorted(self._sessions[port])

    def stats(self) -> dict:
        with self._lock:
            return dict(self._stats)

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "version": 1,
                "ports": {
                    port: {
                        "mode": policy.mode,
                        "pvid": policy.pvid,
                        "allowed": list(policy.allowed),
                    }
                    for port, policy in sorted(self._ports.items())
                },
                "macs": {
                    port: {
                        mac: {
                            "vlan": entry.vlan,
                            "updated": entry.updated,
                        }
                        for mac, entry in sorted(entries.items())
                    }
                    for port, entries in sorted(self._macs.items())
                },
                "sessions": {
                    port: dict(sorted(entries.items()))
                    for port, entries in sorted(self._sessions.items())
                },
                "stats": dict(self._stats),
            }

    def restore(self, state: dict) -> None:
        with self._lock:
            try:
                decoded = _decode_snapshot(state)
            except Exception as exc:
                raise VlanTagError(
                    VLAN_SNAPSHOT_INVALID,
                    str(exc),
                ) from None
            self._ports, self._macs, self._sessions, self._stats = decoded

    def _require_port(self, port: int) -> PortPolicy:
        try:
            port = _validate_port(port)
        except (TypeError, ValueError) as exc:
            raise VlanTagError(VLAN_PORT_UNKNOWN, str(exc)) from None
        policy = self._ports.get(port)
        if policy is None:
            raise VlanTagError(VLAN_PORT_UNKNOWN, port)
        return policy

    def _drop(self, reason: str) -> Verdict:
        self._stats["dropped"] += 1
        return Verdict("drop", reason, 0, (), ())

    def _forward(self, policy: PortPolicy, vlan: int,
                 stripped: tuple[int, ...]) -> Verdict:
        self._stats["admitted"] += 1
        return Verdict(
            "forward",
            "OK",
            vlan,
            stripped,
            _egress_for_policy(policy, vlan),
        )


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _validate_port(port) -> int:
    if not _is_int(port):
        raise ValueError("port must be an integer")
    return port


def _decode_snapshot_port(port) -> int:
    if isinstance(port, str) and (
        port.isdigit() or (
            port.startswith("-") and len(port) > 1 and port[1:].isdigit()
        )
    ):
        port = int(port)
    return _validate_port(port)


def _validate_vlan(vlan, name: str) -> int:
    if not _is_int(vlan) or not 1 <= vlan <= 4094:
        raise ValueError(f"{name} must be an integer from 1 to 4094")
    return vlan


def _normalize_vlans(vlans) -> tuple[int, ...]:
    if isinstance(vlans, (str, bytes, bytearray)):
        raise ValueError("allowed must be an iterable of VLAN identifiers")
    try:
        values = tuple(vlans)
    except TypeError:
        raise ValueError(
            "allowed must be an iterable of VLAN identifiers"
        ) from None
    return tuple(sorted({
        _validate_vlan(vlan, "allowed vlan")
        for vlan in values
    }))


def _coerce_tags(tags) -> tuple[int, ...]:
    if isinstance(tags, (str, bytes, bytearray)):
        raise VlanTagError(VLAN_INVALID_CONFIG, "tags must be an iterable")
    try:
        tag_tuple = tuple(tags)
    except TypeError:
        raise VlanTagError(
            VLAN_INVALID_CONFIG,
            "tags must be an iterable",
        ) from None
    if len(tag_tuple) > 2:
        return tag_tuple
    try:
        return tuple(_validate_vlan(tag, "tag vlan") for tag in tag_tuple)
    except (TypeError, ValueError) as exc:
        raise VlanTagError(VLAN_INVALID_CONFIG, str(exc)) from None


def _egress_for_policy(policy: PortPolicy, vlan: int) -> tuple[int, ...]:
    if policy.mode == "access" or vlan == policy.pvid:
        return ()
    return (vlan,)


def _decode_snapshot(state):
    if not isinstance(state, dict):
        raise ValueError("snapshot must be a dictionary")
    version = state.get("version")
    if not _is_int(version) or version != 1:
        raise ValueError("unsupported snapshot version")

    raw_ports = state.get("ports")
    raw_macs = state.get("macs")
    raw_sessions = state.get("sessions")
    raw_stats = state.get("stats")
    if not isinstance(raw_ports, dict):
        raise ValueError("ports must be a dictionary")
    if not isinstance(raw_macs, dict):
        raise ValueError("macs must be a dictionary")
    if not isinstance(raw_sessions, dict):
        raise ValueError("sessions must be a dictionary")
    if not isinstance(raw_stats, dict):
        raise ValueError("stats must be a dictionary")

    ports: dict[int, PortPolicy] = {}
    for raw_port, raw_policy in raw_ports.items():
        port = _decode_snapshot_port(raw_port)
        if port in ports:
            raise ValueError(f"duplicate port {port}")
        if not isinstance(raw_policy, dict):
            raise ValueError(f"policy for port {port} must be a dictionary")
        mode = raw_policy.get("mode")
        if mode not in PORT_MODES:
            raise ValueError(f"invalid mode for port {port}")
        pvid = _validate_vlan(raw_policy.get("pvid"), "pvid")
        allowed = _normalize_vlans(raw_policy.get("allowed"))
        ports[port] = PortPolicy(port, mode, pvid, allowed)

    macs: dict[int, dict[str, MacEntry]] = {
        port: {} for port in ports
    }
    for raw_port, raw_entries in raw_macs.items():
        port = _decode_snapshot_port(raw_port)
        if port not in ports:
            raise ValueError(f"learned MACs reference unknown port {port}")
        if not isinstance(raw_entries, dict):
            raise ValueError(f"MACs for port {port} must be a dictionary")
        for mac, raw_entry in raw_entries.items():
            if not isinstance(mac, str):
                raise ValueError("learned MAC keys must be strings")
            if not isinstance(raw_entry, dict):
                raise ValueError(f"MAC entry for {mac} must be a dictionary")
            vlan = _validate_vlan(raw_entry.get("vlan"), "learned vlan")
            updated = raw_entry.get("updated")
            if not _is_int(updated):
                raise ValueError("updated must be an integer")
            macs[port][mac] = MacEntry(vlan, updated)

    sessions: dict[int, dict[str, int]] = {
        port: {} for port in ports
    }
    for raw_port, raw_entries in raw_sessions.items():
        port = _decode_snapshot_port(raw_port)
        if port not in ports:
            raise ValueError(f"sessions reference unknown port {port}")
        if not isinstance(raw_entries, dict):
            raise ValueError(f"sessions for port {port} must be a dictionary")
        for session_id, raw_vlan in raw_entries.items():
            if not isinstance(session_id, str):
                raise ValueError("session identifiers must be strings")
            sessions[port][session_id] = _validate_vlan(
                raw_vlan,
                "session vlan",
            )

    stats = {}
    for key in _STAT_KEYS:
        value = raw_stats.get(key)
        if not _is_int(value) or value < 0:
            raise ValueError(f"stat {key} must be a non-negative integer")
        stats[key] = value
    if stats["sessions"] != sum(len(entries) for entries in sessions.values()):
        raise ValueError("session count does not match session records")

    return ports, macs, sessions, stats
