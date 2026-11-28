"""Fibre Channel zoning guard: WWN membership, atomic zone set activation, default zone."""

from __future__ import annotations

import threading
from dataclasses import dataclass

ROLE_INITIATOR = "initiator"
ROLE_TARGET = "target"
ROLE_BOTH = "both"

POLICY_DENY = "deny"
POLICY_ALLOW = "allow"

SNAPSHOT_VERSION = 1


class FcError(ValueError):
    """Raised when a zoning operation or an activation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class PortInfo:
    wwn: str
    role: str


@dataclass(frozen=True)
class Zone:
    name: str
    members: tuple[str, ...]


@dataclass(frozen=True)
class ZoneSet:
    name: str
    zones: tuple[str, ...]


class FcZoneGuard:
    """Maintain Fibre Channel zones, zone sets and the currently enforced configuration."""

    def __init__(self, *, default_zone_policy: str = POLICY_DENY,
                 max_zones: int = 64, max_members_per_zone: int = 32) -> None:
        self.default_zone_policy = default_zone_policy
        self.max_zones = max_zones
        self.max_members_per_zone = max_members_per_zone
        self._lock = threading.RLock()

    def register_port(self, wwn: str, role: str) -> PortInfo:
        raise NotImplementedError

    def port_info(self, wwn: str) -> PortInfo | None:
        raise NotImplementedError

    def add_zone(self, name: str, members=()) -> Zone:
        raise NotImplementedError

    def remove_zone(self, name: str) -> bool:
        raise NotImplementedError

    def add_member(self, zone: str, wwn: str) -> int:
        raise NotImplementedError

    def remove_member(self, zone: str, wwn: str) -> bool:
        raise NotImplementedError

    def zone(self, name: str) -> Zone:
        raise NotImplementedError

    def zone_names(self) -> tuple[str, ...]:
        raise NotImplementedError

    def create_zone_set(self, name: str, zones) -> ZoneSet:
        raise NotImplementedError

    def zone_set(self, name: str) -> ZoneSet:
        raise NotImplementedError

    def activate_zone_set(self, name: str) -> str:
        raise NotImplementedError

    def rollback(self) -> str | None:
        raise NotImplementedError

    def active_zone_set(self) -> str | None:
        raise NotImplementedError

    def set_default_zone(self, policy: str) -> None:
        raise NotImplementedError

    def visible_targets(self, wwn: str) -> tuple[str, ...]:
        raise NotImplementedError

    def set_lun_mask(self, initiator: str, target: str, luns) -> tuple[int, ...]:
        raise NotImplementedError

    def lun_mask_for(self, initiator: str, target: str) -> tuple[int, ...]:
        raise NotImplementedError

    def reboot(self) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError
