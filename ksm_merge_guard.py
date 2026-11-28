"""Tenant-scoped page merge guard: merge keys, eligibility, shared accounting and splits."""

from __future__ import annotations

import threading
from dataclasses import dataclass

PAGE_SIZE = 4096
SNAPSHOT_VERSION = 1
PROTECTION_TOKENS = ("r", "w", "x", "s")
VMA_FLAG_TOKENS = ("anon", "growsdown", "heap", "stack")


class KsmError(ValueError):
    """Raised when a page merge request is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class TenantState:
    tenant: str
    merging: bool
    pages: int
    shared_pages: int
    exclusive_pages: int
    saved_bytes: int


@dataclass(frozen=True)
class MergeKey:
    tenant: str
    digest: str
    protection: str
    vma_flags: tuple[str, ...]


@dataclass(frozen=True)
class PageRecord:
    tenant: str
    address: int
    digest: str
    protection: str
    vma_flags: tuple[str, ...]
    can_fork: bool
    locked: bool
    shared: bool
    group_size: int


@dataclass(frozen=True)
class MergeOutcome:
    tenant: str
    address: int
    digest: str
    status: str
    group_size: int
    saved_bytes: int


@dataclass(frozen=True)
class UnmergeOutcome:
    tenant: str
    address: int
    digest: str
    was_shared: bool
    freed_bytes: int
    saved_bytes: int


@dataclass(frozen=True)
class WriteOutcome:
    tenant: str
    address: int
    digest: str
    status: str
    split: bool
    freed_bytes: int
    saved_bytes: int


class KsmMergeGuard:
    """Own the per-tenant merge switch, merge keys, shared page accounting and snapshots."""

    def __init__(self, *, page_size: int = PAGE_SIZE, max_tenants: int = 32) -> None:
        self.page_size = page_size
        self.max_tenants = max_tenants
        self._lock = threading.RLock()
        self._tenants: dict[str, dict] = {}
        self._counters = {
            "inserts": 0,
            "merges": 0,
            "refused": 0,
            "splits": 0,
            "writes": 0,
            "restores": 0,
        }

    def register_tenant(self, tenant: str) -> TenantState:
        raise NotImplementedError

    def tenants(self) -> tuple[str, ...]:
        raise NotImplementedError

    def tenant_state(self, tenant: str) -> TenantState:
        raise NotImplementedError

    def set_merging(self, tenant: str, enabled: bool) -> TenantState:
        raise NotImplementedError

    def merge_key(self, tenant: str, *, content: bytes, protection: str,
                  vma_flags=()) -> MergeKey:
        raise NotImplementedError

    def merge_page(self, tenant: str, address: int, *, content: bytes, protection: str,
                   vma_flags=(), can_fork: bool = True,
                   locked: bool = False) -> MergeOutcome:
        raise NotImplementedError

    def unmerge_page(self, tenant: str, address: int) -> UnmergeOutcome:
        raise NotImplementedError

    def handle_write(self, tenant: str, address: int, *,
                     content: bytes | None = None) -> WriteOutcome:
        raise NotImplementedError

    def page(self, tenant: str, address: int) -> PageRecord:
        raise NotImplementedError

    def pages(self, tenant: str) -> tuple[PageRecord, ...]:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError
