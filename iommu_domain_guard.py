"""IOMMU group and DMA domain allocation: whole-group binding, reservation windows, hotplug."""

from __future__ import annotations

import threading
from dataclasses import dataclass

PAGE_SIZE = 4096
MAX_IOVA = 1 << 40
PROTECTIONS = ("r", "w", "rw", "rwx")
SNAPSHOT_VERSION = 1


class IommuError(ValueError):
    """Raised when a group or mapping request is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class DeviceSpec:
    device_id: str
    reserved: tuple[tuple[int, int], ...] = ()


@dataclass(frozen=True)
class GroupState:
    group_id: int
    devices: tuple[str, ...]
    domain_id: int | None
    reserved: tuple[tuple[str, int, int], ...]


@dataclass(frozen=True)
class DomainState:
    domain_id: int
    group_id: int
    devices: tuple[str, ...]
    mapping_count: int


@dataclass(frozen=True)
class Mapping:
    domain_id: int
    device_id: str
    iova: int
    length: int
    prot: str


class IommuDomainGuard:
    """Bind IOMMU groups to DMA domains and track per-device IOVA mappings."""

    def __init__(self, *, max_domains: int = 64,
                 max_mappings_per_domain: int = 256) -> None:
        self.max_domains = max_domains
        self.max_mappings_per_domain = max_mappings_per_domain
        self._lock = threading.RLock()
        self._groups: dict[int, dict] = {}
        self._domains: dict[int, dict] = {}
        self._counters = {"allocations": 0, "releases": 0, "mappings": 0,
                          "hotplug_removals": 0, "hotplug_adds": 0}

    def register_group(self, group_id: int, devices) -> GroupState:
        raise NotImplementedError

    def unregister_group(self, group_id: int) -> GroupState:
        raise NotImplementedError

    def group_state(self, group_id: int) -> GroupState:
        raise NotImplementedError

    def groups(self) -> tuple[GroupState, ...]:
        raise NotImplementedError

    def assign_domain(self, group_id: int, *, devices=None) -> DomainState:
        raise NotImplementedError

    def release_domain(self, domain_id: int) -> int:
        raise NotImplementedError

    def domain(self, domain_id: int) -> DomainState:
        raise NotImplementedError

    def domains(self) -> tuple[DomainState, ...]:
        raise NotImplementedError

    def map_range(self, domain_id: int, device_id: str, iova: int, length: int, *,
                  prot: str = "rw") -> Mapping:
        raise NotImplementedError

    def unmap_range(self, domain_id: int, device_id: str, iova: int,
                    length: int) -> Mapping:
        raise NotImplementedError

    def mappings(self, domain_id: int, *,
                 device_id: str | None = None) -> tuple[Mapping, ...]:
        raise NotImplementedError

    def hotplug_add(self, device_id: str) -> GroupState:
        raise NotImplementedError

    def hotplug_remove(self, device_id: str) -> GroupState:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
