"""Keybind profile store: per-device profiles, combo conflict detection, version sync."""

from __future__ import annotations

from dataclasses import dataclass


MODIFIER_ORDER = ("ctrl", "alt", "shift", "meta")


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
        self.defaults = dict(defaults) if defaults is not None else dict(self.DEFAULT_BINDINGS)
        self.actions = tuple(actions) if actions is not None else tuple(sorted(self.defaults))
        self.devices = tuple(devices)
        self.version_start = version_start
        self._profiles = {}

    def normalize_combo(self, combo) -> tuple:
        raise NotImplementedError

    def bind(self, device: str, action: str, combo) -> int:
        raise NotImplementedError

    def unbind(self, device: str, action: str) -> int:
        raise NotImplementedError

    def binding_of(self, device: str, action: str):
        raise NotImplementedError

    def effective_binding(self, device: str, action: str) -> tuple:
        raise NotImplementedError

    def bindings(self, device: str) -> dict:
        raise NotImplementedError

    def detect_conflict(self, device: str, combo, *,
                        exclude_action: str | None = None) -> str | None:
        raise NotImplementedError

    def version_of(self, device: str) -> int:
        raise NotImplementedError

    def merge(self, device: str, remote: DeviceProfile) -> MergeResult:
        raise NotImplementedError

    def reset_to_defaults(self, device: str) -> int:
        raise NotImplementedError

    def devices(self) -> tuple:
        raise NotImplementedError

    def snapshot(self) -> dict:
        raise NotImplementedError

    def restore(self, state: dict) -> None:
        raise NotImplementedError
