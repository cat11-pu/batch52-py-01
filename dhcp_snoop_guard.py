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

    def set_trusted(self, port: int, trusted: bool) -> None:
        raise NotImplementedError

    def is_trusted(self, port: int) -> bool:
        raise NotImplementedError

    def rewrite_option82(self, incoming: dict | None) -> dict:
        raise NotImplementedError

    def learn_binding(self, *, port: int, vlan: int, mac: str, ip: str,
                      lease: int = 0, now: int = 0,
                      source: str = "dynamic") -> Binding:
        raise NotImplementedError

    def process(self, *, port: int, vlan: int, mac: str, msg_type: str,
                ip: str | None = None, lease: int = 0,
                now: int = 0) -> Verdict:
        raise NotImplementedError

    def lookup(self, mac: str, vlan: int) -> Binding | None:
        raise NotImplementedError

    def check_ip(self, mac: str, vlan: int, ip: str) -> bool:
        raise NotImplementedError

    def add_static(self, *, port: int, vlan: int, mac: str, ip: str) -> Binding:
        raise NotImplementedError

    def release(self, mac: str, vlan: int) -> bool:
        raise NotImplementedError

    def expire(self, now: int) -> int:
        raise NotImplementedError

    def bindings(self) -> list[Binding]:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError
