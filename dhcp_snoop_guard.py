"""DHCP snooping guard for access switches.

Trust boundary for DHCP server messages, dynamic lease binding table and
relay agent option handling.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass

SERVER_MESSAGE_TYPES = ("OFFER", "ACK")
CLIENT_MESSAGE_TYPES = ("DISCOVER", "REQUEST", "RELEASE")
KNOWN_MESSAGE_TYPES = SERVER_MESSAGE_TYPES + CLIENT_MESSAGE_TYPES + ("NAK",)

_MIN_VLAN = 1
_MAX_VLAN = 4094
_COUNTER_NAMES = ("learned", "dropped", "evicted", "expired", "released")
_BINDING_FIELDS = (
    "vlan", "mac", "ip", "port", "lease", "learned_at", "expires_at",
    "source",
)


class DhcpSnoopError(ValueError):
    """Raised when a frame or an operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Binding:
    vlan: int
    mac: str
    ip: str
    port: int
    lease: int
    learned_at: int
    expires_at: int
    source: str


@dataclass(frozen=True)
class Verdict:
    action: str
    reason: str
    option82: dict
    binding: Binding | None = None


class DhcpSnoopGuard:
    """Access-side DHCP admission and binding table."""

    def __init__(self, *, trusted_ports=(), max_bindings: int = 1024,
                 lease_ttl: int = 3600, circuit_id: str = "sw1/0") -> None:
        self.trusted_ports = set(trusted_ports)
        self.max_bindings = max_bindings
        self.lease_ttl = lease_ttl
        self.circuit_id = circuit_id
        self._lock = threading.RLock()
        self._bindings: dict[tuple[int, str], Binding] = {}
        self._sequence: dict[tuple[int, str], int] = {}
        self._next_sequence = 0
        self._counters = {name: 0 for name in _COUNTER_NAMES}

    @staticmethod
    def _validate_frame(vlan: object, mac: object) -> None:
        if (isinstance(vlan, bool) or not isinstance(vlan, int)
                or not _MIN_VLAN <= vlan <= _MAX_VLAN):
            raise DhcpSnoopError("DHCP_INVALID_FRAME", {"vlan": vlan})
        if not isinstance(mac, str) or not mac.strip():
            raise DhcpSnoopError("DHCP_INVALID_FRAME", {"mac": mac})

    @staticmethod
    def _validate_ip(ip: object) -> None:
        if not isinstance(ip, str) or not ip.strip():
            raise DhcpSnoopError("DHCP_INVALID_FRAME", {"ip": ip})

    def _effective_lease(self, lease: object) -> int:
        if isinstance(lease, bool) or not isinstance(lease, int):
            raise DhcpSnoopError("DHCP_INVALID_FRAME", {"lease": lease})
        if lease <= 0:
            return int(self.lease_ttl)
        return lease

    def _oldest_dynamic_key(self) -> tuple[int, str] | None:
        candidates = [
            (binding.learned_at, self._sequence.get(key, 0), key)
            for key, binding in self._bindings.items()
            if binding.source == "dynamic"
        ]
        if not candidates:
            return None
        return min(candidates)[2]

    def _store_dynamic(self, *, port: int, vlan: int, mac: str, ip: str,
                       lease: int, now: int) -> Binding:
        key = (vlan, mac)
        existing = self._bindings.get(key)
        if existing is not None and existing.source == "static":
            return existing

        effective_lease = self._effective_lease(lease)
        binding = Binding(
            vlan=vlan,
            mac=mac,
            ip=ip,
            port=port,
            lease=effective_lease,
            learned_at=now,
            expires_at=now + effective_lease,
            source="dynamic",
        )

        if existing is None:
            capacity = max(0, int(self.max_bindings))
            while capacity <= 0 or sum(
                    1 for row in self._bindings.values()
                    if row.source == "dynamic") >= capacity:
                victim = self._oldest_dynamic_key()
                if victim is None:
                    break
                del self._bindings[victim]
                self._sequence.pop(victim, None)
                self._counters["evicted"] += 1

            if capacity <= 0:
                self._counters["learned"] += 1
                self._counters["evicted"] += 1
                return binding

        self._bindings[key] = binding
        self._sequence[key] = self._next_sequence
        self._next_sequence += 1
        self._counters["learned"] += 1
        return binding

    def _store_static(self, *, port: int, vlan: int, mac: str, ip: str,
                      now: int = 0) -> Binding:
        binding = Binding(
            vlan=vlan,
            mac=mac,
            ip=ip,
            port=port,
            lease=0,
            learned_at=now,
            expires_at=0,
            source="static",
        )
        key = (vlan, mac)
        self._bindings[key] = binding
        self._sequence.pop(key, None)
        return binding

    def set_trusted(self, port: int, trusted: bool) -> None:
        with self._lock:
            if trusted:
                self.trusted_ports.add(port)
            else:
                self.trusted_ports.discard(port)

    def is_trusted(self, port: int) -> bool:
        with self._lock:
            return port in self.trusted_ports

    def rewrite_option82(self, incoming: dict | None) -> dict:
        with self._lock:
            if incoming is None:
                return {"circuit_id": self.circuit_id}
            if not isinstance(incoming, dict):
                raise DhcpSnoopError("DHCP_INVALID_FRAME",
                                     {"option82": incoming})

            # A top-level circuit id means the relay already supplied Option
            # 82.  Keep it and never append a second copy.
            if incoming.get("circuit_id"):
                result = dict(incoming)
                result.pop("option82", None)
                return result

            # Anything else is a client-supplied option (or an empty
            # mapping), so discard it and stamp this switch's circuit id.
            return {"circuit_id": self.circuit_id}

    def learn_binding(self, *, port: int, vlan: int, mac: str, ip: str,
                      lease: int = 0, now: int = 0,
                      source: str = "dynamic") -> Binding:
        with self._lock:
            self._validate_frame(vlan, mac)
            self._validate_ip(ip)
            if source == "static":
                return self._store_static(
                    port=port, vlan=vlan, mac=mac, ip=ip, now=now)
            if source != "dynamic":
                raise DhcpSnoopError("DHCP_INVALID_FRAME", {"source": source})
            return self._store_dynamic(
                port=port, vlan=vlan, mac=mac, ip=ip, lease=lease, now=now)

    def process(self, *, port: int, vlan: int, mac: str, msg_type: str,
                ip: str | None = None, lease: int = 0,
                now: int = 0) -> Verdict:
        with self._lock:
            self._validate_frame(vlan, mac)
            if not isinstance(msg_type, str) or msg_type not in KNOWN_MESSAGE_TYPES:
                raise DhcpSnoopError("DHCP_UNKNOWN_MSG_TYPE",
                                     {"msg_type": msg_type})
            normalized_type = msg_type

            if normalized_type in SERVER_MESSAGE_TYPES:
                if port not in self.trusted_ports:
                    self._counters["dropped"] += 1
                    return Verdict("drop", "DHCP_UNTRUSTED_SERVER", {})
                if normalized_type == "ACK" and ip is not None:
                    binding = self.learn_binding(
                        port=port, vlan=vlan, mac=mac, ip=ip, lease=lease,
                        now=now, source="dynamic")
                    return Verdict("forward", "OK", {}, binding)
                return Verdict("forward", "OK", {})

            if normalized_type == "NAK":
                # A NAK is a server refusal, not a competing server offer.
                # It must reach the client even through an untrusted port.
                return Verdict("forward", "OK", {})

            if normalized_type == "REQUEST" and ip is not None:
                binding = self._bindings.get((vlan, mac))
                if binding is not None and binding.ip != ip:
                    self._counters["dropped"] += 1
                    return Verdict("drop", "DHCP_BINDING_MISMATCH", {})

            return Verdict(
                "forward", "OK", {"circuit_id": self.circuit_id})

    def lookup(self, mac: str, vlan: int) -> Binding | None:
        with self._lock:
            if (isinstance(vlan, bool) or not isinstance(vlan, int)
                    or not _MIN_VLAN <= vlan <= _MAX_VLAN
                    or not isinstance(mac, str) or not mac.strip()):
                return None
            return self._bindings.get((vlan, mac))

    def check_ip(self, mac: str, vlan: int, ip: str) -> bool:
        with self._lock:
            binding = self.lookup(mac, vlan)
            return binding is not None and binding.ip == ip

    def add_static(self, *, port: int, vlan: int, mac: str, ip: str) -> Binding:
        with self._lock:
            self._validate_frame(vlan, mac)
            self._validate_ip(ip)
            return self._store_static(
                port=port, vlan=vlan, mac=mac, ip=ip)

    def release(self, mac: str, vlan: int) -> bool:
        with self._lock:
            if (isinstance(vlan, bool) or not isinstance(vlan, int)
                    or not _MIN_VLAN <= vlan <= _MAX_VLAN
                    or not isinstance(mac, str) or not mac.strip()):
                return False
            key = (vlan, mac)
            if key not in self._bindings:
                return False
            del self._bindings[key]
            self._sequence.pop(key, None)
            self._counters["released"] += 1
            return True

    def expire(self, now: int) -> int:
        with self._lock:
            matured = [
                key for key, binding in self._bindings.items()
                if (binding.source == "dynamic"
                    and binding.expires_at <= now)
            ]
            for key in matured:
                del self._bindings[key]
                self._sequence.pop(key, None)
            self._counters["expired"] += len(matured)
            return len(matured)

    def bindings(self) -> list[Binding]:
        with self._lock:
            return sorted(
                self._bindings.values(),
                key=lambda binding: (binding.vlan, binding.mac),
            )

    def stats(self) -> dict:
        with self._lock:
            result = {
                "trusted_ports": len(self.trusted_ports),
            }
            result.update(self._counters)
            return result

    def snapshot(self) -> dict:
        with self._lock:
            rows = []
            for binding in sorted(
                    self._bindings.values(),
                    key=lambda row: (row.vlan, row.mac)):
                rows.append({
                    "vlan": binding.vlan,
                    "mac": binding.mac,
                    "ip": binding.ip,
                    "port": binding.port,
                    "lease": binding.lease,
                    "learned_at": binding.learned_at,
                    "expires_at": binding.expires_at,
                    "source": binding.source,
                })
            return {
                "trusted_ports": sorted(self.trusted_ports),
                "bindings": rows,
                "stats": self.stats(),
                "circuit_id": self.circuit_id,
                "max_bindings": self.max_bindings,
                "lease_ttl": self.lease_ttl,
            }

    @staticmethod
    def _snapshot_int(value: object, field: str) -> int:
        if isinstance(value, bool) or not isinstance(value, int):
            raise DhcpSnoopError(
                "DHCP_SNAPSHOT_INVALID", {"field": field, "value": value})
        return value

    @classmethod
    def _snapshot_binding(cls, raw: object) -> Binding:
        if isinstance(raw, Binding):
            raw = {
                "vlan": raw.vlan,
                "mac": raw.mac,
                "ip": raw.ip,
                "port": raw.port,
                "lease": raw.lease,
                "learned_at": raw.learned_at,
                "expires_at": raw.expires_at,
                "source": raw.source,
            }
        if not isinstance(raw, dict) or any(
                field not in raw for field in _BINDING_FIELDS):
            raise DhcpSnoopError("DHCP_SNAPSHOT_INVALID",
                                 {"binding": raw})

        vlan = cls._snapshot_int(raw["vlan"], "vlan")
        port = cls._snapshot_int(raw["port"], "port")
        lease = cls._snapshot_int(raw["lease"], "lease")
        learned_at = cls._snapshot_int(raw["learned_at"], "learned_at")
        expires_at = cls._snapshot_int(raw["expires_at"], "expires_at")
        mac = raw["mac"]
        ip = raw["ip"]
        source = raw["source"]

        if not _MIN_VLAN <= vlan <= _MAX_VLAN:
            raise DhcpSnoopError("DHCP_SNAPSHOT_INVALID",
                                 {"vlan": vlan})
        if not isinstance(mac, str) or not mac.strip():
            raise DhcpSnoopError("DHCP_SNAPSHOT_INVALID", {"mac": mac})
        if not isinstance(ip, str) or not ip.strip():
            raise DhcpSnoopError("DHCP_SNAPSHOT_INVALID", {"ip": ip})
        if port < 0 or lease < 0 or learned_at < 0 or expires_at < 0:
            raise DhcpSnoopError("DHCP_SNAPSHOT_INVALID",
                                 {"binding": raw})
        if source not in ("dynamic", "static"):
            raise DhcpSnoopError("DHCP_SNAPSHOT_INVALID",
                                 {"source": source})
        if source == "static" and (lease != 0 or expires_at != 0):
            raise DhcpSnoopError("DHCP_SNAPSHOT_INVALID",
                                 {"binding": raw})

        return Binding(
            vlan=vlan,
            mac=mac,
            ip=ip,
            port=port,
            lease=lease,
            learned_at=learned_at,
            expires_at=expires_at,
            source=source,
        )

    def restore(self, state: dict) -> None:
        with self._lock:
            if not isinstance(state, dict):
                raise DhcpSnoopError("DHCP_SNAPSHOT_INVALID",
                                     {"state": state})
            if not all(field in state
                       for field in ("trusted_ports", "bindings", "stats")):
                raise DhcpSnoopError("DHCP_SNAPSHOT_INVALID",
                                     {"state": state})

            raw_trusted = state["trusted_ports"]
            if (not isinstance(raw_trusted, (list, tuple, set, frozenset))
                    or isinstance(raw_trusted, (str, bytes))):
                raise DhcpSnoopError("DHCP_SNAPSHOT_INVALID",
                                     {"trusted_ports": raw_trusted})
            trusted = set()
            for port in raw_trusted:
                trusted.add(self._snapshot_int(port, "trusted_port"))

            raw_bindings = state["bindings"]
            if not isinstance(raw_bindings, list):
                raise DhcpSnoopError("DHCP_SNAPSHOT_INVALID",
                                     {"bindings": raw_bindings})
            bindings: dict[tuple[int, str], Binding] = {}
            for raw in raw_bindings:
                binding = self._snapshot_binding(raw)
                key = (binding.vlan, binding.mac)
                if key in bindings:
                    raise DhcpSnoopError("DHCP_SNAPSHOT_INVALID",
                                         {"duplicate": key})
                bindings[key] = binding

            raw_stats = state["stats"]
            if not isinstance(raw_stats, dict):
                raise DhcpSnoopError("DHCP_SNAPSHOT_INVALID",
                                     {"stats": raw_stats})
            counters = {}
            for name in _COUNTER_NAMES:
                if name not in raw_stats:
                    raise DhcpSnoopError("DHCP_SNAPSHOT_INVALID",
                                         {"missing_counter": name})
                value = self._snapshot_int(raw_stats[name], name)
                if value < 0:
                    raise DhcpSnoopError("DHCP_SNAPSHOT_INVALID",
                                         {name: value})
                counters[name] = value

            max_bindings = self.max_bindings
            if "max_bindings" in state:
                max_bindings = self._snapshot_int(
                    state["max_bindings"], "max_bindings")
                if max_bindings < 0:
                    raise DhcpSnoopError(
                        "DHCP_SNAPSHOT_INVALID",
                        {"max_bindings": max_bindings})

            dynamic_count = sum(
                1 for binding in bindings.values()
                if binding.source == "dynamic")
            if dynamic_count > max_bindings:
                raise DhcpSnoopError(
                    "DHCP_SNAPSHOT_INVALID",
                    {"dynamic_bindings": dynamic_count,
                     "max_bindings": max_bindings})

            lease_ttl = self.lease_ttl
            if "lease_ttl" in state:
                lease_ttl = self._snapshot_int(
                    state["lease_ttl"], "lease_ttl")
                if lease_ttl < 0:
                    raise DhcpSnoopError(
                        "DHCP_SNAPSHOT_INVALID",
                        {"lease_ttl": lease_ttl})

            circuit_id = self.circuit_id
            if "circuit_id" in state:
                circuit_id = state["circuit_id"]
                if not isinstance(circuit_id, str) or not circuit_id.strip():
                    raise DhcpSnoopError(
                        "DHCP_SNAPSHOT_INVALID",
                        {"circuit_id": circuit_id})

            sequence = {}
            next_sequence = 0
            for binding in sorted(
                    bindings.values(),
                    key=lambda row: (row.learned_at, row.vlan, row.mac)):
                if binding.source == "dynamic":
                    sequence[(binding.vlan, binding.mac)] = next_sequence
                    next_sequence += 1

            self.trusted_ports = trusted
            self._bindings = bindings
            self._sequence = sequence
            self._next_sequence = next_sequence
            self._counters = counters
            self.max_bindings = max_bindings
            self.lease_ttl = lease_ttl
            self.circuit_id = circuit_id
