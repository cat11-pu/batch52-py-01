"""Gem inlay ledger: color matched sockets, unsocket loss, same-color resonance."""

from __future__ import annotations

import random
import threading
from dataclasses import dataclass
from typing import Any


class SocketError(ValueError):
    """Raised when an inlay operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class SocketState:
    socket_id: str
    color: str
    gem_id: str | None
    gem_level: int


@dataclass(frozen=True)
class ResonanceState:
    active: bool
    color: str | None
    count: int
    bonus: int


@dataclass(frozen=True)
class UnsocketResult:
    socket_id: str
    gem_id: str
    success: bool
    destroyed: bool
    roll: int
    rate: int


@dataclass
class _BagEntry:
    color: str
    level: int
    count: int


@dataclass
class _SocketEntry:
    socket_id: str
    color: str
    gem_id: str | None = None
    gem_level: int = 0
    player_id: str | None = None


class GemInlayLedger:
    """Equipment sockets, gem bag and resonance bookkeeping."""

    def __init__(self, *, resonance_threshold: int = 3,
                 bonus_per_gem: int = 4) -> None:
        self.resonance_threshold = resonance_threshold
        self.bonus_per_gem = bonus_per_gem
        self._equipment: dict[str, dict[str, _SocketEntry]] = {}
        self._bag: dict[str, dict[str, _BagEntry]] = {}
        self._bound: set[str] = set()
        self._destroyed: dict[str, list[str]] = {}
        self._resonance: dict[str, ResonanceState] = {}
        self._lock = threading.RLock()

    def add_socket(self, equipment_id: str, socket_id: str, color: str) -> SocketState:
        with self._lock:
            sockets = self._equipment.setdefault(equipment_id, {})
            if socket_id in sockets:
                raise SocketError("SOCKET_DUPLICATE", socket_id)
            entry = _SocketEntry(socket_id=socket_id, color=color)
            sockets[socket_id] = entry
            self._recompute_resonance(equipment_id)
            return self._socket_state(entry)

    def bag_add(self, player_id: str, gem_id: str, color: str,
                level: int = 1) -> int:
        with self._lock:
            gems = self._bag.setdefault(player_id, {})
            entry = gems.get(gem_id)
            if entry is None:
                entry = _BagEntry(color=color, level=level, count=0)
                gems[gem_id] = entry
            entry.count += 1
            return entry.count

    def socket(self, equipment_id: str, socket_id: str, gem_id: str, *,
               player_id: str) -> SocketState:
        with self._lock:
            entry = self._find_socket(equipment_id, socket_id)
            if entry.gem_id is not None:
                raise SocketError("SOCKET_OCCUPIED", socket_id)

            player_bag = self._bag.get(player_id, {})
            gem = player_bag.get(gem_id)
            if gem is None or gem.count < 1:
                raise SocketError("GEM_NOT_IN_BAG", gem_id)
            if gem.color != entry.color:
                raise SocketError("COLOR_MISMATCH", {
                    "socket_color": entry.color,
                    "gem_color": gem.color,
                })

            gem.count -= 1
            try:
                entry.gem_id = gem_id
                entry.gem_level = gem.level
                entry.player_id = player_id
                self._bound.add(gem_id)
                self._recompute_resonance(equipment_id)
            except Exception:
                entry.gem_id = None
                entry.gem_level = 0
                entry.player_id = None
                gem.count += 1
                self._refresh_bound(gem_id)
                self._recompute_resonance(equipment_id)
                raise

            return self._socket_state(entry)

    def unsocket(self, equipment_id: str, socket_id: str, *,
                 roll: int | None = None) -> UnsocketResult:
        with self._lock:
            entry = self._find_socket(equipment_id, socket_id)
            if entry.gem_id is None:
                raise SocketError("EMPTY_SOCKET", socket_id)

            gem_id = entry.gem_id
            gem_level = entry.gem_level
            player_id = entry.player_id
            rate = self.unsocket_rate(gem_level)
            actual_roll = random.randrange(100) if roll is None else roll
            success = actual_roll < rate

            entry.gem_id = None
            entry.gem_level = 0
            entry.player_id = None

            if success:
                player_bag = self._bag.setdefault(player_id, {})
                gem = player_bag.get(gem_id)
                if gem is None:
                    gem = _BagEntry(
                        color=entry.color, level=gem_level, count=0)
                    player_bag[gem_id] = gem
                gem.count += 1
            else:
                self._destroyed.setdefault(player_id, []).append(gem_id)

            self._refresh_bound(gem_id)
            self._recompute_resonance(equipment_id)
            return UnsocketResult(
                socket_id=socket_id,
                gem_id=gem_id,
                success=success,
                destroyed=not success,
                roll=actual_roll,
                rate=rate,
            )

    def sockets_of(self, equipment_id: str) -> tuple:
        with self._lock:
            sockets = self._equipment.get(equipment_id, {})
            return tuple(self._socket_state(entry) for entry in sockets.values())

    def resonance(self, equipment_id: str) -> ResonanceState:
        with self._lock:
            return self._recompute_resonance(equipment_id)

    def bag_count(self, player_id: str, gem_id: str) -> int:
        with self._lock:
            entry = self._bag.get(player_id, {}).get(gem_id)
            return 0 if entry is None else entry.count

    def bound(self, gem_id: str) -> bool:
        with self._lock:
            return gem_id in self._bound

    def destroyed_gems(self, player_id: str) -> tuple:
        with self._lock:
            return tuple(self._destroyed.get(player_id, ()))

    def inventory_summary(self, player_id: str) -> dict:
        with self._lock:
            bag_count = sum(
                entry.count
                for entry in self._bag.get(player_id, {}).values())
            bound_count = sum(
                1
                for sockets in self._equipment.values()
                for entry in sockets.values()
                if entry.gem_id is not None and entry.player_id == player_id)
            return {
                "bag": bag_count,
                "bound": bound_count,
                "destroyed": len(self._destroyed.get(player_id, ())),
            }

    def socket_color_matches(self, equipment_id: str, socket_id: str,
                             gem_color: str) -> bool:
        with self._lock:
            return self._find_socket(equipment_id, socket_id).color == gem_color

    def unsocket_rate(self, gem_level: int) -> int:
        if (not isinstance(gem_level, int) or isinstance(gem_level, bool)
                or gem_level < 1):
            raise SocketError("INVALID_LEVEL", gem_level)
        if gem_level <= 3:
            return 90
        if gem_level <= 6:
            return 70
        if gem_level <= 9:
            return 50
        return 30

    def snapshot(self) -> dict:
        with self._lock:
            sockets: dict[str, list[dict[str, Any]]] = {}
            for equipment_id, entries in self._equipment.items():
                sockets[equipment_id] = [
                    {
                        "socket_id": entry.socket_id,
                        "color": entry.color,
                        "gem_id": entry.gem_id,
                        "gem_level": entry.gem_level,
                        "player_id": entry.player_id,
                    }
                    for entry in entries.values()
                ]

            bag = {
                player_id: {
                    gem_id: {
                        "color": entry.color,
                        "level": entry.level,
                        "count": entry.count,
                    }
                    for gem_id, entry in gems.items()
                }
                for player_id, gems in self._bag.items()
            }
            resonance = {
                equipment_id: {
                    "active": state.active,
                    "color": state.color,
                    "count": state.count,
                    "bonus": state.bonus,
                }
                for equipment_id, state in self._resonance.items()
            }
            return {
                "version": 1,
                "resonance_threshold": self.resonance_threshold,
                "bonus_per_gem": self.bonus_per_gem,
                "sockets": sockets,
                "bag": bag,
                "bound": sorted(self._bound),
                "destroyed": {
                    player_id: list(gems)
                    for player_id, gems in self._destroyed.items()
                },
                "resonance": resonance,
            }

    def restore(self, state: dict) -> None:
        with self._lock:
            try:
                restored = self._parse_snapshot(state)
            except SocketError:
                raise
            except Exception as exc:
                raise SocketError("SNAPSHOT_INVALID", str(exc)) from exc

            (threshold, bonus, equipment, bag, bound, destroyed,
             resonance) = restored
            self.resonance_threshold = threshold
            self.bonus_per_gem = bonus
            self._equipment = equipment
            self._bag = bag
            self._bound = bound
            self._destroyed = destroyed
            self._resonance = resonance

    def _find_socket(self, equipment_id: str, socket_id: str) -> _SocketEntry:
        sockets = self._equipment.get(equipment_id)
        if sockets is None or socket_id not in sockets:
            raise SocketError("UNKNOWN_SOCKET", socket_id)
        return sockets[socket_id]

    @staticmethod
    def _socket_state(entry: _SocketEntry) -> SocketState:
        return SocketState(
            socket_id=entry.socket_id,
            color=entry.color,
            gem_id=entry.gem_id,
            gem_level=entry.gem_level,
        )

    def _refresh_bound(self, gem_id: str) -> None:
        if any(
                entry.gem_id == gem_id
                for sockets in self._equipment.values()
                for entry in sockets.values()):
            self._bound.add(gem_id)
        else:
            self._bound.discard(gem_id)

    def _recompute_resonance(self, equipment_id: str) -> ResonanceState:
        sockets = self._equipment.get(equipment_id)
        state = self._calculate_resonance(
            sockets, self.resonance_threshold, self.bonus_per_gem)
        if sockets is not None:
            self._resonance[equipment_id] = state
        return state

    @staticmethod
    def _calculate_resonance(
            sockets: dict[str, _SocketEntry] | None,
            threshold: int,
            bonus_per_gem: int) -> ResonanceState:
        if not sockets:
            return ResonanceState(
                active=False, color=None, count=0, bonus=0)
        counts: dict[str, int] = {}
        colors: list[str] = []
        for entry in sockets.values():
            if entry.gem_id is None:
                continue
            color = entry.color
            if color not in counts:
                counts[color] = 0
                colors.append(color)
            counts[color] += 1

        if not colors:
            state = ResonanceState(
                active=False, color=None, count=0, bonus=0)
        else:
            dominant = colors[0]
            for color in colors[1:]:
                if counts[color] > counts[dominant]:
                    dominant = color
            count = counts[dominant]
            active = count >= threshold
            state = ResonanceState(
                active=active,
                color=dominant,
                count=count,
                bonus=count * bonus_per_gem if active else 0,
            )
        return state

    def _parse_snapshot(self, state: object) -> tuple:
        if not isinstance(state, dict):
            self._invalid_snapshot("state must be an object")
        required = {"sockets", "bag", "bound", "destroyed", "resonance"}
        if not required.issubset(state):
            self._invalid_snapshot("missing required fields")

        threshold = state.get(
            "resonance_threshold", self.resonance_threshold)
        bonus = state.get("bonus_per_gem", self.bonus_per_gem)
        if not self._is_int(threshold) or not self._is_int(bonus):
            self._invalid_snapshot("invalid resonance configuration")
        if threshold < 1 or bonus < 0:
            self._invalid_snapshot("invalid resonance configuration")

        raw_sockets = state["sockets"]
        if not isinstance(raw_sockets, dict):
            self._invalid_snapshot("sockets must be an object")
        equipment: dict[str, dict[str, _SocketEntry]] = {}
        occupied: set[str] = set()
        for equipment_id, raw_entries in raw_sockets.items():
            if not isinstance(equipment_id, str):
                self._invalid_snapshot("invalid equipment id")
            if not isinstance(raw_entries, list):
                self._invalid_snapshot("sockets must be a list")
            entries: dict[str, _SocketEntry] = {}
            for raw_entry in raw_entries:
                if not isinstance(raw_entry, dict):
                    self._invalid_snapshot("invalid socket entry")
                if not {"socket_id", "color", "gem_id", "gem_level",
                        "player_id"}.issubset(raw_entry):
                    self._invalid_snapshot("incomplete socket entry")
                socket_id = raw_entry["socket_id"]
                color = raw_entry["color"]
                gem_id = raw_entry["gem_id"]
                gem_level = raw_entry["gem_level"]
                player_id = raw_entry["player_id"]
                if not isinstance(socket_id, str) or not isinstance(color, str):
                    self._invalid_snapshot("invalid socket fields")
                if socket_id in entries:
                    self._invalid_snapshot("duplicate socket")
                if gem_id is None:
                    if gem_level != 0 or player_id is not None:
                        self._invalid_snapshot("invalid empty socket")
                else:
                    if (not isinstance(gem_id, str)
                            or not self._is_int(gem_level) or gem_level < 1
                            or not isinstance(player_id, str)):
                        self._invalid_snapshot("invalid occupied socket")
                    occupied.add(gem_id)
                entries[socket_id] = _SocketEntry(
                    socket_id=socket_id,
                    color=color,
                    gem_id=gem_id,
                    gem_level=gem_level,
                    player_id=player_id,
                )
            equipment[equipment_id] = entries

        raw_bound = state["bound"]
        if not isinstance(raw_bound, (list, tuple)):
            self._invalid_snapshot("bound must be a list")
        if any(not isinstance(gem_id, str) for gem_id in raw_bound):
            self._invalid_snapshot("invalid bound gem")
        bound = set(raw_bound)
        if len(bound) != len(raw_bound) or bound != occupied:
            self._invalid_snapshot("inconsistent bound gems")

        raw_bag = state["bag"]
        if not isinstance(raw_bag, dict):
            self._invalid_snapshot("bag must be an object")
        bag: dict[str, dict[str, _BagEntry]] = {}
        for player_id, raw_gems in raw_bag.items():
            if not isinstance(player_id, str) or not isinstance(raw_gems, dict):
                self._invalid_snapshot("invalid bag")
            gems: dict[str, _BagEntry] = {}
            for gem_id, raw_gem in raw_gems.items():
                if not isinstance(gem_id, str) or not isinstance(raw_gem, dict):
                    self._invalid_snapshot("invalid bag entry")
                if not {"color", "level", "count"}.issubset(raw_gem):
                    self._invalid_snapshot("incomplete bag entry")
                color = raw_gem["color"]
                level = raw_gem["level"]
                count = raw_gem["count"]
                if (not isinstance(color, str) or not self._is_int(level)
                        or level < 1 or not self._is_int(count) or count < 0):
                    self._invalid_snapshot("invalid bag entry")
                gems[gem_id] = _BagEntry(
                    color=color, level=level, count=count)
            bag[player_id] = gems

        raw_destroyed = state["destroyed"]
        if not isinstance(raw_destroyed, dict):
            self._invalid_snapshot("destroyed must be an object")
        destroyed: dict[str, list[str]] = {}
        for player_id, gems in raw_destroyed.items():
            if not isinstance(player_id, str):
                self._invalid_snapshot("invalid destroyed player")
            if not isinstance(gems, (list, tuple)):
                self._invalid_snapshot("invalid destroyed gems")
            if any(not isinstance(gem_id, str) for gem_id in gems):
                self._invalid_snapshot("invalid destroyed gem")
            destroyed[player_id] = list(gems)

        raw_resonance = state["resonance"]
        if not isinstance(raw_resonance, dict):
            self._invalid_snapshot("resonance must be an object")
        if set(raw_resonance) != set(equipment):
            self._invalid_snapshot("inconsistent resonance equipment")

        resonance: dict[str, ResonanceState] = {}
        for equipment_id, raw_state in raw_resonance.items():
            if not isinstance(raw_state, dict):
                self._invalid_snapshot("invalid resonance state")
            if set(raw_state) != {"active", "color", "count", "bonus"}:
                self._invalid_snapshot("invalid resonance state")
            active = raw_state["active"]
            color = raw_state["color"]
            count = raw_state["count"]
            bonus_value = raw_state["bonus"]
            if (not isinstance(active, bool)
                    or (color is not None and not isinstance(color, str))
                    or not self._is_int(count) or count < 0
                    or not self._is_int(bonus_value) or bonus_value < 0):
                self._invalid_snapshot("invalid resonance state")
            expected = self._calculate_resonance(
                equipment[equipment_id], threshold, bonus)
            if ResonanceState(active, color, count, bonus_value) != expected:
                self._invalid_snapshot("inconsistent resonance state")
            resonance[equipment_id] = expected

        return threshold, bonus, equipment, bag, bound, destroyed, resonance

    @staticmethod
    def _is_int(value: object) -> bool:
        return isinstance(value, int) and not isinstance(value, bool)

    @staticmethod
    def _invalid_snapshot(detail: str) -> None:
        raise SocketError("SNAPSHOT_INVALID", detail)
