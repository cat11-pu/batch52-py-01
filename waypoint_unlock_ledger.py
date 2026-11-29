"""Waypoint unlock ledger: discovery, account binding, teleport cooldown and combat lock."""

from __future__ import annotations

import copy
import math
import threading
from collections import deque
from dataclasses import dataclass


class WaypointError(ValueError):
    """Raised when a waypoint operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Waypoint:
    node_id: str
    map_id: str
    neighbors: tuple
    cost: int


@dataclass(frozen=True)
class UnlockRecord:
    node_id: str
    account_id: str
    character_id: str
    activated_at: float
    cost: int


@dataclass(frozen=True)
class TeleportResult:
    account_id: str
    character_id: str
    from_node: str
    to_node: str
    arrived_at: float
    cooldown_until: float
    path: tuple


class WaypointUnlockLedger:
    """Track waypoint discovery, account-wide unlocks and teleport bookkeeping."""

    SNAPSHOT_VERSION = 1
    _STAT_KEYS = (
        "registered",
        "discovered",
        "activations",
        "teleports",
        "combat_blocks",
        "cooldown_blocks",
        "restores",
    )

    def __init__(self, *, cooldown_seconds: float = 30.0,
                 combat_grace_seconds: float = 5.0, clock=None) -> None:
        self.cooldown_seconds = cooldown_seconds
        self.combat_grace_seconds = combat_grace_seconds
        self._clock = clock
        self._lock = threading.RLock()
        self._waypoints: dict = {}
        self._unlocked: dict = {}
        self._discovered: dict = {}
        self._funds: dict = {}
        self._cooldowns: dict = {}
        self._combat: dict = {}
        self._stats = {key: 0 for key in self._STAT_KEYS}

    @staticmethod
    def _is_number(value: object) -> bool:
        if isinstance(value, bool):
            return False
        if isinstance(value, int):
            return True
        return isinstance(value, float) and math.isfinite(value)

    @staticmethod
    def _invalid(detail: object) -> WaypointError:
        return WaypointError("WAYPOINT_INVALID", detail)

    def _normalize_neighbors(self, neighbors) -> tuple:
        if isinstance(neighbors, (str, bytes)):
            raise self._invalid("neighbors must be an iterable of node ids")
        try:
            values = tuple(neighbors)
        except TypeError as exc:
            raise self._invalid("neighbors must be iterable") from exc

        normalized = []
        for neighbor in values:
            if isinstance(neighbor, Waypoint):
                neighbor = neighbor.node_id
            if not isinstance(neighbor, str) or not neighbor.strip():
                raise self._invalid("neighbor ids must be non-empty strings")
            if neighbor not in normalized:
                normalized.append(neighbor)
        return tuple(normalized)

    def register_waypoint(self, *, node_id: str, map_id: str,
                          neighbors=(), cost: int = 0) -> Waypoint:
        with self._lock:
            if not isinstance(node_id, str) or not node_id.strip():
                raise self._invalid("node_id must be a non-empty string")
            if node_id in self._waypoints:
                raise WaypointError("WAYPOINT_DUPLICATE", {"node_id": node_id})
            if not isinstance(map_id, str):
                raise self._invalid("map_id must be a string")
            if not self._is_number(cost) or cost < 0:
                raise self._invalid("cost must not be negative")

            waypoint = Waypoint(
                node_id=node_id,
                map_id=map_id,
                neighbors=self._normalize_neighbors(neighbors),
                cost=cost,
            )
            self._waypoints[node_id] = waypoint
            self._stats["registered"] += 1
            return waypoint

    def discover(self, *, account_id: str, character_id: str,
                 node_id: str, now: float) -> None:
        with self._lock:
            if node_id not in self._waypoints:
                raise WaypointError("WAYPOINT_UNKNOWN", {"node_id": node_id})

            found = self._discovered.get(account_id)
            if found is None:
                found = {}
                self._discovered[account_id] = found
            if node_id not in found:
                found[node_id] = {"character_id": character_id, "at": now}
                self._stats["discovered"] += 1

    def activate(self, *, account_id: str, character_id: str,
                 node_id: str, now: float) -> UnlockRecord:
        with self._lock:
            if node_id not in self._waypoints:
                raise WaypointError("WAYPOINT_UNKNOWN", {"node_id": node_id})

            account_unlocks = self._unlocked.get(account_id)
            if account_unlocks is not None:
                existing = account_unlocks.get(node_id)
                if existing is not None:
                    return existing

            if node_id not in self._discovered.get(account_id, {}):
                raise WaypointError(
                    "WAYPOINT_NOT_DISCOVERED",
                    {"account_id": account_id, "node_id": node_id},
                )

            cost = self._waypoints[node_id].cost
            balance = self._funds.get(account_id, 0)
            if balance < cost:
                raise WaypointError(
                    "WAYPOINT_NO_FUNDS",
                    {"account_id": account_id, "balance": balance, "cost": cost},
                )

            record = UnlockRecord(
                node_id=node_id,
                account_id=account_id,
                character_id=character_id,
                activated_at=now,
                cost=cost,
            )
            if account_unlocks is None:
                account_unlocks = {}
                self._unlocked[account_id] = account_unlocks
            account_unlocks[node_id] = record
            self._funds[account_id] = balance - cost
            self._stats["activations"] += 1
            return record

    def is_unlocked(self, account_id: str, node_id: str) -> bool:
        with self._lock:
            return node_id in self._unlocked.get(account_id, {})

    def discovered(self, account_id: str) -> tuple:
        with self._lock:
            return tuple(self._discovered.get(account_id, {}))

    def unlocked(self, account_id: str) -> tuple:
        with self._lock:
            return tuple(self._unlocked.get(account_id, {}))

    def credit(self, *, account_id: str, amount: int) -> int:
        with self._lock:
            if not self._is_number(amount) or amount < 0:
                raise self._invalid("amount must not be negative")
            balance = self._funds.get(account_id, 0) + amount
            self._funds[account_id] = balance
            return balance

    def funds(self, account_id: str) -> int:
        with self._lock:
            return self._funds.get(account_id, 0)

    def enter_combat(self, *, account_id: str, character_id: str,
                     now: float) -> None:
        with self._lock:
            self._combat[(account_id, character_id)] = {
                "in_combat": True,
                "last_end": None,
            }

    def leave_combat(self, *, account_id: str, character_id: str,
                     now: float) -> None:
        with self._lock:
            self._combat[(account_id, character_id)] = {
                "in_combat": False,
                "last_end": now,
            }

    def _combat_blocked(self, account_id: str, character_id: str,
                        now: float) -> bool:
        state = self._combat.get((account_id, character_id))
        if not state:
            return False
        if state["in_combat"]:
            return True
        last_end = state["last_end"]
        if last_end is None:
            return False
        return now < last_end + self.combat_grace_seconds

    def _find_path(self, account_id: str, from_node: str,
                   to_node: str) -> tuple | None:
        adjacency: dict = {node_id: [] for node_id in self._waypoints}
        for node_id, waypoint in self._waypoints.items():
            for neighbor in waypoint.neighbors:
                if neighbor not in self._waypoints:
                    continue
                if neighbor not in adjacency[node_id]:
                    adjacency[node_id].append(neighbor)
                if node_id not in adjacency[neighbor]:
                    adjacency[neighbor].append(node_id)

        unlocked = self._unlocked.get(account_id, {})
        frontier = deque([from_node])
        came_from = {from_node: None}
        while frontier:
            current = frontier.popleft()
            if current == to_node:
                path = []
                node = current
                while node is not None:
                    path.append(node)
                    node = came_from[node]
                return tuple(reversed(path))
            for neighbor in adjacency.get(current, ()):
                if neighbor in came_from or neighbor not in unlocked:
                    continue
                came_from[neighbor] = current
                frontier.append(neighbor)
        return None

    def teleport(self, *, account_id: str, character_id: str, from_node: str,
                 to_node: str, now: float,
                 client_now: float | None = None) -> TeleportResult:
        del client_now
        with self._lock:
            if from_node == to_node:
                raise WaypointError("WAYPOINT_SAME_NODE",
                                    {"node_id": from_node})

            for node_id in (from_node, to_node):
                if node_id not in self._waypoints:
                    raise WaypointError("WAYPOINT_UNKNOWN",
                                        {"node_id": node_id})

            unlocked = self._unlocked.get(account_id, {})
            for node_id in (from_node, to_node):
                if node_id not in unlocked:
                    raise WaypointError(
                        "WAYPOINT_NOT_UNLOCKED",
                        {"account_id": account_id, "node_id": node_id},
                    )

            if self._combat_blocked(account_id, character_id, now):
                self._stats["combat_blocks"] += 1
                raise WaypointError(
                    "WAYPOINT_IN_COMBAT",
                    {"account_id": account_id, "character_id": character_id},
                )

            cooldown_key = (account_id, character_id)
            cooldown_until = self._cooldowns.get(cooldown_key)
            if cooldown_until is not None and now < cooldown_until:
                self._stats["cooldown_blocks"] += 1
                raise WaypointError(
                    "WAYPOINT_COOLDOWN",
                    {"cooldown_until": cooldown_until},
                )

            path = self._find_path(account_id, from_node, to_node)
            if path is None:
                raise WaypointError(
                    "WAYPOINT_NO_PATH",
                    {"from_node": from_node, "to_node": to_node},
                )

            new_cooldown_until = now + self.cooldown_seconds
            self._cooldowns[cooldown_key] = new_cooldown_until
            self._stats["teleports"] += 1
            return TeleportResult(
                account_id=account_id,
                character_id=character_id,
                from_node=from_node,
                to_node=to_node,
                arrived_at=now,
                cooldown_until=new_cooldown_until,
                path=path,
            )

    def cooldown_remaining(self, *, account_id: str, character_id: str,
                           now: float) -> float:
        with self._lock:
            cooldown_until = self._cooldowns.get((account_id, character_id))
            if cooldown_until is None:
                return 0.0
            remaining = cooldown_until - now
            if remaining <= 0:
                return 0.0
            return float(math.floor(remaining))

    def _cooldowns_nested(self) -> dict:
        nested: dict = {}
        for (account_id, character_id), until in self._cooldowns.items():
            nested.setdefault(account_id, {})[character_id] = until
        return nested

    def _combat_nested(self) -> dict:
        nested: dict = {}
        for (account_id, character_id), state in self._combat.items():
            nested.setdefault(account_id, {})[character_id] = dict(state)
        return nested

    def snapshot(self) -> dict:
        with self._lock:
            return copy.deepcopy({
                "version": self.SNAPSHOT_VERSION,
                "waypoints": {
                    node_id: {
                        "node_id": waypoint.node_id,
                        "map_id": waypoint.map_id,
                        "neighbors": list(waypoint.neighbors),
                        "cost": waypoint.cost,
                    }
                    for node_id, waypoint in self._waypoints.items()
                },
                "unlocked": {
                    account_id: {
                        node_id: {
                            "node_id": record.node_id,
                            "account_id": record.account_id,
                            "character_id": record.character_id,
                            "activated_at": record.activated_at,
                            "cost": record.cost,
                        }
                        for node_id, record in records.items()
                    }
                    for account_id, records in self._unlocked.items()
                },
                "discovered": {
                    account_id: copy.deepcopy(records)
                    for account_id, records in self._discovered.items()
                },
                "funds": dict(self._funds),
                "cooldowns": {
                    account_id: dict(per_character)
                    for account_id, per_character
                    in self._cooldowns_nested().items()
                },
                "combat": {
                    account_id: dict(per_character)
                    for account_id, per_character
                    in self._combat_nested().items()
                },
                "stats": dict(self._stats),
            })

    def _validate_snapshot(self, state: object) -> None:
        invalid = WaypointError(
            "WAYPOINT_SNAPSHOT_INVALID",
            "snapshot structure is not valid",
        )
        required = {
            "version",
            "waypoints",
            "unlocked",
            "discovered",
            "funds",
            "cooldowns",
            "combat",
            "stats",
        }
        if not isinstance(state, dict) or set(state) != required:
            raise invalid
        if state["version"] != self.SNAPSHOT_VERSION:
            raise invalid
        for key in (
            "waypoints",
            "unlocked",
            "discovered",
            "funds",
            "cooldowns",
            "combat",
            "stats",
        ):
            if not isinstance(state[key], dict):
                raise invalid

        waypoints = state["waypoints"]
        for node_id, payload in waypoints.items():
            if not isinstance(node_id, str) or not node_id:
                raise invalid
            if not isinstance(payload, dict):
                raise invalid
            if payload.get("node_id") != node_id:
                raise invalid
            if not isinstance(payload.get("map_id"), str):
                raise invalid
            neighbors = payload.get("neighbors")
            if not isinstance(neighbors, (list, tuple)):
                raise invalid
            if any(not isinstance(neighbor, str) or not neighbor
                   for neighbor in neighbors):
                raise invalid
            cost = payload.get("cost")
            if not self._is_number(cost) or cost < 0:
                raise invalid

        for account_id, records in state["unlocked"].items():
            if not isinstance(records, dict):
                raise invalid
            for node_id, record in records.items():
                if node_id not in waypoints or not isinstance(record, dict):
                    raise invalid
                if record.get("node_id") != node_id:
                    raise invalid
                if record.get("account_id") != account_id:
                    raise invalid
                if not isinstance(record.get("character_id"), str):
                    raise invalid
                activated_at = record.get("activated_at")
                if not self._is_number(activated_at):
                    raise invalid
                cost = record.get("cost")
                if not self._is_number(cost) or cost < 0:
                    raise invalid
                if cost != waypoints[node_id]["cost"]:
                    raise invalid

        for records in state["discovered"].values():
            if not isinstance(records, dict):
                raise invalid
            for node_id, discovery in records.items():
                if node_id not in waypoints or not isinstance(discovery, dict):
                    raise invalid
                if not isinstance(discovery.get("character_id"), str):
                    raise invalid
                if not self._is_number(discovery.get("at")):
                    raise invalid

        for balance in state["funds"].values():
            if not self._is_number(balance) or balance < 0:
                raise invalid

        for per_character in state["cooldowns"].values():
            if not isinstance(per_character, dict):
                raise invalid
            for character_id, until in per_character.items():
                if not isinstance(character_id, str):
                    raise invalid
                if not self._is_number(until):
                    raise invalid

        for per_character in state["combat"].values():
            if not isinstance(per_character, dict):
                raise invalid
            for character_id, payload in per_character.items():
                if not isinstance(character_id, str):
                    raise invalid
                if not isinstance(payload, dict):
                    raise invalid
                if set(payload) != {"in_combat", "last_end"}:
                    raise invalid
                if not isinstance(payload["in_combat"], bool):
                    raise invalid
                last_end = payload["last_end"]
                if last_end is not None and not self._is_number(last_end):
                    raise invalid

        stats = state["stats"]
        if set(stats) != set(self._STAT_KEYS):
            raise invalid
        for value in stats.values():
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                raise invalid

    def restore(self, state: dict) -> None:
        with self._lock:
            try:
                self._validate_snapshot(state)
                waypoints = {
                    node_id: Waypoint(
                        node_id=payload["node_id"],
                        map_id=payload["map_id"],
                        neighbors=tuple(payload["neighbors"]),
                        cost=payload["cost"],
                    )
                    for node_id, payload in state["waypoints"].items()
                }
                unlocked = {
                    account_id: {
                        node_id: UnlockRecord(
                            node_id=record["node_id"],
                            account_id=record["account_id"],
                            character_id=record["character_id"],
                            activated_at=record["activated_at"],
                            cost=record["cost"],
                        )
                        for node_id, record in records.items()
                    }
                    for account_id, records in state["unlocked"].items()
                }
                discovered = copy.deepcopy(state["discovered"])
                funds = dict(state["funds"])
                cooldowns = {
                    (account_id, character_id): until
                    for account_id, per_character
                    in state["cooldowns"].items()
                    for character_id, until in per_character.items()
                }
                combat = {
                    (account_id, character_id): {
                        "in_combat": payload["in_combat"],
                        "last_end": payload["last_end"],
                    }
                    for account_id, per_character
                    in state["combat"].items()
                    for character_id, payload in per_character.items()
                }
                stats = {
                    key: state["stats"][key]
                    for key in self._STAT_KEYS
                }
            except WaypointError:
                raise
            except Exception as exc:
                raise WaypointError(
                    "WAYPOINT_SNAPSHOT_INVALID",
                    "snapshot structure is not valid",
                ) from exc

            stats["restores"] += 1
            self._waypoints = waypoints
            self._unlocked = unlocked
            self._discovered = discovered
            self._funds = funds
            self._cooldowns = cooldowns
            self._combat = combat
            self._stats = stats

    def stats(self) -> dict:
        with self._lock:
            return dict(self._stats)
