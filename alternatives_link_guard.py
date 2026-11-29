"""Alternative link groups: priority arbitration, manual pinning, transactional switching."""

from __future__ import annotations

import copy
import os
import re
import threading
from collections.abc import Mapping
from dataclasses import dataclass

MODES = ("auto", "manual")
MAX_PRIORITY = 32767
NAME_MAX = 64
SNAPSHOT_VERSION = 1

_NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_STAT_KEYS = ("groups", "candidates", "installs", "replaced", "switches",
              "recalculations", "refused")


class AlternativesError(ValueError):
    """Raised when a link group operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Candidate:
    group: str
    path: str
    priority: int
    slaves: tuple[tuple[str, str], ...]
    index: int


@dataclass(frozen=True)
class LinkTarget:
    name: str
    link_path: str
    target: str | None


@dataclass(frozen=True)
class LinkState:
    group: str
    mode: str
    master_link: str
    master_target: str | None
    slaves: tuple[LinkTarget, ...]
    generation: int


@dataclass(frozen=True)
class GroupState:
    name: str
    master_link: str
    slaves: tuple[tuple[str, str], ...]
    mode: str
    selection: str | None
    generation: int


@dataclass(frozen=True)
class SwitchResult:
    group: str
    status: str
    previous_target: str | None
    target: str | None
    generation: int


class AlternativesGuard:
    """Pick a candidate per link group and keep master plus slave links in step."""

    def __init__(self, *, max_groups: int = 128, max_candidates: int = 64) -> None:
        self.max_groups = max_groups
        self.max_candidates = max_candidates
        self._lock = threading.RLock()
        self._groups: dict[str, dict] = {}
        self._targets: dict[str, tuple[bool, bool]] = {}
        self._counters = {"installs": 0, "replaced": 0, "switches": 0,
                          "recalculations": 0, "refused": 0}

    def _fail(self, code: str, detail: object = None) -> None:
        with self._lock:
            self._counters["refused"] += 1
        raise AlternativesError(code, detail)

    @staticmethod
    def _is_int(value: object) -> bool:
        return isinstance(value, int) and not isinstance(value, bool)

    def _check_name(self, name: object, *, what: str) -> str:
        if not isinstance(name, str) or _NAME_RE.fullmatch(name) is None:
            self._fail("ALTERNATIVES_INVALID_ARGUMENT",
                       f"{what} must match [A-Za-z0-9._-]{{1,64}}")
        return name

    def _check_path(self, path: object, *, what: str = "path") -> str:
        if (not isinstance(path, str) or not path or "\x00" in path
                or not os.path.isabs(path)):
            self._fail("ALTERNATIVES_INVALID_ARGUMENT",
                       f"{what} must be an absolute path")
        return path

    def _check_priority(self, priority: object) -> int:
        if (not self._is_int(priority) or priority < 0
                or priority > MAX_PRIORITY):
            self._fail("ALTERNATIVES_INVALID_ARGUMENT",
                       f"priority must be an integer in 0..{MAX_PRIORITY}")
        return priority

    def _require_group(self, name: str) -> dict:
        if not isinstance(name, str):
            self._fail("ALTERNATIVES_UNKNOWN_GROUP", name)
        group = self._groups.get(name)
        if group is None:
            self._fail("ALTERNATIVES_UNKNOWN_GROUP", name)
        return group

    def _parse_group_slaves(self, slaves: object) -> tuple[tuple[str, str], ...]:
        if slaves is None:
            return ()
        if not isinstance(slaves, Mapping):
            self._fail("ALTERNATIVES_INVALID_ARGUMENT", "slaves must be a mapping")
        parsed: list[tuple[str, str]] = []
        for name, link_path in slaves.items():
            self._check_name(name, what="slave name")
            self._check_path(link_path, what=f"slave link {name!r}")
            parsed.append((name, link_path))
        parsed.sort(key=lambda item: item[0])
        return tuple(parsed)

    def _parse_candidate_slaves(
            self, group: dict,
            slaves: object) -> tuple[tuple[str, str], ...]:
        expected = [name for name, _ in group["slaves"]]
        expected_set = set(expected)
        if slaves is None:
            supplied: dict = {}
        elif isinstance(slaves, Mapping):
            supplied = dict(slaves)
        else:
            self._fail("ALTERNATIVES_INVALID_ARGUMENT",
                       "candidate slaves must be a mapping")

        unknown = set(supplied) - expected_set
        if unknown:
            self._fail("ALTERNATIVES_UNKNOWN_SLAVE", sorted(unknown))
        missing = expected_set - set(supplied)
        if missing:
            self._fail("ALTERNATIVES_SLAVE_INCOMPLETE", sorted(missing))

        parsed: list[tuple[str, str]] = []
        for name in expected:
            target = supplied[name]
            self._check_path(target, what=f"slave target {name!r}")
            parsed.append((name, target))
        return tuple(parsed)

    def _sort_candidates(self, group: dict) -> None:
        group["candidates"].sort(key=lambda c: (-c.priority, c.index))

    @staticmethod
    def _find_candidate(group: dict, path: str) -> Candidate | None:
        for candidate in group["candidates"]:
            if candidate.path == path:
                return candidate
        return None

    def _target_usable(self, path: str) -> bool:
        exists, executable = self._targets.get(path, (True, True))
        return exists and executable

    def _validate_targets(self, candidate: Candidate | None) -> None:
        if candidate is None:
            return
        paths = [candidate.path]
        paths.extend(target for _, target in candidate.slaves)
        for path in paths:
            if not self._target_usable(path):
                self._fail("ALTERNATIVES_TARGET_UNUSABLE", path)

    def _link_state_locked(self, group: dict) -> LinkState:
        candidate = self._find_candidate(group, group["selection"])
        slave_targets: dict[str, str] = {}
        master_target = None
        if candidate is not None:
            master_target = candidate.path
            slave_targets = dict(candidate.slaves)
        slaves = tuple(
            LinkTarget(name, link_path, slave_targets.get(name))
            for name, link_path in group["slaves"]
        )
        return LinkState(
            group=group["name"],
            mode=group["mode"],
            master_link=group["master_link"],
            master_target=master_target,
            slaves=slaves,
            generation=group["generation"],
        )

    def _group_state_locked(self, group: dict) -> GroupState:
        return GroupState(
            name=group["name"],
            master_link=group["master_link"],
            slaves=group["slaves"],
            mode=group["mode"],
            selection=group["selection"],
            generation=group["generation"],
        )

    def _verify_link_plan(self, group: dict) -> None:
        """Guard the commit: the master and every slave must describe one candidate."""
        candidate = self._find_candidate(group, group["selection"])
        if candidate is None:
            if group["selection"] is not None:
                raise RuntimeError("selected candidate is missing")
            return
        expected_names = tuple(name for name, _ in group["slaves"])
        if tuple(name for name, _ in candidate.slaves) != expected_names:
            raise RuntimeError("candidate slave table is out of sync")
        expected_targets = dict(candidate.slaves)
        state = self._link_state_locked(group)
        if state.master_target != candidate.path:
            raise RuntimeError("master link does not match the candidate")
        if any(link.target != expected_targets.get(link.name)
               for link in state.slaves):
            raise RuntimeError("slave links do not match the candidate")

    def _commit_selection_locked(
            self, group: dict, selection: str | None, *, mode: str,
            increment_generation: bool) -> None:
        previous = (group["selection"], group["mode"], group["generation"])
        try:
            group["selection"] = selection
            group["mode"] = mode
            if increment_generation:
                group["generation"] += 1
            self._verify_link_plan(group)
        except Exception:
            group["selection"], group["mode"], group["generation"] = previous
            raise

    def _auto_recalculate_locked(self, group: dict, *, count: bool = True,
                                 validate: bool = True) -> SwitchResult:
        best = group["candidates"][0] if group["candidates"] else None
        if validate:
            self._validate_targets(best)

        previous_target = group["selection"]
        target = best.path if best is not None else None
        changed = previous_target != target
        self._commit_selection_locked(
            group, target, mode="auto", increment_generation=changed)
        if changed:
            self._counters["switches"] += 1
        if count:
            self._counters["recalculations"] += 1
        return SwitchResult(
            group=group["name"],
            status="switched" if changed else "unchanged",
            previous_target=previous_target,
            target=target,
            generation=group["generation"],
        )

    def _switch_locked(self, group: dict, candidate: Candidate) -> SwitchResult:
        self._validate_targets(candidate)
        previous_target = group["selection"]
        changed = previous_target != candidate.path
        self._commit_selection_locked(
            group, candidate.path, mode="manual",
            increment_generation=changed)
        if changed:
            self._counters["switches"] += 1
        return SwitchResult(
            group=group["name"],
            status="switched" if changed else "unchanged",
            previous_target=previous_target,
            target=candidate.path,
            generation=group["generation"],
        )

    def register_group(self, name: str, *, master_link: str,
                       slaves: dict | None = None) -> GroupState:
        self._check_name(name, what="group name")
        self._check_path(master_link, what="master link")
        parsed_slaves = self._parse_group_slaves(slaves)
        with self._lock:
            if name in self._groups:
                self._fail("ALTERNATIVES_GROUP_EXISTS", name)
            if len(self._groups) >= self.max_groups:
                self._fail("ALTERNATIVES_CAPACITY_EXCEEDED", "groups")
            group = {
                "name": name,
                "master_link": master_link,
                "slaves": parsed_slaves,
                "mode": "auto",
                "selection": None,
                "generation": 0,
                "candidates": [],
                "next_index": 0,
            }
            self._groups[name] = group
            return self._group_state_locked(group)

    def unregister_group(self, name: str) -> GroupState:
        with self._lock:
            group = self._require_group(name)
            state = self._group_state_locked(group)
            del self._groups[name]
            return state

    def install_candidate(self, group: str, path: str, *, priority: int,
                          slaves: dict | None = None) -> Candidate:
        self._check_path(path)
        checked_priority = self._check_priority(priority)
        with self._lock:
            state = self._require_group(group)
            candidate_slaves = self._parse_candidate_slaves(state, slaves)
            existing = self._find_candidate(state, path)
            if existing is None:
                if len(state["candidates"]) >= self.max_candidates:
                    self._fail("ALTERNATIVES_CAPACITY_EXCEEDED", "candidates")
                index = state["next_index"]
                state["next_index"] += 1
                candidate = Candidate(group, path, checked_priority,
                                      candidate_slaves, index)
                state["candidates"].append(candidate)
                self._counters["installs"] += 1
            else:
                candidate = Candidate(group, path, checked_priority,
                                      candidate_slaves, existing.index)
                state["candidates"][
                    state["candidates"].index(existing)] = candidate
                self._counters["replaced"] += 1
            self._sort_candidates(state)
            return candidate

    def remove_candidate(self, group: str, path: str) -> Candidate:
        with self._lock:
            state = self._require_group(group)
            existing = self._find_candidate(state, path)
            if existing is None:
                self._fail("ALTERNATIVES_UNKNOWN_CANDIDATE", path)

            old_candidates = list(state["candidates"])
            old_selection = state["selection"]
            old_generation = state["generation"]
            state["candidates"].remove(existing)

            if state["mode"] == "auto":
                try:
                    self._auto_recalculate_locked(state)
                except Exception:
                    state["candidates"] = old_candidates
                    state["selection"] = old_selection
                    state["generation"] = old_generation
                    raise
            elif old_selection == path:
                self._commit_selection_locked(
                    state, None, mode="manual", increment_generation=True)
                self._counters["switches"] += 1
            return existing

    def candidates(self, group: str) -> tuple[Candidate, ...]:
        with self._lock:
            state = self._require_group(group)
            return tuple(state["candidates"])

    def selected(self, group: str) -> Candidate | None:
        with self._lock:
            state = self._require_group(group)
            return self._find_candidate(state, state["selection"])

    def set_target_state(self, path: str, *, exists: bool = True,
                         executable: bool = True) -> None:
        self._check_path(path)
        if not isinstance(exists, bool) or not isinstance(executable, bool):
            self._fail("ALTERNATIVES_INVALID_ARGUMENT",
                       "exists and executable must be booleans")
        with self._lock:
            self._targets[path] = (exists, executable)

    def links(self, group: str) -> LinkState:
        with self._lock:
            state = self._require_group(group)
            return self._link_state_locked(state)

    def recalculate(self, group: str) -> SwitchResult:
        with self._lock:
            state = self._require_group(group)
            if state["mode"] == "auto":
                return self._auto_recalculate_locked(state)
            self._sort_candidates(state)
            self._counters["recalculations"] += 1
            target = state["selection"]
            return SwitchResult(
                group=group,
                status="unchanged",
                previous_target=target,
                target=target,
                generation=state["generation"],
            )

    def switch(self, group: str, path: str) -> SwitchResult:
        with self._lock:
            state = self._require_group(group)
            candidate = self._find_candidate(state, path)
            if candidate is None:
                self._fail("ALTERNATIVES_UNKNOWN_CANDIDATE", path)
            return self._switch_locked(state, candidate)

    def set_mode(self, group: str, mode: str) -> LinkState:
        with self._lock:
            state = self._require_group(group)
            if mode not in MODES:
                self._fail("ALTERNATIVES_INVALID_MODE", mode)
            if mode == "auto":
                self._auto_recalculate_locked(state)
                return self._link_state_locked(state)
            if state["mode"] != "manual":
                state["mode"] = "manual"
            return self._link_state_locked(state)

    def snapshot(self) -> dict:
        with self._lock:
            groups = {}
            for name, group in self._groups.items():
                groups[name] = {
                    "master_link": group["master_link"],
                    "slaves": {slave: link
                               for slave, link in group["slaves"]},
                    "mode": group["mode"],
                    "selection": group["selection"],
                    "generation": group["generation"],
                    "candidates": [
                        {
                            "group": candidate.group,
                            "path": candidate.path,
                            "priority": candidate.priority,
                            "slaves": {slave: target
                                       for slave, target in candidate.slaves},
                            "index": candidate.index,
                        }
                        for candidate in group["candidates"]
                    ],
                    "next_index": group["next_index"],
                }
            targets = {
                path: {"exists": values[0], "executable": values[1]}
                for path, values in self._targets.items()
            }
            stats = self._stats_locked()
            return copy.deepcopy({
                "version": SNAPSHOT_VERSION,
                "groups": groups,
                "targets": targets,
                "stats": stats,
            })

    def restore(self, state: dict) -> None:
        with self._lock:
            try:
                new_groups = self._parse_snapshot(state)
            except AlternativesError:
                raise
            except Exception as exc:
                self._fail("ALTERNATIVES_SNAPSHOT_INVALID", repr(exc))
            self._groups = new_groups["groups"]
            self._targets = new_groups["targets"]
            self._counters = new_groups["counters"]

    def stats(self) -> dict:
        with self._lock:
            return self._stats_locked()

    def _stats_locked(self) -> dict:
        return {
            "groups": len(self._groups),
            "candidates": sum(len(group["candidates"])
                              for group in self._groups.values()),
            "installs": self._counters["installs"],
            "replaced": self._counters["replaced"],
            "switches": self._counters["switches"],
            "recalculations": self._counters["recalculations"],
            "refused": self._counters["refused"],
        }

    def _snapshot_invalid(self, detail: object = None) -> None:
        self._fail("ALTERNATIVES_SNAPSHOT_INVALID", detail)

    def _snapshot_pairs(self, values: object, *, what: str
                        ) -> list[tuple[str, str]]:
        if isinstance(values, Mapping):
            items = list(values.items())
        elif isinstance(values, (list, tuple)):
            items = []
            for item in values:
                if (not isinstance(item, (list, tuple)) or len(item) != 2):
                    self._snapshot_invalid(f"{what} entries must be pairs")
                items.append((item[0], item[1]))
        else:
            self._snapshot_invalid(f"{what} must be a mapping or pair list")

        parsed: list[tuple[str, str]] = []
        seen: set[str] = set()
        for key, value in items:
            if (not isinstance(key, str) or _NAME_RE.fullmatch(key) is None
                    or key in seen):
                self._snapshot_invalid(f"invalid {what} name")
            seen.add(key)
            if (not isinstance(value, str) or not value
                    or "\x00" in value or not os.path.isabs(value)):
                self._snapshot_invalid(f"invalid {what} path")
            parsed.append((key, value))
        parsed.sort(key=lambda item: item[0])
        return parsed

    def _parse_snapshot(self, state: object) -> dict:
        if not isinstance(state, Mapping):
            self._snapshot_invalid("state must be a dict")
        required = ("version", "groups", "targets", "stats")
        if any(key not in state for key in required):
            self._snapshot_invalid("missing top-level field")
        version = state["version"]
        if (not isinstance(version, int) or isinstance(version, bool)
                or version != SNAPSHOT_VERSION):
            self._snapshot_invalid("unsupported version")

        raw_groups = state["groups"]
        if not isinstance(raw_groups, Mapping):
            self._snapshot_invalid("groups must be a mapping")
        if len(raw_groups) > self.max_groups:
            self._snapshot_invalid("too many groups")

        parsed_groups: dict[str, dict] = {}
        total_candidates = 0
        for name, raw_group in raw_groups.items():
            if not isinstance(name, str) or _NAME_RE.fullmatch(name) is None:
                self._snapshot_invalid("invalid group name")
            if not isinstance(raw_group, Mapping):
                self._snapshot_invalid("group must be a mapping")
            group_keys = ("master_link", "slaves", "mode", "selection",
                          "generation", "candidates", "next_index")
            if any(key not in raw_group for key in group_keys):
                self._snapshot_invalid("missing group field")

            master_link = raw_group["master_link"]
            if (not isinstance(master_link, str) or not master_link
                    or not os.path.isabs(master_link)):
                self._snapshot_invalid("invalid master link")
            mode = raw_group["mode"]
            if mode not in MODES:
                self._snapshot_invalid("invalid mode")
            generation = raw_group["generation"]
            if (not isinstance(generation, int)
                    or isinstance(generation, bool) or generation < 0):
                self._snapshot_invalid("invalid generation")
            next_index = raw_group["next_index"]
            if (not isinstance(next_index, int)
                    or isinstance(next_index, bool) or next_index < 0):
                self._snapshot_invalid("invalid next_index")

            slaves = self._snapshot_pairs(raw_group["slaves"],
                                          what="slave link")
            slave_names = {slave for slave, _ in slaves}

            raw_candidates = raw_group["candidates"]
            if not isinstance(raw_candidates, (list, tuple)):
                self._snapshot_invalid("candidates must be a list")
            if len(raw_candidates) > self.max_candidates:
                self._snapshot_invalid("too many candidates")

            candidates: list[Candidate] = []
            paths: set[str] = set()
            indexes: set[int] = set()
            for raw_candidate in raw_candidates:
                if not isinstance(raw_candidate, Mapping):
                    self._snapshot_invalid("candidate must be a mapping")
                ckeys = ("group", "path", "priority", "slaves", "index")
                if any(key not in raw_candidate for key in ckeys):
                    self._snapshot_invalid("missing candidate field")
                if raw_candidate["group"] != name:
                    self._snapshot_invalid("candidate group mismatch")
                path = raw_candidate["path"]
                if (not isinstance(path, str) or not path
                        or not os.path.isabs(path) or path in paths):
                    self._snapshot_invalid("invalid candidate path")
                priority = raw_candidate["priority"]
                if (not self._is_int(priority) or priority < 0
                        or priority > MAX_PRIORITY):
                    self._snapshot_invalid("invalid candidate priority")
                index = raw_candidate["index"]
                if (not self._is_int(index) or index < 0 or index in indexes):
                    self._snapshot_invalid("invalid candidate index")
                cslaves = self._snapshot_pairs(
                    raw_candidate["slaves"], what="candidate slave")
                if {slave for slave, _ in cslaves} != slave_names:
                    self._snapshot_invalid("candidate slave table mismatch")
                paths.add(path)
                indexes.add(index)
                candidates.append(Candidate(
                    name, path, priority, tuple(cslaves), index))

            candidates.sort(key=lambda c: (-c.priority, c.index))
            if candidates:
                minimum_next = max(c.index for c in candidates) + 1
            else:
                minimum_next = 0
            if next_index < minimum_next:
                self._snapshot_invalid("next_index is not consistent")

            selection = raw_group["selection"]
            if selection is not None and selection not in paths:
                self._snapshot_invalid("selection is not a candidate")

            total_candidates += len(candidates)
            parsed_groups[name] = {
                "name": name,
                "master_link": master_link,
                "slaves": tuple(slaves),
                "mode": mode,
                "selection": selection,
                "generation": generation,
                "candidates": candidates,
                "next_index": next_index,
            }

        raw_targets = state["targets"]
        if not isinstance(raw_targets, Mapping):
            self._snapshot_invalid("targets must be a mapping")
        parsed_targets: dict[str, tuple[bool, bool]] = {}
        for path, raw_target in raw_targets.items():
            if (not isinstance(path, str) or not path
                    or not os.path.isabs(path)):
                self._snapshot_invalid("invalid target path")
            if isinstance(raw_target, Mapping):
                if "exists" not in raw_target or "executable" not in raw_target:
                    self._snapshot_invalid("invalid target state")
                exists = raw_target["exists"]
                executable = raw_target["executable"]
            elif isinstance(raw_target, (list, tuple)) and len(raw_target) == 2:
                exists, executable = raw_target
            else:
                self._snapshot_invalid("invalid target state")
            if not isinstance(exists, bool) or not isinstance(executable, bool):
                self._snapshot_invalid("target flags must be booleans")
            parsed_targets[path] = (exists, executable)

        raw_stats = state["stats"]
        if not isinstance(raw_stats, Mapping):
            self._snapshot_invalid("stats must be a mapping")
        if any(key not in raw_stats for key in _STAT_KEYS):
            self._snapshot_invalid("missing stats field")
        counters: dict[str, int] = {}
        for key in _STAT_KEYS:
            value = raw_stats[key]
            if not self._is_int(value) or value < 0:
                self._snapshot_invalid("invalid stats value")
            counters[key] = value
        if counters["groups"] != len(parsed_groups):
            self._snapshot_invalid("stats group count mismatch")
        if counters["candidates"] != total_candidates:
            self._snapshot_invalid("stats candidate count mismatch")

        return {
            "groups": parsed_groups,
            "targets": parsed_targets,
            "counters": {
                "installs": counters["installs"],
                "replaced": counters["replaced"],
                "switches": counters["switches"],
                "recalculations": counters["recalculations"],
                "refused": counters["refused"],
            },
        }
