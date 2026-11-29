"""Keybind profile store: per-device profiles, combo conflict detection, version sync."""

from __future__ import annotations

import threading
from dataclasses import dataclass


MODIFIER_ORDER = ("ctrl", "alt", "shift", "meta")
_MODIFIER_SET = frozenset(MODIFIER_ORDER)


class KeybindError(ValueError):
    """Raised when a keybind operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class DeviceProfile:
    device: str
    version: int
    bindings: dict


@dataclass(frozen=True)
class MergeResult:
    applied: bool
    version: int
    adopted: tuple


class KeybindProfileStore:
    """Per-device keybind profiles with monotonic versions and conflict checks."""

    DEFAULT_BINDINGS = {
        "jump": ("space",),
        "attack": ("mouse_left",),
        "interact": ("e",),
        "inventory": ("i",),
    }

    def __init__(self, *, defaults=None, actions=None,
                 devices=("keyboard", "gamepad"), version_start: int = 1) -> None:
        raw_defaults = dict(defaults) if defaults is not None else dict(self.DEFAULT_BINDINGS)
        self._devices = tuple(devices)
        if not self._devices:
            raise KeybindError("INVALID_CONFIG", "devices must not be empty")
        if len(set(self._devices)) != len(self._devices):
            raise KeybindError("INVALID_CONFIG", "devices must be unique")
        if actions is not None:
            self._actions = tuple(actions)
        else:
            self._actions = tuple(sorted(raw_defaults))
        if not self._actions:
            raise KeybindError("INVALID_CONFIG", "actions must not be empty")
        self._action_set = frozenset(self._actions)
        self._defaults = {}
        for action, combo in raw_defaults.items():
            try:
                self._defaults[action] = self.normalize_combo(combo)
            except KeybindError as exc:
                raise KeybindError("INVALID_CONFIG", action) from exc
        self.version_start = version_start
        self._locks = {device: threading.Lock() for device in self._devices}
        self._profiles = {
            device: {"version": version_start, "bindings": {}}
            for device in self._devices
        }

    def _require_device(self, device: str) -> None:
        if device not in self._locks:
            raise KeybindError("UNKNOWN_DEVICE", device)

    def _require_action(self, action: str) -> None:
        if action not in self._action_set:
            raise KeybindError("UNKNOWN_ACTION", action)

    def normalize_combo(self, combo) -> tuple:
        if isinstance(combo, (str, bytes)):
            raise KeybindError("INVALID_COMBO", combo)
        try:
            keys = list(combo)
        except TypeError as exc:
            raise KeybindError("INVALID_COMBO", combo) from exc
        if not keys:
            raise KeybindError("INVALID_COMBO", combo)
        modifiers = set()
        mains = []
        for key in keys:
            if not isinstance(key, str):
                raise KeybindError("INVALID_COMBO", combo)
            normalized = key.strip().lower()
            if not normalized:
                raise KeybindError("INVALID_COMBO", combo)
            if normalized in _MODIFIER_SET:
                modifiers.add(normalized)
            else:
                mains.append(normalized)
        if len(mains) != 1:
            raise KeybindError("INVALID_COMBO", combo)
        ordered = [mod for mod in MODIFIER_ORDER if mod in modifiers]
        return tuple(ordered + mains)

    def bind(self, device: str, action: str, combo) -> int:
        self._require_device(device)
        self._require_action(action)
        normalized = self.normalize_combo(combo)
        with self._locks[device]:
            conflict = self.detect_conflict(device, normalized, exclude_action=action)
            if conflict is not None:
                raise KeybindError("CONFLICT", conflict)
            profile = self._profiles[device]
            if action not in profile["bindings"]:
                profile["bindings"][action] = normalized
            profile["version"] += 1
            return profile["version"]

    def unbind(self, device: str, action: str) -> int:
        self._require_device(device)
        self._require_action(action)
        with self._locks[device]:
            profile = self._profiles[device]
            profile["bindings"][action] = ()
            profile["version"] += 1
            return profile["version"]

    def binding_of(self, device: str, action: str):
        self._require_device(device)
        self._require_action(action)
        return self._profiles[device]["bindings"].get(action)

    def effective_binding(self, device: str, action: str) -> tuple:
        self._require_device(device)
        self._require_action(action)
        binding = self._profiles[device]["bindings"].get(action)
        if binding is None:
            return self._defaults.get(action)
        return binding

    def bindings(self, device: str) -> dict:
        self._require_device(device)
        return dict(self._profiles[device]["bindings"])

    def detect_conflict(self, device: str, combo, *,
                        exclude_action: str | None = None) -> str | None:
        self._require_device(device)
        normalized = self.normalize_combo(combo)
        bindings = self._profiles[device]["bindings"]
        for action in sorted(self._actions):
            if action == exclude_action:
                continue
            if bindings.get(action) == normalized:
                return action
        return None

    def version_of(self, device: str) -> int:
        self._require_device(device)
        return self._profiles[device]["version"]

    def merge(self, device: str, remote: DeviceProfile) -> MergeResult:
        self._require_device(device)
        if not isinstance(remote, DeviceProfile):
            raise KeybindError("INVALID_PROFILE", remote)
        if remote.device != device:
            raise KeybindError("DEVICE_MISMATCH", remote.device)
        version = remote.version
        bindings = remote.bindings
        if (not isinstance(version, int) or isinstance(version, bool)
                or not isinstance(bindings, dict)):
            raise KeybindError("INVALID_PROFILE", remote)
        normalized = {}
        for action, combo in bindings.items():
            if action not in self._action_set:
                raise KeybindError("INVALID_PROFILE", action)
            normalized[action] = self._normalize_stored(combo)
        with self._locks[device]:
            profile = self._profiles[device]
            if version <= profile["version"]:
                return MergeResult(False, profile["version"], ())
            profile["version"] = version
            profile["bindings"] = normalized
            return MergeResult(True, version, tuple(sorted(normalized)))

    def _normalize_stored(self, combo) -> tuple:
        if combo == ():
            return ()
        try:
            return self.normalize_combo(combo)
        except KeybindError as exc:
            raise KeybindError("INVALID_PROFILE", combo) from exc

    def reset_to_defaults(self, device: str) -> int:
        self._require_device(device)
        with self._locks[device]:
            profile = self._profiles[device]
            profile["bindings"] = {
                action: binding
                for action, binding in profile["bindings"].items()
                if binding == ()
            }
            profile["version"] += 1
            return profile["version"]

    def devices(self) -> tuple:
        return self._devices

    def snapshot(self) -> dict:
        devices_state = {}
        for device in self._devices:
            with self._locks[device]:
                profile = self._profiles[device]
                devices_state[device] = {
                    "version": profile["version"],
                    "bindings": {
                        action: list(binding)
                        for action, binding in profile["bindings"].items()
                    },
                }
        return {"version_start": self.version_start, "devices": devices_state}

    def restore(self, state: dict) -> None:
        parsed = self._parse_snapshot(state)
        for device in self._devices:
            with self._locks[device]:
                self._profiles[device] = parsed[device]

    def _parse_snapshot(self, state) -> dict:
        try:
            if not isinstance(state, dict):
                raise KeybindError("SNAPSHOT_INVALID", state)
            devices_state = state.get("devices")
            if not isinstance(devices_state, dict):
                raise KeybindError("SNAPSHOT_INVALID", state)
            if set(devices_state) != set(self._devices):
                raise KeybindError("SNAPSHOT_INVALID", state)
            parsed = {}
            for device in self._devices:
                entry = devices_state[device]
                if not isinstance(entry, dict):
                    raise KeybindError("SNAPSHOT_INVALID", state)
                version = entry.get("version")
                bindings = entry.get("bindings")
                if (not isinstance(version, int) or isinstance(version, bool)
                        or version < 0 or not isinstance(bindings, dict)):
                    raise KeybindError("SNAPSHOT_INVALID", state)
                normalized = {}
                for action, combo in bindings.items():
                    if action not in self._action_set:
                        raise KeybindError("SNAPSHOT_INVALID", state)
                    if combo == () or combo == []:
                        normalized[action] = ()
                    else:
                        try:
                            normalized[action] = self.normalize_combo(combo)
                        except KeybindError as exc:
                            raise KeybindError("SNAPSHOT_INVALID", state) from exc
                parsed[device] = {"version": version, "bindings": normalized}
            return parsed
        except KeybindError:
            raise
        except Exception as exc:
            raise KeybindError("SNAPSHOT_INVALID", state) from exc
