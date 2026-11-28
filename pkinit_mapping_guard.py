"""Smart-card certificate to account mapping: strong SID rules before UPN fallback."""

from __future__ import annotations

import copy
import threading
import time
from collections import OrderedDict, deque
from dataclasses import dataclass

STRONG_KINDS = ("issuer_serial", "sha1", "sha256")
SMARTCARD_EKU = "1.3.6.1.4.1.311.20.2.2"

_SNAPSHOT_VERSION = 1
_MAX_MAPPING_RULES = 65_536
_MAX_CONFLICT_RECORDS = 256
_STAT_KEYS = ("mapped", "refused", "cached", "cache_evictions")


class PkinitError(ValueError):
    """Raised when a mapping rule or a restored snapshot is invalid."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Certificate:
    fingerprint: str
    tenant: str
    issuer: str
    serial: str
    san_upn: str | None
    public_key_sha1: str
    public_key_sha256: str
    not_before: int
    not_after: int
    ekus: tuple[str, ...] = ()


@dataclass(frozen=True)
class MappingRule:
    kind: str
    value: str
    account: str


@dataclass(frozen=True)
class MappingResult:
    account: str | None
    matched_by: str | None
    cached: bool
    code: str


@dataclass(frozen=True)
class _CacheEntry:
    version: int
    tenant: str
    result: MappingResult


def _nonempty_text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


class PkinitMappingGuard:
    """Resolve client certificates to exactly one directory account."""

    def __init__(self, *, cache_capacity: int = 128, clock=None) -> None:
        self.cache_capacity = max(0, int(cache_capacity))
        self._clock = clock
        self._lock = threading.RLock()
        self._strong: dict[str, OrderedDict[tuple[str, str], MappingRule]] = {}
        self._upn: dict[str, OrderedDict[str, MappingRule]] = {}
        self._policies: dict[str, bool] = {}
        self._directory_version = 1
        self._cache: OrderedDict[str, _CacheEntry] = OrderedDict()
        self._stats = {key: 0 for key in _STAT_KEYS}
        self._conflicts: deque[dict] = deque(maxlen=_MAX_CONFLICT_RECORDS)
        self._rule_order: OrderedDict[tuple, None] = OrderedDict()
        self._revocation_source = None

    def add_strong_mapping(self, tenant: str, kind: str, value: str, account: str) -> MappingRule:
        if not _nonempty_text(tenant):
            raise PkinitError("invalid_request", "tenant")
        if kind not in STRONG_KINDS:
            raise PkinitError("invalid_request", "kind")
        if not _nonempty_text(value):
            raise PkinitError("invalid_request", "value")
        if not _nonempty_text(account):
            raise PkinitError("invalid_request", "account")

        with self._lock:
            rule = MappingRule(kind=kind, value=value, account=account)
            per_tenant = self._strong.get(tenant)
            if per_tenant is None:
                per_tenant = OrderedDict()
                self._strong[tenant] = per_tenant

            key = (kind, value)
            token = ("strong", tenant, kind, value)
            if key in per_tenant:
                per_tenant[key] = rule
                self._rule_order.move_to_end(token)
            else:
                self._make_rule_room_locked()
                per_tenant[key] = rule
                self._rule_order[token] = None

            self._clear_cache_locked()
            return rule

    def add_upn_mapping(self, tenant: str, upn: str, account: str) -> MappingRule:
        if not _nonempty_text(tenant):
            raise PkinitError("invalid_request", "tenant")
        if not _nonempty_text(upn):
            raise PkinitError("invalid_request", "upn")
        if not _nonempty_text(account):
            raise PkinitError("invalid_request", "account")

        with self._lock:
            rule = MappingRule(kind="upn", value=upn, account=account)
            per_tenant = self._upn.get(tenant)
            if per_tenant is None:
                per_tenant = OrderedDict()
                self._upn[tenant] = per_tenant

            token = ("upn", tenant, upn)
            if upn in per_tenant:
                per_tenant[upn] = rule
                self._rule_order.move_to_end(token)
            else:
                self._make_rule_room_locked()
                per_tenant[upn] = rule
                self._rule_order[token] = None

            self._clear_cache_locked()
            return rule

    def set_tenant_upn_fallback(self, tenant: str, enabled: bool) -> None:
        if not _nonempty_text(tenant):
            raise PkinitError("invalid_request", "tenant")
        if not isinstance(enabled, bool):
            raise PkinitError("invalid_request", "enabled")

        with self._lock:
            self._policies[tenant] = enabled
            self._clear_cache_locked()

    def set_revocation_source(self, checker) -> None:
        if checker is not None and not callable(checker):
            raise PkinitError("invalid_request", "checker")

        with self._lock:
            self._revocation_source = checker
            self._clear_cache_locked()

    def map_certificate(self, cert: Certificate, now=None) -> MappingResult:
        try:
            current = int(now) if now is not None else _epoch(self._clock)
        except (TypeError, ValueError, OverflowError):
            with self._lock:
                return self._refuse_locked("invalid_request")

        with self._lock:
            problem = self._certificate_problem(cert, current)
            if problem is not None:
                return self._refuse_locked(problem)

            revocations = self._revocation_source
            if revocations is not None:
                try:
                    revoked = bool(revocations(cert))
                except Exception:
                    return self._refuse_locked("revocation_unavailable")
                if revoked:
                    return self._refuse_locked("certificate_revoked")

            entry = self._cache.get(cert.fingerprint)
            if (
                entry is not None
                and entry.version == self._directory_version
                and entry.tenant == cert.tenant
            ):
                self._cache.move_to_end(cert.fingerprint)
                self._stats["cached"] += 1
                cached = entry.result
                return MappingResult(
                    account=cached.account,
                    matched_by=cached.matched_by,
                    cached=True,
                    code=cached.code,
                )

            result = self._resolve_locked(cert, current)
            self._cache_result_locked(cert.fingerprint, cert.tenant, result)
            if result.code == "ok":
                self._stats["mapped"] += 1
            else:
                self._stats["refused"] += 1
            return result

    def directory_version(self) -> int:
        with self._lock:
            return self._directory_version

    def bump_directory_version(self) -> int:
        with self._lock:
            self._directory_version += 1
            self._clear_cache_locked()
            return self._directory_version

    def invalidate_cache(self) -> int:
        with self._lock:
            return self._clear_cache_locked()

    def conflicts(self) -> list[dict]:
        with self._lock:
            return copy.deepcopy(list(self._conflicts))

    def snapshot(self) -> dict:
        with self._lock:
            strong = {
                tenant: [
                    {"kind": rule.kind, "value": rule.value, "account": rule.account}
                    for rule in rules.values()
                ]
                for tenant, rules in self._strong.items()
            }
            upn = {
                tenant: {name: rule.account for name, rule in rules.items()}
                for tenant, rules in self._upn.items()
            }
            cache = {
                fingerprint: {
                    "version": entry.version,
                    "tenant": entry.tenant,
                    "account": entry.result.account,
                    "matched_by": entry.result.matched_by,
                    "code": entry.result.code,
                }
                for fingerprint, entry in self._cache.items()
            }
            return {
                "version": _SNAPSHOT_VERSION,
                "strong": strong,
                "upn": upn,
                "policies": dict(self._policies),
                "directory_version": self._directory_version,
                "cache": cache,
                "stats": dict(self._stats),
            }

    def restore(self, state: dict) -> None:
        with self._lock:
            try:
                parsed = self._parse_snapshot(state)
            except PkinitError:
                raise
            except Exception as exc:
                raise PkinitError("snapshot_invalid", repr(exc)) from exc

            self._strong = parsed["strong"]
            self._upn = parsed["upn"]
            self._policies = parsed["policies"]
            self._directory_version = parsed["directory_version"]
            self._cache = parsed["cache"]
            self._stats = parsed["stats"]
            self._rule_order = parsed["rule_order"]
            self._conflicts.clear()

    def stats(self) -> dict:
        with self._lock:
            return dict(self._stats)

    def _certificate_problem(self, cert: object, now: int) -> str | None:
        try:
            fingerprint = cert.fingerprint
            tenant = cert.tenant
            issuer = cert.issuer
            serial = cert.serial
            san_upn = cert.san_upn
            key_sha1 = cert.public_key_sha1
            key_sha256 = cert.public_key_sha256
            not_before = cert.not_before
            not_after = cert.not_after
            ekus = cert.ekus
        except Exception:
            return "invalid_request"

        if not all(
            _nonempty_text(value)
            for value in (fingerprint, tenant, issuer, serial, key_sha1, key_sha256)
        ):
            return "invalid_request"
        if san_upn is not None and not isinstance(san_upn, str):
            return "invalid_request"
        if not _is_int(not_before) or not _is_int(not_after):
            return "invalid_request"
        if now < not_before:
            return "certificate_not_yet_valid"
        if now > not_after:
            return "certificate_expired"

        if isinstance(ekus, str):
            eku_values = (ekus,)
        else:
            try:
                eku_values = tuple(ekus)
            except Exception:
                return "invalid_request"
        if SMARTCARD_EKU not in eku_values:
            return "eku_missing"
        return None

    def _resolve_locked(self, cert: Certificate, now: int) -> MappingResult:
        per_tenant = self._strong.get(cert.tenant, {})
        matches = []
        for kind in STRONG_KINDS:
            rule = per_tenant.get((kind, strong_value(cert, kind)))
            if rule is not None:
                matches.append(rule)

        if matches:
            accounts = {rule.account for rule in matches}
            if len(accounts) > 1:
                self._record_conflict_locked(cert, matches, now)
                return MappingResult(
                    account=None,
                    matched_by=None,
                    cached=False,
                    code="mapping_conflict",
                )
            first = matches[0]
            return MappingResult(
                account=first.account,
                matched_by=first.kind,
                cached=False,
                code="ok",
            )

        if not self._policies.get(cert.tenant, True):
            return MappingResult(None, None, False, "no_mapping")

        upn = cert.san_upn
        if not _nonempty_text(upn):
            return MappingResult(None, None, False, "no_mapping")
        rule = self._upn.get(cert.tenant, {}).get(upn)
        if rule is None:
            return MappingResult(None, None, False, "no_mapping")
        return MappingResult(rule.account, "upn", False, "ok")

    def _record_conflict_locked(
        self, cert: Certificate, matches: list[MappingRule], now: int
    ) -> None:
        accounts = sorted({rule.account for rule in matches})
        self._conflicts.append(
            {
                "code": "mapping_conflict",
                "tenant": cert.tenant,
                "fingerprint": cert.fingerprint,
                "issuer": cert.issuer,
                "serial": cert.serial,
                "accounts": accounts,
                "matches": [
                    {"kind": rule.kind, "value": rule.value, "account": rule.account}
                    for rule in matches
                ],
                "at": now,
            }
        )

    def _cache_result_locked(
        self, fingerprint: str, tenant: str, result: MappingResult
    ) -> None:
        capacity = max(0, self.cache_capacity)
        if capacity == 0:
            return

        if fingerprint not in self._cache and len(self._cache) >= capacity:
            self._cache.popitem(last=False)
            self._stats["cache_evictions"] += 1
        self._cache[fingerprint] = _CacheEntry(
            version=self._directory_version,
            tenant=tenant,
            result=result,
        )
        self._cache.move_to_end(fingerprint)

    def _refuse_locked(self, code: str) -> MappingResult:
        self._stats["refused"] += 1
        return MappingResult(None, None, False, code)

    def _clear_cache_locked(self) -> int:
        removed = len(self._cache)
        self._cache.clear()
        return removed

    def _make_rule_room_locked(self) -> None:
        while len(self._rule_order) >= _MAX_MAPPING_RULES:
            token, _ = self._rule_order.popitem(last=False)
            self._remove_rule_locked(token)

    def _remove_rule_locked(self, token: tuple) -> None:
        if token[0] == "strong":
            _, tenant, kind, value = token
            rules = self._strong.get(tenant)
            if rules is not None:
                rules.pop((kind, value), None)
                if not rules:
                    self._strong.pop(tenant, None)
        else:
            _, tenant, upn = token
            rules = self._upn.get(tenant)
            if rules is not None:
                rules.pop(upn, None)
                if not rules:
                    self._upn.pop(tenant, None)

    def _parse_snapshot(self, state: object) -> dict:
        required = {
            "version",
            "strong",
            "upn",
            "policies",
            "directory_version",
            "cache",
            "stats",
        }
        if not isinstance(state, dict) or set(state) != required:
            raise PkinitError("snapshot_invalid", "structure")
        if not _is_int(state["version"]) or state["version"] != _SNAPSHOT_VERSION:
            raise PkinitError("snapshot_invalid", "version")

        directory_version = state["directory_version"]
        if not _is_int(directory_version) or directory_version < 0:
            raise PkinitError("snapshot_invalid", "directory_version")

        strong: dict[str, OrderedDict[tuple[str, str], MappingRule]] = {}
        upn: dict[str, OrderedDict[str, MappingRule]] = {}
        rule_order: OrderedDict[tuple, None] = OrderedDict()

        raw_strong = state["strong"]
        if not isinstance(raw_strong, dict):
            raise PkinitError("snapshot_invalid", "strong")
        for tenant, items in raw_strong.items():
            if not _nonempty_text(tenant) or not isinstance(items, list):
                raise PkinitError("snapshot_invalid", "strong")
            per_tenant: OrderedDict[tuple[str, str], MappingRule] = OrderedDict()
            for item in items:
                if not isinstance(item, dict):
                    raise PkinitError("snapshot_invalid", "strong")
                kind = item.get("kind")
                value = item.get("value")
                account = item.get("account")
                if (
                    kind not in STRONG_KINDS
                    or not _nonempty_text(value)
                    or not _nonempty_text(account)
                ):
                    raise PkinitError("snapshot_invalid", "strong")
                key = (kind, value)
                if key in per_tenant and per_tenant[key].account != account:
                    raise PkinitError("snapshot_invalid", "strong")
                per_tenant[key] = MappingRule(kind, value, account)
                rule_order[("strong", tenant, kind, value)] = None
            if per_tenant:
                strong[tenant] = per_tenant

        raw_upn = state["upn"]
        if not isinstance(raw_upn, dict):
            raise PkinitError("snapshot_invalid", "upn")
        for tenant, items in raw_upn.items():
            if not _nonempty_text(tenant) or not isinstance(items, dict):
                raise PkinitError("snapshot_invalid", "upn")
            per_tenant = OrderedDict()
            for name, account in items.items():
                if not _nonempty_text(name) or not _nonempty_text(account):
                    raise PkinitError("snapshot_invalid", "upn")
                per_tenant[name] = MappingRule("upn", name, account)
                rule_order[("upn", tenant, name)] = None
            if per_tenant:
                upn[tenant] = per_tenant

        if len(rule_order) > _MAX_MAPPING_RULES:
            raise PkinitError("snapshot_invalid", "mapping_limit")

        raw_policies = state["policies"]
        if not isinstance(raw_policies, dict):
            raise PkinitError("snapshot_invalid", "policies")
        policies: dict[str, bool] = {}
        for tenant, enabled in raw_policies.items():
            if not _nonempty_text(tenant) or not isinstance(enabled, bool):
                raise PkinitError("snapshot_invalid", "policies")
            policies[tenant] = enabled

        raw_cache = state["cache"]
        if not isinstance(raw_cache, dict):
            raise PkinitError("snapshot_invalid", "cache")
        cache: OrderedDict[str, _CacheEntry] = OrderedDict()
        for fingerprint, item in raw_cache.items():
            if not _nonempty_text(fingerprint) or not isinstance(item, dict):
                raise PkinitError("snapshot_invalid", "cache")
            version = item.get("version")
            tenant = item.get("tenant")
            account = item.get("account")
            matched_by = item.get("matched_by")
            code = item.get("code")
            if not _is_int(version) or version < 0 or not _nonempty_text(tenant):
                raise PkinitError("snapshot_invalid", "cache")
            if not isinstance(code, str) or not code:
                raise PkinitError("snapshot_invalid", "cache")
            if code == "ok":
                if not _nonempty_text(account) or matched_by not in STRONG_KINDS + ("upn",):
                    raise PkinitError("snapshot_invalid", "cache")
            elif account is not None or matched_by is not None:
                raise PkinitError("snapshot_invalid", "cache")
            cache[fingerprint] = _CacheEntry(
                version=version,
                tenant=tenant,
                result=MappingResult(account, matched_by, False, code),
            )

        capacity = max(0, self.cache_capacity)
        if capacity == 0:
            cache.clear()
        else:
            while len(cache) > capacity:
                cache.popitem(last=False)

        raw_stats = state["stats"]
        if not isinstance(raw_stats, dict) or set(raw_stats) != set(_STAT_KEYS):
            raise PkinitError("snapshot_invalid", "stats")
        stats = {}
        for key in _STAT_KEYS:
            value = raw_stats[key]
            if not _is_int(value) or value < 0:
                raise PkinitError("snapshot_invalid", "stats")
            stats[key] = value

        return {
            "strong": strong,
            "upn": upn,
            "policies": policies,
            "directory_version": directory_version,
            "cache": cache,
            "stats": stats,
            "rule_order": rule_order,
        }


def strong_value(cert: Certificate, kind: str) -> str:
    """Render the strong-mapping lookup key for one certificate and rule kind."""
    if kind == "issuer_serial":
        return "%s|%s" % (cert.issuer, cert.serial)
    if kind == "sha1":
        return cert.public_key_sha1
    if kind == "sha256":
        return cert.public_key_sha256
    raise PkinitError("invalid_request", kind)


def _epoch(clock) -> int:
    if clock is None:
        return int(time.time())
    return int(clock())
