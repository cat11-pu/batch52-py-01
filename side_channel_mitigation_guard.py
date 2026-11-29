"""Side channel mitigation posture guard.

Parses vulnerability mitigation status entries, derives the mitigation set a
CPU model requires and reports whether the host is actually compliant.
"""

from __future__ import annotations

import threading

STATES = ("mitigated", "not_affected", "unknown", "vulnerable")
SMT_SENSITIVE = ("l1tf", "mds")
MAX_STATUS_ENTRIES = 4096

_SMT_STATES = ("on", "off", "unknown")

_MODEL_REQUIREMENTS = {
    "intel-xeon-v3": {
        "min_microcode": 0x43,
        "requirements": ("l1tf", "mds", "meltdown"),
    },
    "intel-core-v2": {
        "min_microcode": 0x2A,
        "requirements": ("meltdown", "spectre_v2"),
    },
    "amd-epyc-v1": {
        "min_microcode": 0x0,
        "requirements": (),
    },
}

_STAT_KEYS = ("parsed", "evaluated", "drifts", "baselines")
_BASELINE_KEYS = ("cpu_model", "microcode", "states")
_ENTRY_KEYS = ("state", "smt")


class MitigationError(ValueError):
    """Raised when a mitigation query is refused."""

    def __init__(self, code, detail=None):
        super().__init__(code)
        self.code = code
        self.detail = detail


def _copy_entries(entries):
    return {
        name: {
            "state": detail.get("state"),
            "smt": detail.get("smt"),
        }
        for name, detail in entries.items()
    }


class SideChannelMitigationGuard:
    """Turn mitigation status entries into a compliance verdict."""

    def __init__(self, *, max_status_entries=MAX_STATUS_ENTRIES):
        self.max_status_entries = max_status_entries
        self._lock = threading.Lock()
        self._baseline = None
        self._stats = {key: 0 for key in _STAT_KEYS}

    def _copy_baseline(self):
        if self._baseline is None:
            return None
        return {
            "cpu_model": self._baseline["cpu_model"],
            "microcode": self._baseline["microcode"],
            "states": _copy_entries(self._baseline["states"]),
        }

    def normalize_state(self, text):
        if not isinstance(text, str):
            return "unknown"
        value = text.strip().lower()
        if value.startswith("mitigation"):
            return "mitigated"
        if "vulnerable" in value:
            return "vulnerable"
        if "not affected" in value:
            return "not_affected"
        return "unknown"

    @staticmethod
    def _smt_state(detail):
        value = detail.lower()
        if "smt host state unknown" in value:
            return "unknown"
        if "smt disabled" in value:
            return "off"
        if "smt host state on" in value:
            return "on"
        return None

    def parse_status(self, text):
        with self._lock:
            if not isinstance(text, str):
                raise MitigationError(
                    "MITIGATION_STATUS_INVALID", "status text must be a string"
                )
            lines = [line for line in text.splitlines() if line.strip()]
            if not lines:
                raise MitigationError(
                    "MITIGATION_STATUS_INVALID", "no status entries found"
                )
            if len(lines) > self.max_status_entries:
                raise MitigationError(
                    "MITIGATION_STATUS_TOO_LARGE",
                    f"{len(lines)} entries exceed limit of "
                    f"{self.max_status_entries}",
                )

            entries = {}
            for line in lines:
                if ":" not in line:
                    raise MitigationError(
                        "MITIGATION_STATUS_INVALID",
                        f"malformed status line: {line!r}",
                    )
                name, detail = line.split(":", 1)
                name = name.strip()
                if not name:
                    raise MitigationError(
                        "MITIGATION_STATUS_INVALID",
                        "status entry name is empty",
                    )
                detail = detail.strip()
                entries[name] = {
                    "state": self.normalize_state(detail),
                    "smt": self._smt_state(detail),
                }

            self._stats["parsed"] += 1
            return entries

    def required_for(self, cpu_model):
        key = cpu_model.strip().lower() if isinstance(cpu_model, str) else None
        spec = _MODEL_REQUIREMENTS.get(key)
        if spec is None:
            raise MitigationError(
                "MITIGATION_MODEL_UNKNOWN",
                f"unknown cpu model: {cpu_model!r}",
            )
        return {
            "cpu_model": key,
            "min_microcode": spec["min_microcode"],
            "requirements": tuple(sorted(spec["requirements"])),
        }

    def smt_sensitive(self):
        return tuple(SMT_SENSITIVE)

    def evaluate(self, entries, *, cpu_model=None, microcode=None):
        with self._lock:
            if not isinstance(entries, dict) or not entries:
                raise MitigationError(
                    "MITIGATION_EMPTY_INPUT", "no status entries supplied"
                )

            spec = self.required_for(cpu_model)
            microcode_stale = (
                type(microcode) is not int
                or microcode < spec["min_microcode"]
            )
            items = []
            blocking = []
            missing = []

            for name in spec["requirements"]:
                entry = entries.get(name)
                if not isinstance(entry, dict):
                    missing.append(name)
                    blocking.append(name)
                    items.append(
                        {
                            "name": name,
                            "verdict": "pending",
                            "state": None,
                            "smt": None,
                        }
                    )
                    continue

                state = entry.get("state")
                smt = entry.get("smt")
                if state == "vulnerable":
                    verdict = "vulnerable"
                elif state == "not_affected":
                    verdict = "compliant"
                elif state == "mitigated":
                    if microcode_stale:
                        verdict = "pending"
                    elif name in SMT_SENSITIVE and smt in ("unknown", "on"):
                        verdict = "pending"
                    else:
                        verdict = "compliant"
                else:
                    verdict = "pending"

                items.append(
                    {
                        "name": name,
                        "verdict": verdict,
                        "state": state,
                        "smt": smt,
                    }
                )
                if verdict != "compliant":
                    blocking.append(name)

            if any(item["verdict"] == "vulnerable" for item in items):
                overall = "vulnerable"
            elif any(item["verdict"] == "pending" for item in items):
                overall = "pending"
            else:
                overall = "compliant"

            self._stats["evaluated"] += 1
            return {
                "verdict": overall,
                "items": items,
                "blocking": tuple(blocking),
                "missing": tuple(missing),
            }

    def record_baseline(self, cpu_model, microcode, entries):
        with self._lock:
            self._baseline = {
                "cpu_model": cpu_model,
                "microcode": microcode,
                "states": _copy_entries(entries),
            }
            self._stats["baselines"] += 1
            return self._copy_baseline()

    def baseline(self):
        with self._lock:
            return self._copy_baseline()

    def drift(self, baseline):
        with self._lock:
            self._validate_baseline(baseline)
            current = self._baseline or {
                "cpu_model": None,
                "microcode": None,
                "states": {},
            }

            diffs = []
            if baseline["cpu_model"] != current["cpu_model"]:
                diffs.append(
                    (
                        "cpu_model",
                        baseline["cpu_model"],
                        current["cpu_model"],
                    )
                )
            if baseline["microcode"] != current["microcode"]:
                diffs.append(
                    (
                        "microcode",
                        baseline["microcode"],
                        current["microcode"],
                    )
                )

            old_states = baseline["states"]
            new_states = current["states"]
            for name in sorted(set(old_states) | set(new_states)):
                old_state = (
                    old_states[name]["state"] if name in old_states else None
                )
                new_state = (
                    new_states[name]["state"] if name in new_states else None
                )
                if old_state != new_state:
                    diffs.append((name, old_state, new_state))

            self._stats["drifts"] += 1
            return tuple(diffs)

    def snapshot(self):
        with self._lock:
            return {
                "baseline": self._copy_baseline(),
                "stats": dict(self._stats),
            }

    def restore(self, state):
        with self._lock:
            self._validate_snapshot(state)
            snapshot_baseline = state["baseline"]
            restored_baseline = (
                None
                if snapshot_baseline is None
                else {
                    "cpu_model": snapshot_baseline["cpu_model"],
                    "microcode": snapshot_baseline["microcode"],
                    "states": _copy_entries(snapshot_baseline["states"]),
                }
            )

            self._baseline = restored_baseline
            self._stats = dict(state["stats"])
            return {
                "baseline": self._copy_baseline(),
                "stats": dict(self._stats),
            }

    def stats(self):
        with self._lock:
            return dict(self._stats)

    @staticmethod
    def _validate_baseline(baseline):
        if (
            not isinstance(baseline, dict)
            or set(baseline) != set(_BASELINE_KEYS)
        ):
            raise MitigationError(
                "MITIGATION_SNAPSHOT_INVALID", "baseline structure invalid"
            )

        cpu_model = baseline["cpu_model"]
        if cpu_model is not None and not isinstance(cpu_model, str):
            raise MitigationError(
                "MITIGATION_SNAPSHOT_INVALID",
                "baseline cpu_model must be a string or None",
            )

        microcode = baseline["microcode"]
        if microcode is not None and not isinstance(microcode, int):
            raise MitigationError(
                "MITIGATION_SNAPSHOT_INVALID",
                "baseline microcode must be an integer or None",
            )

        states = baseline["states"]
        if not isinstance(states, dict):
            raise MitigationError(
                "MITIGATION_SNAPSHOT_INVALID",
                "baseline states must be a mapping",
            )
        for name, entry in states.items():
            if (
                not isinstance(name, str)
                or not isinstance(entry, dict)
                or set(entry) != set(_ENTRY_KEYS)
            ):
                raise MitigationError(
                    "MITIGATION_SNAPSHOT_INVALID",
                    "baseline state entries must be name to detail mappings",
                )
            if entry["state"] not in STATES:
                raise MitigationError(
                    "MITIGATION_SNAPSHOT_INVALID",
                    f"baseline state for {name!r} is not one of {STATES}",
                )
            if entry["smt"] not in (None,) + _SMT_STATES:
                raise MitigationError(
                    "MITIGATION_SNAPSHOT_INVALID",
                    f"baseline smt state for {name!r} is invalid",
                )

    def _validate_snapshot(self, state):
        if not isinstance(state, dict) or set(state) != {"baseline", "stats"}:
            raise MitigationError(
                "MITIGATION_SNAPSHOT_INVALID",
                "snapshot must contain baseline and stats",
            )

        stats = state["stats"]
        if (
            not isinstance(stats, dict)
            or set(stats) != set(_STAT_KEYS)
            or any(
                type(value) is not int or value < 0
                for value in stats.values()
            )
        ):
            raise MitigationError(
                "MITIGATION_SNAPSHOT_INVALID",
                "snapshot stats structure invalid",
            )

        baseline = state["baseline"]
        if baseline is not None:
            self._validate_baseline(baseline)
