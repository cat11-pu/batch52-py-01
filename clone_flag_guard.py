"""clone/clone3 flag admission: mutex masks, per-profile namespace sets, thread-group checks."""

from __future__ import annotations

import copy
import threading
from dataclasses import dataclass

CLONE_VM = 0x00000100
CLONE_FS = 0x00000200
CLONE_FILES = 0x00000400
CLONE_SIGHAND = 0x00000800
CLONE_PARENT = 0x00008000
CLONE_THREAD = 0x00010000
CLONE_NEWNS = 0x00020000
CLONE_NEWCGROUP = 0x02000000
CLONE_NEWUTS = 0x04000000
CLONE_NEWIPC = 0x08000000
CLONE_NEWUSER = 0x10000000
CLONE_NEWPID = 0x20000000
CLONE_NEWNET = 0x40000000

KNOWN_FLAGS = {
    "CLONE_VM": CLONE_VM,
    "CLONE_FS": CLONE_FS,
    "CLONE_FILES": CLONE_FILES,
    "CLONE_SIGHAND": CLONE_SIGHAND,
    "CLONE_PARENT": CLONE_PARENT,
    "CLONE_THREAD": CLONE_THREAD,
    "CLONE_NEWNS": CLONE_NEWNS,
    "CLONE_NEWCGROUP": CLONE_NEWCGROUP,
    "CLONE_NEWUTS": CLONE_NEWUTS,
    "CLONE_NEWIPC": CLONE_NEWIPC,
    "CLONE_NEWUSER": CLONE_NEWUSER,
    "CLONE_NEWPID": CLONE_NEWPID,
    "CLONE_NEWNET": CLONE_NEWNET,
}

KNOWN_MASK = 0
for _value in KNOWN_FLAGS.values():
    KNOWN_MASK |= _value

NAMESPACE_FLAGS = (
    "CLONE_NEWNS",
    "CLONE_NEWCGROUP",
    "CLONE_NEWUTS",
    "CLONE_NEWIPC",
    "CLONE_NEWUSER",
    "CLONE_NEWPID",
    "CLONE_NEWNET",
)

# Kernel-level invalid pairs; they are refused for every profile.
MUTEX_PAIRS = (
    ("CLONE_NEWPID", "CLONE_THREAD"),
    ("CLONE_THREAD", "CLONE_PARENT"),
)

SNAPSHOT_VERSION = 1

_NAMESPACE_SET = frozenset(NAMESPACE_FLAGS)
_STAT_KEYS = ("admitted", "refused", "active", "peak")


def _default_profiles() -> dict[str, "ProfileRule"]:
    return {
        "sandbox-default": ProfileRule(
            name="sandbox-default",
            namespaces=(
                "CLONE_NEWCGROUP",
                "CLONE_NEWIPC",
                "CLONE_NEWNET",
                "CLONE_NEWNS",
                "CLONE_NEWPID",
                "CLONE_NEWUSER",
                "CLONE_NEWUTS",
            ),
            forbidden=(
                ("CLONE_NEWUSER", "CLONE_FS"),
                ("CLONE_NEWPID", "CLONE_NEWUSER"),
            ),
        ),
        "thread-worker": ProfileRule(
            name="thread-worker",
            namespaces=(),
            forbidden=(),
        ),
        "privileged-build": ProfileRule(
            name="privileged-build",
            namespaces=tuple(NAMESPACE_FLAGS),
            forbidden=(),
        ),
    }


def _new_counters() -> dict[str, int]:
    return {"admitted": 0, "refused": 0, "active": 0, "peak": 0}


def _unknown_bit_names(flags: int) -> tuple[str, ...]:
    extra = flags & ~KNOWN_MASK
    names: list[str] = []
    bit = 0
    while extra:
        if extra & 1:
            names.append(f"BIT_{bit}")
        extra >>= 1
        bit += 1
    return tuple(names)


class CloneFlagError(ValueError):
    """Raised when a flag table or a counter operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class FlagVerdict:
    allowed: bool
    code: str
    conflicts: tuple[str, ...]
    reason: str


@dataclass(frozen=True)
class ProfileRule:
    name: str
    namespaces: tuple[str, ...]
    forbidden: tuple[tuple[str, str], ...]


class CloneFlagGuard:
    """Decide whether a clone flag mask may create a process under a profile."""

    def __init__(self, *, max_concurrent: int = 8,
                 profiles: dict[str, ProfileRule] | None = None) -> None:
        self.max_concurrent = max_concurrent
        self._lock = threading.RLock()
        self._generation = 0
        self._stats: dict[str, dict[str, int]] = {}
        if profiles is None:
            self._profiles = _default_profiles()
        else:
            self._profiles = self._validate_table(profiles)

    def parse_flags(self, names) -> int:
        mask = 0
        for name in names:
            value = KNOWN_FLAGS.get(name)
            if value is None:
                raise CloneFlagError("CLONE_UNKNOWN_FLAG_NAME", name)
            mask |= value
        return mask

    def format_flags(self, mask: int) -> str:
        return f"0x{mask:08x}"

    def flag_names(self, mask: int) -> tuple[str, ...]:
        names: list[str] = []
        value_to_name = {value: name for name, value in KNOWN_FLAGS.items()}
        for bit in range(mask.bit_length()):
            value = 1 << bit
            if mask & value:
                names.append(value_to_name.get(value, f"BIT_{bit}"))
        return tuple(names)

    def describe_profile(self, name: str) -> ProfileRule:
        with self._lock:
            rule = self._profiles.get(name)
            if rule is None:
                raise CloneFlagError("CLONE_PROFILE_UNKNOWN", name)
            return rule

    def check_flags(self, flags: int, *, profile: str = "sandbox-default",
                    target_is_thread: bool = False) -> FlagVerdict:
        with self._lock:
            unknown = _unknown_bit_names(flags)
            if unknown:
                return FlagVerdict(
                    False,
                    "CLONE_UNKNOWN_BIT",
                    unknown,
                    f"unknown flag bits: {', '.join(unknown)}",
                )

            rule = self._profiles.get(profile)
            if rule is None:
                return FlagVerdict(
                    False,
                    "CLONE_PROFILE_UNKNOWN",
                    (),
                    f"unknown profile: {profile}",
                )

            for left, right in MUTEX_PAIRS:
                if (flags & KNOWN_FLAGS[left]) and (flags & KNOWN_FLAGS[right]):
                    conflicts = tuple(sorted((left, right)))
                    return FlagVerdict(
                        False,
                        "CLONE_MUTEX_CONFLICT",
                        conflicts,
                        f"mutually exclusive flags: {conflicts[0]}, {conflicts[1]}",
                    )

            has_thread = bool(flags & CLONE_THREAD)
            if has_thread and not (flags & CLONE_SIGHAND):
                return FlagVerdict(
                    False,
                    "CLONE_INVALID_COMBO",
                    ("CLONE_SIGHAND", "CLONE_THREAD"),
                    "CLONE_THREAD requires CLONE_SIGHAND",
                )
            if has_thread != target_is_thread:
                return FlagVerdict(
                    False,
                    "CLONE_THREAD_GROUP_MISMATCH",
                    ("CLONE_THREAD",),
                    "CLONE_THREAD does not match the target creation type",
                )

            for left, right in rule.forbidden:
                if (flags & KNOWN_FLAGS[left]) and (flags & KNOWN_FLAGS[right]):
                    conflicts = tuple(sorted((left, right)))
                    return FlagVerdict(
                        False,
                        "CLONE_FORBIDDEN_COMBO",
                        conflicts,
                        f"forbidden combination under profile {profile}: "
                        f"{conflicts[0]}, {conflicts[1]}",
                    )

            allowed_ns = frozenset(rule.namespaces)
            ns_offenders = sorted(
                name
                for name in NAMESPACE_FLAGS
                if (flags & KNOWN_FLAGS[name]) and name not in allowed_ns
            )
            if ns_offenders:
                return FlagVerdict(
                    False,
                    "CLONE_NS_NOT_ALLOWED",
                    tuple(ns_offenders),
                    f"namespace flags not allowed by profile {profile}: "
                    f"{', '.join(ns_offenders)}",
                )

            return FlagVerdict(True, "CLONE_OK", (), "")

    def explain(self, flags: int, *, profile: str = "sandbox-default") -> tuple[str, ...]:
        with self._lock:
            rule = self._profiles.get(profile)
            reasons: list[str] = []
            for name in self.flag_names(flags):
                if name.startswith("BIT_"):
                    reasons.append(f"{name}: unknown flag bit")
                elif rule is None:
                    reasons.append(f"{name}: unknown profile {profile}")
                elif name in _NAMESPACE_SET and name not in rule.namespaces:
                    reasons.append(f"{name}: not allowed by profile {profile}")
            return tuple(reasons)

    def admit(self, flags: int, *, profile: str = "sandbox-default") -> FlagVerdict:
        verdict = self.check_flags(flags, profile=profile)
        with self._lock:
            counters = self._stats.setdefault(profile, _new_counters())
            if not verdict.allowed:
                counters["refused"] += 1
                return verdict
            if counters["active"] >= self.max_concurrent:
                counters["refused"] += 1
                return FlagVerdict(
                    False,
                    "CLONE_LIMIT_EXCEEDED",
                    (),
                    f"concurrency limit {self.max_concurrent} reached for profile {profile}",
                )
            counters["admitted"] += 1
            counters["active"] += 1
            if counters["active"] > counters["peak"]:
                counters["peak"] = counters["active"]
            return verdict

    def finish(self, profile: str) -> None:
        with self._lock:
            counters = self._stats.get(profile)
            if counters is None or counters["active"] == 0:
                raise CloneFlagError("CLONE_LIMIT_UNDERFLOW", profile)
            counters["active"] -= 1

    def rate_stats(self) -> dict:
        with self._lock:
            return {
                key: {profile: counters[key] for profile, counters in self._stats.items()}
                for key in _STAT_KEYS
            }

    def install_profiles(self, profiles: dict[str, ProfileRule]) -> int:
        new_table = self._validate_table(profiles)
        with self._lock:
            self._profiles = new_table
            self._generation += 1
            return self._generation

    def table_generation(self) -> int:
        with self._lock:
            return self._generation

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "version": SNAPSHOT_VERSION,
                "generation": self._generation,
                "profiles": copy.deepcopy(self._profiles),
                "stats": {
                    key: {profile: counters[key]
                          for profile, counters in self._stats.items()}
                    for key in _STAT_KEYS
                },
            }

    def restore(self, state: dict) -> None:
        profiles, generation, stats = self._validate_snapshot(state)
        with self._lock:
            self._profiles = profiles
            self._generation = generation
            self._stats = stats

    @staticmethod
    def _validate_table(profiles: object) -> dict[str, ProfileRule]:
        if not isinstance(profiles, dict) or not profiles:
            raise CloneFlagError("CLONE_PROFILE_INVALID", "profile table must be a non-empty mapping")
        validated: dict[str, ProfileRule] = {}
        for key, rule in profiles.items():
            if not isinstance(key, str) or not isinstance(rule, ProfileRule):
                raise CloneFlagError("CLONE_PROFILE_INVALID", f"invalid profile entry: {key!r}")
            namespaces = tuple(rule.namespaces)
            for name in namespaces:
                if name not in _NAMESPACE_SET:
                    raise CloneFlagError("CLONE_PROFILE_INVALID", f"unknown namespace flag: {name}")
            forbidden: list[tuple[str, str]] = []
            for pair in rule.forbidden:
                if (not isinstance(pair, (tuple, list)) or len(pair) != 2
                        or pair[0] not in KNOWN_FLAGS or pair[1] not in KNOWN_FLAGS):
                    raise CloneFlagError(
                        "CLONE_PROFILE_INVALID",
                        f"invalid forbidden combination in profile {key}: {pair!r}",
                    )
                forbidden.append((pair[0], pair[1]))
            validated[key] = ProfileRule(
                name=rule.name,
                namespaces=namespaces,
                forbidden=tuple(forbidden),
            )
        return validated

    @staticmethod
    def _validate_snapshot(
            state: object) -> tuple[dict[str, ProfileRule], int, dict[str, dict[str, int]]]:
        if not isinstance(state, dict):
            raise CloneFlagError("CLONE_SNAPSHOT_INVALID", "snapshot must be a mapping")
        if state.get("version") != SNAPSHOT_VERSION:
            raise CloneFlagError("CLONE_SNAPSHOT_INVALID", "unsupported snapshot version")
        generation = state.get("generation")
        if not isinstance(generation, int) or isinstance(generation, bool) or generation < 0:
            raise CloneFlagError("CLONE_SNAPSHOT_INVALID", "invalid generation")
        try:
            profiles = CloneFlagGuard._validate_table(state.get("profiles"))
        except CloneFlagError as exc:
            if exc.code == "CLONE_PROFILE_INVALID":
                raise CloneFlagError("CLONE_SNAPSHOT_INVALID", exc.detail) from exc
            raise
        stats_state = state.get("stats")
        if not isinstance(stats_state, dict) or set(stats_state) != set(_STAT_KEYS):
            raise CloneFlagError("CLONE_SNAPSHOT_INVALID", "invalid stats section")
        restored_stats: dict[str, dict[str, int]] = {}
        for key in _STAT_KEYS:
            section = stats_state[key]
            if not isinstance(section, dict):
                raise CloneFlagError("CLONE_SNAPSHOT_INVALID", f"invalid stats section: {key}")
            for profile, value in section.items():
                if not isinstance(profile, str) or not isinstance(value, int) \
                        or isinstance(value, bool) or value < 0:
                    raise CloneFlagError(
                        "CLONE_SNAPSHOT_INVALID",
                        f"invalid counter {key} for profile {profile!r}",
                    )
                restored_stats.setdefault(profile, _new_counters())[key] = value
        return copy.deepcopy(profiles), generation, copy.deepcopy(restored_stats)
