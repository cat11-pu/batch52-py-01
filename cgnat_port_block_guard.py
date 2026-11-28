"""CGNAT port block allocation and five-tuple mapping ledger."""

from __future__ import annotations

import threading
from dataclasses import dataclass

PORT_START = 1024
PORT_END = 65535


class CgnatError(ValueError):
    """Raised when an allocation or mapping request is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class PortBlock:
    user: str
    public_ip: str
    start: int
    end: int
    created_at: int
    reserved_until: int


@dataclass(frozen=True)
class FlowMapping:
    user: str
    private_ip: str
    private_port: int
    remote_ip: str
    remote_port: int
    protocol: str
    public_ip: str
    public_port: int
    created_at: int
    expires_at: int


class CgnatPortBlockAllocator:
    """Per-subscriber port block allocator with a reverse lookup ledger."""

    def __init__(self, *, public_ips=("203.0.113.1",), block_size: int = 512,
                 max_blocks_per_user: int = 4, mapping_ttl: int = 300,
                 quota_ttl: int = 600, time_wait: int = 120) -> None:
        self.public_ips = tuple(public_ips)
        self.block_size = block_size
        self.max_blocks_per_user = max_blocks_per_user
        self.mapping_ttl = mapping_ttl
        self.quota_ttl = quota_ttl
        self.time_wait = time_wait
        self._lock = threading.RLock()

    def allocate(self, user: str, *, private_ip: str, now: int = 0) -> PortBlock:
        raise NotImplementedError

    def extend(self, user: str, *, private_ip: str, now: int = 0) -> PortBlock:
        raise NotImplementedError

    def blocks_of(self, user: str) -> list[PortBlock]:
        raise NotImplementedError

    def map_flow(self, user: str, *, private_ip: str, private_port: int,
                 remote_ip: str, remote_port: int, protocol: str = "tcp",
                 now: int = 0) -> FlowMapping:
        raise NotImplementedError

    def release_flow(self, user: str, *, private_ip: str, private_port: int,
                     remote_ip: str, remote_port: int, protocol: str = "tcp",
                     now: int = 0) -> bool:
        raise NotImplementedError

    def reverse_lookup(self, public_ip: str, public_port: int, at: int) -> str | None:
        raise NotImplementedError

    def expire(self, now: int) -> int:
        raise NotImplementedError

    def release_user(self, user: str, *, now: int = 0) -> int:
        raise NotImplementedError

    def purge_quota(self, now: int) -> int:
        raise NotImplementedError

    def users(self) -> list[str]:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError
