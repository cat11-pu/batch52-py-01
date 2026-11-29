"""Kill contract ledger: escrowed bounties, stacked caps and team claim splits."""

from __future__ import annotations

import copy
import re
import threading
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timedelta


_TARGET_RE = re.compile(r"char-[0-9]{4}\Z")
_CONTRACT_STATUSES = frozenset({"open", "claimed", "revoked", "expired"})
_CONTRACT_FIELDS = frozenset({
    "contract_id", "issuer", "target_id", "amount",
    "created_at", "expires_at", "status",
})
_SETTLEMENT_FIELDS = frozenset({
    "contract_id", "target_id", "total", "shares", "claimed_at",
})
_STATS_KEYS = frozenset({
    "published", "claimed", "revoked", "expired",
    "refunded_total", "escrow_total",
})


class KillContractError(ValueError):
    """Raised when a contract operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Contract:
    contract_id: str
    issuer: str
    target_id: str
    amount: int
    created_at: str
    expires_at: str
    status: str


@dataclass(frozen=True)
class ClaimResult:
    contract_id: str
    target_id: str
    total: int
    shares: tuple[tuple[str, int], ...]
    claimed_at: str


def _is_int(value: object) -> bool:
    return type(value) is int


def _is_positive_int(value: object) -> bool:
    return _is_int(value) and value > 0


def _is_nonnegative_int(value: object) -> bool:
    return _is_int(value) and value >= 0


def _is_nonempty_text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _is_canonical_target(value: object) -> bool:
    return isinstance(value, str) and _TARGET_RE.fullmatch(value) is not None


def _parse_time(value: object, *, code: str, field: str) -> datetime:
    if not isinstance(value, str):
        raise KillContractError(code, {"field": field, "reason": "invalid_time"})
    try:
        parsed = datetime.fromisoformat(value.strip())
    except (TypeError, ValueError) as exc:
        raise KillContractError(
            code, {"field": field, "reason": "invalid_time"}
        ) from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise KillContractError(
            code, {"field": field, "reason": "timezone_required"}
        )
    return parsed


class KillContractLedger:
    """Track bounty contracts, escrow balances and team claim settlements."""

    def __init__(self, *, cap_per_target: int = 1000,
                 claim_window_seconds: int = 600,
                 min_last_hit_share: int = 10,
                 max_open: int = 256) -> None:
        self.cap_per_target = cap_per_target
        self.claim_window_seconds = claim_window_seconds
        self.min_last_hit_share = min_last_hit_share
        self.max_open = max_open
        self._lock = threading.RLock()
        self._contracts: dict[str, Contract] = {}
        self._escrow: dict[str, int] = {}
        self._settlements: dict[str, ClaimResult] = {}
        self._stats = {
            "published": 0,
            "claimed": 0,
            "revoked": 0,
            "expired": 0,
            "refunded_total": 0,
            "escrow_total": 0,
        }

    def _open_total(self, target_id: str) -> int:
        return sum(
            contract.amount
            for contract in self._contracts.values()
            if contract.target_id == target_id and contract.status == "open"
        )

    def _open_count(self) -> int:
        return sum(
            contract.status == "open"
            for contract in self._contracts.values()
        )

    def _debit_escrow(self, issuer: str, amount: int) -> None:
        remaining = self._escrow.get(issuer, 0) - amount
        if remaining:
            self._escrow[issuer] = remaining
        else:
            self._escrow.pop(issuer, None)
        self._stats["escrow_total"] -= amount

    def _credit_escrow(self, issuer: str, amount: int) -> None:
        self._escrow[issuer] = self._escrow.get(issuer, 0) + amount
        self._stats["escrow_total"] += amount

    def _allocate_shares(
        self, killer_id: str, team: Mapping[str, int], total: int
    ) -> tuple[tuple[str, int], ...]:
        items = list(team.items())
        total_damage = sum(damage for _, damage in items)
        killer_damage = team[killer_id]

        last_hit_amount = (total * killer_damage) // total_damage
        last_hit_amount = max(last_hit_amount, self.min_last_hit_share)
        last_hit_amount = min(last_hit_amount, total)

        other_damage = total_damage - killer_damage
        remaining_budget = total - last_hit_amount
        allocations: dict[str, int] = {}
        allocated = 0
        if other_damage:
            for member_id, damage in items:
                if member_id == killer_id:
                    continue
                share = (remaining_budget * damage) // other_damage
                allocations[member_id] = share
                allocated += share

        allocations[killer_id] = total - allocated
        return tuple((member_id, allocations[member_id]) for member_id, _ in items)

    def publish(self, *, contract_id: str, issuer: str, target_id: str,
                amount: int, now: str) -> Contract:
        with self._lock:
            if not _is_nonempty_text(contract_id):
                raise KillContractError(
                    "CONTRACT_INVALID", {"field": "contract_id"}
                )
            if contract_id in self._contracts:
                raise KillContractError(
                    "CONTRACT_DUPLICATE", {"contract_id": contract_id}
                )
            if not _is_nonempty_text(issuer):
                raise KillContractError("CONTRACT_INVALID", {"field": "issuer"})
            if not _is_canonical_target(target_id):
                raise KillContractError(
                    "CONTRACT_INVALID", {"field": "target_id"}
                )
            if not _is_positive_int(amount):
                raise KillContractError("CONTRACT_INVALID", {"field": "amount"})
            created = _parse_time(
                now, code="CONTRACT_INVALID", field="now"
            )

            if self._open_count() >= self.max_open:
                raise KillContractError(
                    "CONTRACT_LIMIT_REACHED", {"max_open": self.max_open}
                )
            current_total = self._open_total(target_id)
            if current_total + amount > self.cap_per_target:
                raise KillContractError(
                    "CONTRACT_CAP_EXCEEDED",
                    {
                        "target_id": target_id,
                        "current_total": current_total,
                        "amount": amount,
                        "cap_per_target": self.cap_per_target,
                    },
                )

            expires = created + timedelta(seconds=self.claim_window_seconds)
            contract = Contract(
                contract_id=contract_id,
                issuer=issuer,
                target_id=target_id,
                amount=amount,
                created_at=now,
                expires_at=expires.isoformat(),
                status="open",
            )
            self._contracts[contract_id] = contract
            self._credit_escrow(issuer, amount)
            self._stats["published"] += 1
            return contract

    def claim(self, *, contract_id: str, killer_id: str, team, evidence,
              now: str) -> ClaimResult:
        with self._lock:
            contract = self._contracts.get(contract_id)
            if contract is None:
                raise KillContractError(
                    "CONTRACT_NOT_FOUND", {"contract_id": contract_id}
                )
            if contract.status == "claimed":
                raise KillContractError(
                    "CONTRACT_ALREADY_CLAIMED",
                    {"contract_id": contract_id},
                )
            if contract.status == "expired":
                raise KillContractError(
                    "CONTRACT_EXPIRED", {"contract_id": contract_id}
                )
            if contract.status != "open":
                raise KillContractError(
                    "CONTRACT_NOT_CLAIMABLE",
                    {"contract_id": contract_id, "status": contract.status},
                )

            claimed_at = _parse_time(
                now, code="CLAIM_INVALID", field="now"
            )
            expires_at = _parse_time(
                contract.expires_at,
                code="CONTRACT_SNAPSHOT_INVALID",
                field="expires_at",
            )
            if claimed_at >= expires_at:
                raise KillContractError(
                    "CONTRACT_EXPIRED", {"contract_id": contract_id}
                )

            if (not isinstance(evidence, Mapping)
                    or not _is_nonempty_text(evidence.get("kill_id"))):
                raise KillContractError(
                    "CLAIM_EVIDENCE_MISSING",
                    {"contract_id": contract_id},
                )

            if not isinstance(killer_id, str) or not killer_id:
                raise KillContractError(
                    "CLAIM_INVALID", {"field": "killer_id"}
                )
            if not isinstance(team, Mapping) or not team:
                raise KillContractError("CLAIM_INVALID", {"field": "team"})
            for member_id, damage in team.items():
                if not _is_nonempty_text(member_id) or not _is_positive_int(damage):
                    raise KillContractError(
                        "CLAIM_INVALID", {"field": "team"}
                    )
            if killer_id not in team:
                raise KillContractError(
                    "CLAIM_INVALID",
                    {"field": "killer_id", "reason": "not_in_team"},
                )

            shares = self._allocate_shares(killer_id, team, contract.amount)
            result = ClaimResult(
                contract_id=contract.contract_id,
                target_id=contract.target_id,
                total=contract.amount,
                shares=shares,
                claimed_at=now,
            )
            self._contracts[contract_id] = replace(contract, status="claimed")
            self._debit_escrow(contract.issuer, contract.amount)
            self._settlements[contract_id] = result
            self._stats["claimed"] += 1
            return result

    def revoke(self, *, contract_id: str, issuer: str, now: str) -> int:
        with self._lock:
            contract = self._contracts.get(contract_id)
            if contract is None:
                raise KillContractError(
                    "CONTRACT_NOT_FOUND", {"contract_id": contract_id}
                )
            if issuer != contract.issuer:
                raise KillContractError(
                    "CONTRACT_FORBIDDEN", {"contract_id": contract_id}
                )
            _parse_time(now, code="CONTRACT_INVALID", field="now")
            if contract.status == "revoked":
                return 0
            if contract.status != "open":
                raise KillContractError(
                    "CONTRACT_NOT_REVOCABLE",
                    {"contract_id": contract_id, "status": contract.status},
                )

            refund = contract.amount
            self._contracts[contract_id] = replace(contract, status="revoked")
            self._debit_escrow(contract.issuer, refund)
            self._stats["revoked"] += 1
            self._stats["refunded_total"] += refund
            return refund

    def expire_due(self, now: str) -> int:
        now_dt = _parse_time(now, code="CONTRACT_INVALID", field="now")
        refunded = 0
        with self._lock:
            for contract_id, contract in list(self._contracts.items()):
                if contract.status != "open":
                    continue
                expires_at = _parse_time(
                    contract.expires_at,
                    code="CONTRACT_SNAPSHOT_INVALID",
                    field="expires_at",
                )
                if expires_at > now_dt:
                    continue
                self._contracts[contract_id] = replace(
                    contract, status="expired"
                )
                self._debit_escrow(contract.issuer, contract.amount)
                self._stats["expired"] += 1
                self._stats["refunded_total"] += contract.amount
                refunded += contract.amount
        return refunded

    def contract(self, contract_id: str) -> Contract:
        with self._lock:
            contract = self._contracts.get(contract_id)
            if contract is None:
                raise KillContractError(
                    "CONTRACT_NOT_FOUND", {"contract_id": contract_id}
                )
            return contract

    def open_contracts(self, target_id: str) -> tuple[Contract, ...]:
        if not _is_canonical_target(target_id):
            return ()
        with self._lock:
            rows = [
                contract
                for contract in self._contracts.values()
                if contract.target_id == target_id and contract.status == "open"
            ]
            rows.sort(key=lambda contract: (
                _parse_time(
                    contract.created_at,
                    code="CONTRACT_SNAPSHOT_INVALID",
                    field="created_at",
                ),
                contract.contract_id,
            ))
            return tuple(rows)

    def total_bounty(self, target_id: str) -> int:
        if not _is_canonical_target(target_id):
            return 0
        with self._lock:
            return self._open_total(target_id)

    def escrow_balance(self, issuer: str) -> int:
        if not _is_nonempty_text(issuer):
            return 0
        with self._lock:
            return self._escrow.get(issuer, 0)

    def snapshot(self) -> dict:
        with self._lock:
            contracts = {
                contract_id: {
                    "contract_id": contract.contract_id,
                    "issuer": contract.issuer,
                    "target_id": contract.target_id,
                    "amount": contract.amount,
                    "created_at": contract.created_at,
                    "expires_at": contract.expires_at,
                    "status": contract.status,
                }
                for contract_id, contract in self._contracts.items()
            }
            settlements = {
                contract_id: {
                    "contract_id": result.contract_id,
                    "target_id": result.target_id,
                    "total": result.total,
                    "shares": [list(share) for share in result.shares],
                    "claimed_at": result.claimed_at,
                }
                for contract_id, result in self._settlements.items()
            }
            state = {
                "version": 1,
                "contracts": contracts,
                "escrow": dict(self._escrow),
                "settlements": settlements,
                "stats": dict(self._stats),
            }
            return copy.deepcopy(state)

    def _read_snapshot(self, state: object) -> tuple[
        dict[str, Contract], dict[str, int], dict[str, ClaimResult], dict[str, int]
    ]:
        if not isinstance(state, dict):
            raise KillContractError(
                "CONTRACT_SNAPSHOT_INVALID", {"reason": "not_a_mapping"}
            )
        if set(state) != {
            "version", "contracts", "escrow", "settlements", "stats"
        }:
            raise KillContractError(
                "CONTRACT_SNAPSHOT_INVALID", {"reason": "top_level_fields"}
            )
        if type(state["version"]) is not int or state["version"] != 1:
            raise KillContractError(
                "CONTRACT_SNAPSHOT_INVALID", {"reason": "version"}
            )
        if not all(isinstance(state[key], dict)
                   for key in ("contracts", "escrow", "settlements", "stats")):
            raise KillContractError(
                "CONTRACT_SNAPSHOT_INVALID", {"reason": "section_type"}
            )

        contracts: dict[str, Contract] = {}
        for contract_id, raw in state["contracts"].items():
            if not _is_nonempty_text(contract_id) or not isinstance(raw, dict):
                raise KillContractError(
                    "CONTRACT_SNAPSHOT_INVALID", {"reason": "contract"}
                )
            if set(raw) != _CONTRACT_FIELDS:
                raise KillContractError(
                    "CONTRACT_SNAPSHOT_INVALID", {"reason": "contract_fields"}
                )
            if raw["contract_id"] != contract_id:
                raise KillContractError(
                    "CONTRACT_SNAPSHOT_INVALID", {"reason": "contract_id"}
                )
            if (not _is_nonempty_text(raw["issuer"])
                    or not _is_canonical_target(raw["target_id"])
                    or not _is_positive_int(raw["amount"])
                    or raw["status"] not in _CONTRACT_STATUSES):
                raise KillContractError(
                    "CONTRACT_SNAPSHOT_INVALID", {"reason": "contract_value"}
                )
            _parse_time(
                raw["created_at"],
                code="CONTRACT_SNAPSHOT_INVALID",
                field="created_at",
            )
            _parse_time(
                raw["expires_at"],
                code="CONTRACT_SNAPSHOT_INVALID",
                field="expires_at",
            )
            contracts[contract_id] = Contract(
                contract_id=contract_id,
                issuer=raw["issuer"],
                target_id=raw["target_id"],
                amount=raw["amount"],
                created_at=raw["created_at"],
                expires_at=raw["expires_at"],
                status=raw["status"],
            )

        escrow: dict[str, int] = {}
        for issuer, balance in state["escrow"].items():
            if not _is_nonempty_text(issuer) or not _is_nonnegative_int(balance):
                raise KillContractError(
                    "CONTRACT_SNAPSHOT_INVALID", {"reason": "escrow"}
                )
            if balance:
                escrow[issuer] = balance

        settlements: dict[str, ClaimResult] = {}
        for contract_id, raw in state["settlements"].items():
            if (not _is_nonempty_text(contract_id)
                    or not isinstance(raw, dict)
                    or set(raw) != _SETTLEMENT_FIELDS):
                raise KillContractError(
                    "CONTRACT_SNAPSHOT_INVALID", {"reason": "settlement"}
                )
            contract = contracts.get(contract_id)
            if (contract is None or contract.status != "claimed"
                    or raw["contract_id"] != contract_id
                    or raw["target_id"] != contract.target_id
                    or raw["total"] != contract.amount
                    or not _is_positive_int(raw["total"])):
                raise KillContractError(
                    "CONTRACT_SNAPSHOT_INVALID", {"reason": "settlement_value"}
                )
            _parse_time(
                raw["claimed_at"],
                code="CONTRACT_SNAPSHOT_INVALID",
                field="claimed_at",
            )
            if not isinstance(raw["shares"], (list, tuple)):
                raise KillContractError(
                    "CONTRACT_SNAPSHOT_INVALID", {"reason": "shares"}
                )
            shares: list[tuple[str, int]] = []
            member_ids: set[str] = set()
            for share in raw["shares"]:
                if (not isinstance(share, (list, tuple)) or len(share) != 2
                        or not _is_nonempty_text(share[0])
                        or not _is_nonnegative_int(share[1])
                        or share[0] in member_ids):
                    raise KillContractError(
                        "CONTRACT_SNAPSHOT_INVALID", {"reason": "share"}
                    )
                member_ids.add(share[0])
                shares.append((share[0], share[1]))
            if not shares or sum(amount for _, amount in shares) != contract.amount:
                raise KillContractError(
                    "CONTRACT_SNAPSHOT_INVALID", {"reason": "share_total"}
                )
            settlements[contract_id] = ClaimResult(
                contract_id=contract_id,
                target_id=contract.target_id,
                total=contract.amount,
                shares=tuple(shares),
                claimed_at=raw["claimed_at"],
            )

        claimed_ids = {
            contract_id
            for contract_id, contract in contracts.items()
            if contract.status == "claimed"
        }
        if claimed_ids != set(settlements):
            raise KillContractError(
                "CONTRACT_SNAPSHOT_INVALID", {"reason": "settlements"}
            )

        expected_escrow: dict[str, int] = {}
        open_count = 0
        target_totals: dict[str, int] = {}
        for contract in contracts.values():
            if contract.status != "open":
                continue
            open_count += 1
            expected_escrow[contract.issuer] = (
                expected_escrow.get(contract.issuer, 0) + contract.amount
            )
            target_totals[contract.target_id] = (
                target_totals.get(contract.target_id, 0) + contract.amount
            )
        if expected_escrow != escrow:
            raise KillContractError(
                "CONTRACT_SNAPSHOT_INVALID", {"reason": "escrow_balance"}
            )
        if open_count > self.max_open:
            raise KillContractError(
                "CONTRACT_SNAPSHOT_INVALID", {"reason": "max_open"}
            )
        if any(total > self.cap_per_target for total in target_totals.values()):
            raise KillContractError(
                "CONTRACT_SNAPSHOT_INVALID", {"reason": "target_cap"}
            )

        raw_stats = state["stats"]
        if set(raw_stats) != _STATS_KEYS:
            raise KillContractError(
                "CONTRACT_SNAPSHOT_INVALID", {"reason": "stats_fields"}
            )
        if not all(_is_nonnegative_int(value) for value in raw_stats.values()):
            raise KillContractError(
                "CONTRACT_SNAPSHOT_INVALID", {"reason": "stats_value"}
            )
        expected_stats = {
            "published": len(contracts),
            "claimed": sum(
                contract.status == "claimed" for contract in contracts.values()
            ),
            "revoked": sum(
                contract.status == "revoked" for contract in contracts.values()
            ),
            "expired": sum(
                contract.status == "expired" for contract in contracts.values()
            ),
            "refunded_total": sum(
                contract.amount
                for contract in contracts.values()
                if contract.status in {"revoked", "expired"}
            ),
            "escrow_total": sum(escrow.values()),
        }
        if dict(raw_stats) != expected_stats:
            raise KillContractError(
                "CONTRACT_SNAPSHOT_INVALID", {"reason": "stats_consistency"}
            )
        return contracts, escrow, settlements, expected_stats

    def restore(self, state: dict) -> None:
        with self._lock:
            try:
                contracts, escrow, settlements, stats = self._read_snapshot(
                    copy.deepcopy(state)
                )
            except KillContractError as exc:
                if exc.code == "CONTRACT_SNAPSHOT_INVALID":
                    raise
                raise KillContractError(
                    "CONTRACT_SNAPSHOT_INVALID", exc.detail
                ) from exc
            except Exception as exc:
                raise KillContractError(
                    "CONTRACT_SNAPSHOT_INVALID", {"reason": "malformed"}
                ) from exc
            self._contracts = contracts
            self._escrow = escrow
            self._settlements = settlements
            self._stats = stats

    def stats(self) -> dict:
        with self._lock:
            return dict(self._stats)
