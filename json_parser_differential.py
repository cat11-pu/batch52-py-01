"""Differential JSON evaluation: first-value versus last-value duplicate keys."""

from __future__ import annotations

import copy
import hashlib
import json
import math
import threading
from dataclasses import dataclass

HIGH_RISK_SEGMENTS = frozenset({
    "role", "roles", "admin", "is_admin", "uid", "user_id", "owner",
    "tenant", "balance", "plan",
})

SNAPSHOT_VERSION = 1
SNAPSHOT_KEYS = frozenset({"version", "risk", "stats", "cache"})
STAT_KEYS = ("payloads", "cache_hits", "fields_compared", "risky_paths")
MAX_CACHE_ENTRIES = 4096

_DIVERGENCE_STATES = {
    "lone_surrogate": "escape_divergence",
    "number_overflow": "number_divergence",
}


class JsonDiffError(ValueError):
    """Raised when a differential parse or comparison is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class FieldDiff:
    """One flattened field whose value differs between the two semantics."""

    path: str
    state: str
    first: object
    last: object
    severity: str


def _first_wins(pairs: list) -> dict:
    out = {}
    for key, value in pairs:
        if key not in out:
            out[key] = value
    return out


def _last_wins(pairs: list) -> dict:
    out = {}
    for key, value in pairs:
        out[key] = value
    return out


def _strict_float(token: str) -> float:
    value = float(token)
    if math.isinf(value) or math.isnan(value):
        raise JsonDiffError(
            "JSONDIFF_PARSE_ERROR", {"reason": "number_overflow", "token": token})
    return value


def _strict_constant(token: str) -> object:
    raise JsonDiffError(
        "JSONDIFF_PARSE_ERROR", {"reason": "non_standard_constant", "token": token})


def _lenient_constant(token: str) -> float:
    return {"Infinity": math.inf, "-Infinity": -math.inf}.get(token, math.nan)


def _check_depth(value: object, max_depth: int) -> None:
    stack = [(value, 1)]
    while stack:
        node, depth = stack.pop()
        if depth > max_depth:
            raise JsonDiffError(
                "JSONDIFF_DEPTH_EXCEEDED",
                {"max_depth": max_depth, "exceeded_at": depth})
        if isinstance(node, dict):
            stack.extend((child, depth + 1) for child in node.values())
        elif isinstance(node, list):
            stack.extend((child, depth + 1) for child in node)


def _string_has_lone_surrogate(text: str) -> bool:
    index = 0
    length = len(text)
    while index < length:
        code = ord(text[index])
        if 0xD800 <= code <= 0xDBFF:
            if index + 1 < length and 0xDC00 <= ord(text[index + 1]) <= 0xDFFF:
                index += 2
                continue
            return True
        if 0xDC00 <= code <= 0xDFFF:
            return True
        index += 1
    return False


def _has_lone_surrogate(value: object) -> bool:
    stack = [value]
    while stack:
        node = stack.pop()
        if isinstance(node, str):
            if _string_has_lone_surrogate(node):
                return True
        elif isinstance(node, dict):
            stack.extend(node.keys())
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)
    return False


class JsonParserDifferential:
    """Evaluate one payload under two duplicate-key semantics and diff the result."""

    def __init__(self, *, max_input_bytes: int = 65536, max_depth: int = 32,
                 max_fields: int = 1000) -> None:
        self.max_input_bytes = max_input_bytes
        self.max_depth = max_depth
        self.max_fields = max_fields
        self._lock = threading.RLock()
        self._cache: dict[str, tuple[FieldDiff, ...]] = {}
        self._risky: set[str] = set()
        self._stats = {key: 0 for key in STAT_KEYS}

    def _check_size(self, text: object) -> None:
        if not isinstance(text, str):
            raise JsonDiffError("JSONDIFF_PARSE_ERROR", {"reason": "input_not_text"})
        size = len(text.encode("utf-8", "surrogatepass"))
        if size > self.max_input_bytes:
            raise JsonDiffError(
                "JSONDIFF_INPUT_TOO_LARGE",
                {"max_input_bytes": self.max_input_bytes, "actual_bytes": size})

    def _load(self, text: str, pairs_hook, parse_float=None,
              parse_constant=None) -> object:
        self._check_size(text)
        kwargs = {"object_pairs_hook": pairs_hook}
        if parse_float is not None:
            kwargs["parse_float"] = parse_float
        if parse_constant is not None:
            kwargs["parse_constant"] = parse_constant
        try:
            value = json.loads(text, **kwargs)
        except JsonDiffError:
            raise
        except RecursionError as exc:
            raise JsonDiffError(
                "JSONDIFF_DEPTH_EXCEEDED", {"max_depth": self.max_depth}) from exc
        except ValueError as exc:
            raise JsonDiffError(
                "JSONDIFF_PARSE_ERROR",
                {"reason": "invalid_json", "error": str(exc)}) from exc
        _check_depth(value, self.max_depth)
        return value

    def parse_first(self, text: str) -> dict:
        """Strict semantics: first duplicate key wins, overflow and lone
        surrogates are refused."""
        value = self._load(text, _first_wins, parse_float=_strict_float,
                           parse_constant=_strict_constant)
        if _has_lone_surrogate(value):
            raise JsonDiffError("JSONDIFF_PARSE_ERROR", {"reason": "lone_surrogate"})
        return value

    def parse_last(self, text: str) -> dict:
        """Lenient semantics: last duplicate key wins, overflow becomes
        infinity and lone surrogates are kept."""
        return self._load(text, _last_wins, parse_constant=_lenient_constant)

    def flatten(self, value: object) -> dict:
        flat: dict[str, object] = {}

        def walk(node: object, path: str) -> None:
            if isinstance(node, dict):
                if not node:
                    flat[path] = {}
                for key, child in node.items():
                    walk(child, f"{path}.{key}" if path else str(key))
            elif isinstance(node, list):
                if not node:
                    flat[path] = []
                for index, child in enumerate(node):
                    walk(child, f"{path}.{index}" if path else str(index))
            else:
                flat[path] = node

        walk(value, "")
        return flat

    @staticmethod
    def _severity(path: str) -> str:
        segment = path.rsplit(".", 1)[-1]
        return "high" if segment in HIGH_RISK_SEGMENTS else "low"

    def _build_diffs(self, first_flat: dict, last_flat: dict,
                     paths: set) -> tuple[FieldDiff, ...]:
        out = []
        for path in sorted(paths):
            in_first = path in first_flat
            in_last = path in last_flat
            if in_first and in_last:
                first_val = first_flat[path]
                last_val = last_flat[path]
                if type(first_val) is type(last_val) and first_val == last_val:
                    continue
                state = "changed"
            elif in_first:
                first_val, last_val, state = first_flat[path], None, "only_first"
            else:
                first_val, last_val, state = None, last_flat[path], "only_last"
            out.append(FieldDiff(path, state, first_val, last_val,
                                 self._severity(path)))
        return tuple(out)

    def diff(self, first: dict, last: dict) -> tuple[FieldDiff, ...]:
        first_flat = self.flatten(first)
        last_flat = self.flatten(last)
        paths = set(first_flat) | set(last_flat)
        if len(paths) > self.max_fields:
            raise JsonDiffError(
                "JSONDIFF_FIELD_LIMIT",
                {"max_fields": self.max_fields, "actual_fields": len(paths)})
        return self._build_diffs(first_flat, last_flat, paths)

    def _evaluate(self, text: str) -> tuple[tuple[FieldDiff, ...], int]:
        first_value = last_value = None
        first_err = last_err = None
        try:
            first_value = self.parse_first(text)
        except JsonDiffError as exc:
            first_err = exc
        try:
            last_value = self.parse_last(text)
        except JsonDiffError as exc:
            last_err = exc
        if first_err is not None and last_err is not None:
            raise first_err
        if first_err is not None or last_err is not None:
            err = first_err if first_err is not None else last_err
            if err.code != "JSONDIFF_PARSE_ERROR":
                raise err
            reason = err.detail.get("reason") if isinstance(err.detail, dict) else None
            state = _DIVERGENCE_STATES.get(reason, "parse_divergence")
            entry = FieldDiff(
                "$", state,
                None if first_err is not None else first_value,
                None if last_err is not None else last_value,
                "high")
            return (entry,), 1
        first_flat = self.flatten(first_value)
        last_flat = self.flatten(last_value)
        paths = set(first_flat) | set(last_flat)
        if len(paths) > self.max_fields:
            raise JsonDiffError(
                "JSONDIFF_FIELD_LIMIT",
                {"max_fields": self.max_fields, "actual_fields": len(paths)})
        return self._build_diffs(first_flat, last_flat, paths), len(paths)

    def analyze(self, text: str) -> tuple[FieldDiff, ...]:
        self._check_size(text)
        key = hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()
        with self._lock:
            cached = self._cache.get(key)
            if cached is not None:
                self._stats["cache_hits"] += 1
                return cached
            result, field_count = self._evaluate(text)
            if len(self._cache) >= MAX_CACHE_ENTRIES:
                raise JsonDiffError(
                    "JSONDIFF_CACHE_LIMIT", {"max_entries": MAX_CACHE_ENTRIES})
            self._cache[key] = result
            self._stats["payloads"] += 1
            self._stats["fields_compared"] += field_count
            for item in result:
                if item.severity == "high":
                    self._risky.add(item.path)
            self._stats["risky_paths"] = len(self._risky)
            return result

    def risky_paths(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(sorted(self._risky))

    def cache_size(self) -> int:
        with self._lock:
            return len(self._cache)

    def stats(self) -> dict:
        with self._lock:
            return dict(self._stats)

    def snapshot(self) -> dict:
        with self._lock:
            state = {
                "version": SNAPSHOT_VERSION,
                "risk": sorted(self._risky),
                "stats": dict(self._stats),
                "cache": {
                    key: [
                        {"path": item.path, "state": item.state,
                         "first": item.first, "last": item.last,
                         "severity": item.severity}
                        for item in entries
                    ]
                    for key, entries in self._cache.items()
                },
            }
        return copy.deepcopy(state)

    @staticmethod
    def _invalid(detail: object) -> JsonDiffError:
        return JsonDiffError("JSONDIFF_SNAPSHOT_INVALID", detail)

    def restore(self, state: dict) -> None:
        if not isinstance(state, dict) or set(state) != SNAPSHOT_KEYS:
            raise self._invalid({"reason": "bad_top_level_keys"})
        if state["version"] != SNAPSHOT_VERSION:
            raise self._invalid({"reason": "unsupported_version",
                                 "version": state["version"]})
        risk = state["risk"]
        if not isinstance(risk, list) or not all(isinstance(p, str) for p in risk):
            raise self._invalid({"reason": "bad_risk"})
        stats = state["stats"]
        if not isinstance(stats, dict) or set(stats) != set(STAT_KEYS):
            raise self._invalid({"reason": "bad_stats_keys"})
        if not all(isinstance(stats[key], int) and not isinstance(stats[key], bool)
                   for key in STAT_KEYS):
            raise self._invalid({"reason": "bad_stats_values"})
        raw_cache = state["cache"]
        if not isinstance(raw_cache, dict):
            raise self._invalid({"reason": "bad_cache"})
        if len(raw_cache) > MAX_CACHE_ENTRIES:
            raise self._invalid({"reason": "cache_too_large"})
        cache: dict[str, tuple[FieldDiff, ...]] = {}
        for key, entries in raw_cache.items():
            if not isinstance(key, str) or not isinstance(entries, list):
                raise self._invalid({"reason": "bad_cache_entry"})
            rebuilt = []
            for entry in entries:
                if not isinstance(entry, dict) or set(entry) != {
                        "path", "state", "first", "last", "severity"}:
                    raise self._invalid({"reason": "bad_cache_entry"})
                if not (isinstance(entry["path"], str)
                        and isinstance(entry["state"], str)
                        and isinstance(entry["severity"], str)):
                    raise self._invalid({"reason": "bad_cache_entry"})
                rebuilt.append(FieldDiff(entry["path"], entry["state"],
                                         entry["first"], entry["last"],
                                         entry["severity"]))
            cache[key] = tuple(rebuilt)
        with self._lock:
            self._cache = cache
            self._risky = set(risk)
            self._stats = dict(stats)
