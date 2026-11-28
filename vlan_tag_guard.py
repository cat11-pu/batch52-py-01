"""VLAN tag admission guard for switch ports.

Checks tag depth, the allowed VLAN list, native VLAN consistency and emits
egress tagging per port mode.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass

PORT_MODES = ("access", "trunk")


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

    def configure_port(self, port: int, *, mode: str, pvid: int,
                       allowed=()) -> PortPolicy:
        raise NotImplementedError

    def port_config(self, port: int) -> PortPolicy:
        raise NotImplementedError

    def set_allowed(self, port: int, vlans) -> PortPolicy:
        raise NotImplementedError

    def set_pvid(self, port: int, pvid: int) -> int:
        raise NotImplementedError

    def admit_frame(self, port: int, tags) -> Verdict:
        raise NotImplementedError

    def egress_tags(self, port: int, vlan: int) -> tuple[int, ...]:
        raise NotImplementedError

    def learn_mac(self, port: int, mac: str, vlan: int, now: int = 0) -> None:
        raise NotImplementedError

    def learned_macs(self, port: int) -> list[tuple[str, int]]:
        raise NotImplementedError

    def open_session(self, port: int, session_id: str, vlan: int) -> None:
        raise NotImplementedError

    def sessions_for(self, port: int) -> list[str]:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError
