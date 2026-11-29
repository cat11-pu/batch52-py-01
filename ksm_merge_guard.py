"""Tenant-scoped page merge guard: merge keys, eligibility, shared accounting and splits."""

from __future__ import annotations

import hashlib
import re
import threading
from dataclasses import dataclass

PAGE_SIZE = 4096
SNAPSHOT_VERSION = 1
PROTECTION_TOKENS = ("r", "w", "x", "s")
VMA_FLAG_TOKENS = ("anon", "growsdown", "heap", "stack")
TENANT_NAME_RE = re.compile(r"[A-Za-z0-9._-]{1,64}\Z")
SNAPSHOT_STAT_FIELDS = (
    "tenants",
    "inserts",
    "merges",
    "refused",
    "splits",
    "writes",
    "shared_pages",
    "saved_bytes",
    "restores",
)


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


@dataclass
class _Page:
    tenant: str
    address: int
    digest: str
    protection: str
    vma_flags: tuple[str, ...]
    can_fork: bool
    locked: bool
    group_key: MergeKey | None = None


class KsmMergeGuard:
    """Own the per-tenant merge switch, merge keys, shared page accounting and snapshots."""

    def __init__(self, *, page_size: int = PAGE_SIZE, max_tenants: int = 32) -> None:
        if not isinstance(page_size, int) or isinstance(page_size, bool) or page_size <= 0:
            raise KsmError("KSM_REQUEST_INVALID", "page_size must be a positive integer")
        if not isinstance(max_tenants, int) or isinstance(max_tenants, bool) or max_tenants < 0:
            raise KsmError("KSM_REQUEST_INVALID", "max_tenants must be a non-negative integer")
        self.page_size = page_size
        self.max_tenants = max_tenants
        self._lock = threading.RLock()
        self._tenants: dict[str, dict] = {}
        self._groups: dict[MergeKey, set[int]] = {}
        self._counters = {
            "inserts": 0,
            "merges": 0,
            "refused": 0,
            "splits": 0,
            "writes": 0,
            "restores": 0,
        }

    def register_tenant(self, tenant: str) -> TenantState:
        with self._lock:
            if not self._valid_tenant_name(tenant):
                raise KsmError("KSM_TENANT_INVALID", tenant)
            if tenant in self._tenants:
                raise KsmError("KSM_TENANT_EXISTS", tenant)
            if len(self._tenants) >= self.max_tenants:
                raise KsmError("KSM_CAPACITY_EXCEEDED", self.max_tenants)
            self._tenants[tenant] = {"merging": True, "pages": {}}
            return self._tenant_state_unlocked(tenant)

    def tenants(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(sorted(self._tenants))

    def tenant_state(self, tenant: str) -> TenantState:
        with self._lock:
            self._require_tenant(tenant)
            return self._tenant_state_unlocked(tenant)

    def set_merging(self, tenant: str, enabled: bool) -> TenantState:
        with self._lock:
            self._require_tenant(tenant)
            if not isinstance(enabled, bool):
                raise KsmError("KSM_REQUEST_INVALID", "enabled must be a boolean")
            self._tenants[tenant]["merging"] = enabled
            return self._tenant_state_unlocked(tenant)

    def merge_key(self, tenant: str, *, content: bytes, protection: str,
                  vma_flags=()) -> MergeKey:
        with self._lock:
            self._require_tenant(tenant)
            return self._make_merge_key(tenant, content, protection, vma_flags)

    def merge_page(self, tenant: str, address: int, *, content: bytes, protection: str,
                   vma_flags=(), can_fork: bool = True,
                   locked: bool = False) -> MergeOutcome:
        with self._lock:
            try:
                self._require_tenant(tenant)
                self._validate_address(address)
                key = self._make_merge_key(tenant, content, protection, vma_flags)
                if not isinstance(can_fork, bool):
                    raise KsmError("KSM_REQUEST_INVALID", "can_fork must be a boolean")
                if not isinstance(locked, bool):
                    raise KsmError("KSM_REQUEST_INVALID", "locked must be a boolean")
                if not self._tenants[tenant]["merging"]:
                    raise KsmError("KSM_MERGING_DISABLED", tenant)

                pages = self._tenants[tenant]["pages"]
                existing = pages.get(address)
                if existing is not None:
                    if (
                        existing.digest != key.digest
                        or existing.protection != key.protection
                        or existing.vma_flags != key.vma_flags
                        or existing.can_fork is not can_fork
                        or existing.locked is not locked
                    ):
                        raise KsmError("KSM_PAGE_CONFLICT", address)
                    size = self._group_size(existing)
                    return MergeOutcome(
                        tenant=tenant,
                        address=address,
                        digest=existing.digest,
                        status="UNCHANGED",
                        group_size=size,
                        saved_bytes=self._tenant_saved_bytes(tenant),
                    )

                page = _Page(
                    tenant=tenant,
                    address=address,
                    digest=key.digest,
                    protection=key.protection,
                    vma_flags=key.vma_flags,
                    can_fork=can_fork,
                    locked=locked,
                )
                pages[address] = page

                if can_fork and not locked:
                    page.group_key = key
                    members = self._groups.get(key)
                    if members is None:
                        self._groups[key] = {address}
                        self._counters["inserts"] += 1
                        status = "INSERTED"
                    else:
                        members.add(address)
                        self._counters["merges"] += 1
                        status = "MERGED"
                else:
                    self._counters["inserts"] += 1
                    status = "INSERTED"

                return MergeOutcome(
                    tenant=tenant,
                    address=address,
                    digest=page.digest,
                    status=status,
                    group_size=self._group_size(page),
                    saved_bytes=self._tenant_saved_bytes(tenant),
                )
            except KsmError:
                self._counters["refused"] += 1
                raise

    def unmerge_page(self, tenant: str, address: int) -> UnmergeOutcome:
        with self._lock:
            self._require_tenant(tenant)
            page = self._require_page(tenant, address)
            was_shared = self._group_size(page) > 1
            if was_shared:
                self._counters["splits"] += 1
            self._remove_page(page)
            return UnmergeOutcome(
                tenant=tenant,
                address=address,
                digest=page.digest,
                was_shared=was_shared,
                freed_bytes=self.page_size if was_shared else 0,
                saved_bytes=self._tenant_saved_bytes(tenant),
            )

    def handle_write(self, tenant: str, address: int, *,
                     content: bytes | None = None) -> WriteOutcome:
        with self._lock:
            self._require_tenant(tenant)
            page = self._require_page(tenant, address)
            if content is not None and not isinstance(content, bytes):
                raise KsmError("KSM_REQUEST_INVALID", "content must be bytes")

            self._counters["writes"] += 1
            if content is None:
                return WriteOutcome(
                    tenant=tenant,
                    address=address,
                    digest=page.digest,
                    status="UNCHANGED",
                    split=False,
                    freed_bytes=0,
                    saved_bytes=self._tenant_saved_bytes(tenant),
                )

            split = self._group_size(page) > 1
            freed_bytes = 0
            if split:
                self._counters["splits"] += 1
                freed_bytes = self.page_size

            self._detach_page(page)
            page.digest = hashlib.sha256(content).hexdigest()
            return WriteOutcome(
                tenant=tenant,
                address=address,
                digest=page.digest,
                status="UPDATED",
                split=split,
                freed_bytes=freed_bytes,
                saved_bytes=self._tenant_saved_bytes(tenant),
            )

    def page(self, tenant: str, address: int) -> PageRecord:
        with self._lock:
            self._require_tenant(tenant)
            return self._page_record(self._require_page(tenant, address))

    def pages(self, tenant: str) -> tuple[PageRecord, ...]:
        with self._lock:
            self._require_tenant(tenant)
            pages = self._tenants[tenant]["pages"]
            return tuple(self._page_record(pages[address]) for address in sorted(pages))

    def snapshot(self) -> dict:
        with self._lock:
            tenants = {}
            for tenant in sorted(self._tenants):
                data = self._tenants[tenant]
                page_rows = []
                for address in sorted(data["pages"]):
                    page = data["pages"][address]
                    page_rows.append({
                        "address": page.address,
                        "digest": page.digest,
                        "protection": page.protection,
                        "vma_flags": list(page.vma_flags),
                        "can_fork": page.can_fork,
                        "locked": page.locked,
                    })
                tenants[tenant] = {
                    "tenant": tenant,
                    "merging": data["merging"],
                    "pages": page_rows,
                }
            return {
                "version": SNAPSHOT_VERSION,
                "tenants": tenants,
                "stats": self._stats_unlocked(),
            }

    def restore(self, state: dict) -> None:
        with self._lock:
            tenants, groups, counters = self._parse_snapshot(state)
            counters["restores"] += 1
            self._tenants = tenants
            self._groups = groups
            self._counters = counters

    def stats(self) -> dict:
        with self._lock:
            return self._stats_unlocked()

    @staticmethod
    def _valid_tenant_name(tenant: object) -> bool:
        return isinstance(tenant, str) and TENANT_NAME_RE.fullmatch(tenant) is not None

    def _require_tenant(self, tenant: str) -> None:
        if tenant not in self._tenants:
            raise KsmError("KSM_UNKNOWN_TENANT", tenant)

    @staticmethod
    def _validate_address(address: object) -> None:
        if not isinstance(address, int) or isinstance(address, bool) or address < 0:
            raise KsmError("KSM_REQUEST_INVALID", "address must be a non-negative integer")

    @staticmethod
    def _canonical_protection(protection: object) -> str:
        if not isinstance(protection, str) or not protection:
            raise KsmError("KSM_REQUEST_INVALID", "protection must be a non-empty string")
        if any(token not in PROTECTION_TOKENS for token in protection):
            raise KsmError("KSM_REQUEST_INVALID", "protection contains an unknown token")
        return "".join(token for token in PROTECTION_TOKENS if token in protection)

    @staticmethod
    def _canonical_vma_flags(vma_flags: object) -> tuple[str, ...]:
        if isinstance(vma_flags, (str, bytes)) or vma_flags is None:
            raise KsmError("KSM_REQUEST_INVALID", "vma_flags must be an iterable of flags")
        try:
            flags = tuple(vma_flags)
        except TypeError as exc:
            raise KsmError("KSM_REQUEST_INVALID", "vma_flags must be iterable") from exc
        if any(not isinstance(flag, str) or flag not in VMA_FLAG_TOKENS for flag in flags):
            raise KsmError("KSM_REQUEST_INVALID", "vma_flags contains an unknown flag")
        return tuple(sorted(set(flags)))

    def _make_merge_key(self, tenant: str, content: object, protection: object,
                        vma_flags: object) -> MergeKey:
        if not isinstance(content, bytes):
            raise KsmError("KSM_REQUEST_INVALID", "content must be bytes")
        canonical_protection = self._canonical_protection(protection)
        canonical_flags = self._canonical_vma_flags(vma_flags)
        return MergeKey(
            tenant=tenant,
            digest=hashlib.sha256(content).hexdigest(),
            protection=canonical_protection,
            vma_flags=canonical_flags,
        )

    def _group_size(self, page: _Page) -> int:
        if page.group_key is None:
            return 1
        members = self._groups.get(page.group_key)
        if members is None or page.address not in members:
            return 1
        return len(members)

    def _page_record(self, page: _Page) -> PageRecord:
        size = self._group_size(page)
        return PageRecord(
            tenant=page.tenant,
            address=page.address,
            digest=page.digest,
            protection=page.protection,
            vma_flags=page.vma_flags,
            can_fork=page.can_fork,
            locked=page.locked,
            shared=size > 1,
            group_size=size,
        )

    def _require_page(self, tenant: str, address: int) -> _Page:
        pages = self._tenants[tenant]["pages"]
        page = pages.get(address)
        if page is None:
            raise KsmError("KSM_UNKNOWN_PAGE", address)
        return page

    def _remove_page(self, page: _Page) -> None:
        pages = self._tenants[page.tenant]["pages"]
        pages.pop(page.address, None)
        self._detach_page(page)

    def _detach_page(self, page: _Page) -> None:
        if page.group_key is not None:
            members = self._groups.get(page.group_key)
            if members is not None:
                members.discard(page.address)
                if not members:
                    self._groups.pop(page.group_key, None)
            page.group_key = None

    def _tenant_saved_bytes(self, tenant: str) -> int:
        pages = self._tenants[tenant]["pages"]
        saved = 0
        seen = set()
        for page in pages.values():
            if page.group_key is None:
                continue
            if page.group_key in seen:
                continue
            seen.add(page.group_key)
            members = self._groups.get(page.group_key)
            if members is not None and len(members) > 1:
                saved += (len(members) - 1) * self.page_size
        return saved

    def _tenant_page_counts(self, tenant: str) -> tuple[int, int, int]:
        pages = self._tenants[tenant]["pages"]
        shared = 0
        for page in pages.values():
            if self._group_size(page) > 1:
                shared += 1
        return len(pages), shared, len(pages) - shared

    def _tenant_state_unlocked(self, tenant: str) -> TenantState:
        pages, shared, exclusive = self._tenant_page_counts(tenant)
        return TenantState(
            tenant=tenant,
            merging=self._tenants[tenant]["merging"],
            pages=pages,
            shared_pages=shared,
            exclusive_pages=exclusive,
            saved_bytes=self._tenant_saved_bytes(tenant),
        )

    def _stats_unlocked(self) -> dict:
        shared_pages = 0
        saved_bytes = 0
        for members in self._groups.values():
            if len(members) > 1:
                shared_pages += len(members)
                saved_bytes += (len(members) - 1) * self.page_size
        return {
            "tenants": len(self._tenants),
            "inserts": self._counters["inserts"],
            "merges": self._counters["merges"],
            "refused": self._counters["refused"],
            "splits": self._counters["splits"],
            "writes": self._counters["writes"],
            "shared_pages": shared_pages,
            "saved_bytes": saved_bytes,
            "restores": self._counters["restores"],
        }

    @staticmethod
    def _snapshot_invalid(detail: object) -> KsmError:
        return KsmError("KSM_SNAPSHOT_INVALID", detail)

    @staticmethod
    def _snapshot_bool(value: object) -> bool:
        if not isinstance(value, bool):
            raise KsmMergeGuard._snapshot_invalid("expected a boolean")
        return value

    def _parse_snapshot(self, state: object) -> tuple[dict[str, dict], dict[MergeKey, set[int]], dict]:
        if not isinstance(state, dict):
            raise self._snapshot_invalid("snapshot must be a dict")
        version = state.get("version")
        if not isinstance(version, int) or isinstance(version, bool) or version != SNAPSHOT_VERSION:
            raise self._snapshot_invalid("unsupported snapshot version")

        raw_tenants = state.get("tenants")
        if not isinstance(raw_tenants, dict):
            raise self._snapshot_invalid("tenants must be a dict")
        if len(raw_tenants) > self.max_tenants:
            raise self._snapshot_invalid("tenant capacity exceeded")

        raw_stats = state.get("stats")
        if not isinstance(raw_stats, dict):
            raise self._snapshot_invalid("stats must be a dict")
        counters = {}
        for field in SNAPSHOT_STAT_FIELDS:
            if field not in raw_stats:
                raise self._snapshot_invalid("missing stats field: %s" % field)
            value = raw_stats[field]
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                raise self._snapshot_invalid("invalid stats field: %s" % field)
            if field not in ("tenants", "shared_pages", "saved_bytes"):
                counters[field] = value

        tenants: dict[str, dict] = {}
        groups: dict[MergeKey, set[int]] = {}
        for tenant, raw_tenant in raw_tenants.items():
            if not self._valid_tenant_name(tenant):
                raise self._snapshot_invalid("invalid tenant name")
            if not isinstance(raw_tenant, dict) or raw_tenant.get("tenant") != tenant:
                raise self._snapshot_invalid("invalid tenant record")
            if "merging" not in raw_tenant:
                raise self._snapshot_invalid("missing tenant merging state")
            merging = self._snapshot_bool(raw_tenant["merging"])
            raw_pages = raw_tenant.get("pages")
            if not isinstance(raw_pages, list):
                raise self._snapshot_invalid("tenant pages must be a list")

            pages: dict[int, _Page] = {}
            for raw_page in raw_pages:
                if not isinstance(raw_page, dict):
                    raise self._snapshot_invalid("page record must be a dict")
                required = (
                    "address",
                    "digest",
                    "protection",
                    "vma_flags",
                    "can_fork",
                    "locked",
                )
                if any(field not in raw_page for field in required):
                    raise self._snapshot_invalid("missing page field")

                address = raw_page["address"]
                if not isinstance(address, int) or isinstance(address, bool) or address < 0:
                    raise self._snapshot_invalid("invalid page address")
                if address in pages:
                    raise self._snapshot_invalid("duplicate page address")

                digest = raw_page["digest"]
                if not isinstance(digest, str) or len(digest) != 64:
                    raise self._snapshot_invalid("invalid page digest")
                try:
                    protection = self._canonical_protection(raw_page["protection"])
                except KsmError as exc:
                    raise self._snapshot_invalid("invalid page protection") from exc
                if not isinstance(raw_page["vma_flags"], (list, tuple)):
                    raise self._snapshot_invalid("page vma_flags must be a list or tuple")
                try:
                    vma_flags = self._canonical_vma_flags(raw_page["vma_flags"])
                except KsmError as exc:
                    raise self._snapshot_invalid("invalid page vma_flags") from exc
                can_fork = self._snapshot_bool(raw_page["can_fork"])
                locked = self._snapshot_bool(raw_page["locked"])

                page = _Page(
                    tenant=tenant,
                    address=address,
                    digest=digest,
                    protection=protection,
                    vma_flags=vma_flags,
                    can_fork=can_fork,
                    locked=locked,
                )
                pages[address] = page
                if can_fork and not locked:
                    key = MergeKey(
                        tenant=tenant,
                        digest=digest,
                        protection=protection,
                        vma_flags=vma_flags,
                    )
                    page.group_key = key
                    groups.setdefault(key, set()).add(address)

            tenants[tenant] = {"merging": merging, "pages": pages}

        return tenants, groups, counters
