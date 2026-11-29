"""Deterministic fuzz corpus minimization by edge coverage."""

from __future__ import annotations

import hashlib
import re
import threading
from dataclasses import dataclass


_SHA_RE = re.compile(r"[0-9a-f]{64}\Z")
_STATS_KEYS = ("samples", "minimizations", "selected", "dropped",
               "coverage", "restores")


class FuzzError(ValueError):
    """Raised when a corpus request is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Sample:
    sha: str
    edges: tuple[int, ...]
    crash: bool
    first_seen: bool


@dataclass(frozen=True)
class MinimizeResult:
    selected: tuple[str, ...]
    dropped: tuple[str, ...]
    uncovered: tuple[int, ...]
    complete: bool
    stopped_reason: str


class CorpusMinimizer:
    """Keep a minimal corpus that still covers every observed edge."""

    def __init__(self, *, max_samples: int = 10000,
                 max_edges_per_sample: int = 4096) -> None:
        self.max_samples = max_samples
        self.max_edges_per_sample = max_edges_per_sample
        self._lock = threading.RLock()
        self._samples: dict[str, Sample] = {}
        self._hashes: dict[str, bytes] = {}
        self._edge_index: dict[int, set[str]] = {}
        self._selected: tuple[str, ...] = ()
        self._dropped: tuple[str, ...] = ()
        self._reasons: dict[str, str] = {}
        self._minimized = False
        self._minimizations = 0
        self._restores = 0

    @staticmethod
    def _content_hash(sample: Sample) -> bytes:
        payload = b"%b\n%b\n%b\n%b" % (
            sample.sha.encode("ascii"),
            ",".join(str(edge) for edge in sample.edges).encode("ascii"),
            b"1" if sample.crash else b"0",
            b"1" if sample.first_seen else b"0",
        )
        return hashlib.sha256(payload).digest()

    @staticmethod
    def _check_sha(sha: object) -> str:
        if not isinstance(sha, str) or _SHA_RE.fullmatch(sha) is None:
            raise FuzzError("FUZZ_SAMPLE_INVALID", sha)
        return sha

    @staticmethod
    def _normalize_edges(edges: object) -> tuple[int, ...]:
        if isinstance(edges, (str, bytes)) or not hasattr(edges, "__iter__"):
            raise FuzzError("FUZZ_EDGE_INVALID", edges)
        normalized = set()
        for edge in edges:
            if isinstance(edge, bool) or not isinstance(edge, int) or edge < 0:
                raise FuzzError("FUZZ_EDGE_INVALID", edge)
            normalized.add(edge)
        return tuple(sorted(normalized))

    def add_sample(self, sha: str, edges, *, crash: bool = False,
                   first_seen: bool = False) -> Sample:
        with self._lock:
            sha = self._check_sha(sha)
            if sha in self._samples:
                raise FuzzError("FUZZ_DUPLICATE_SAMPLE", sha)
            if len(self._samples) >= self.max_samples:
                raise FuzzError("FUZZ_CAPACITY_EXCEEDED", self.max_samples)
            normalized = self._normalize_edges(edges)
            if len(normalized) > self.max_edges_per_sample:
                raise FuzzError("FUZZ_EDGE_LIMIT", len(normalized))
            sample = Sample(sha, normalized, bool(crash), bool(first_seen))
            self._samples[sha] = sample
            self._hashes[sha] = self._content_hash(sample)
            for edge in normalized:
                self._edge_index.setdefault(edge, set()).add(sha)
            return sample

    def remove_sample(self, sha: str) -> bool:
        with self._lock:
            if sha not in self._samples:
                return False
            sample = self._samples.pop(sha)
            self._hashes.pop(sha, None)
            for edge in sample.edges:
                holders = self._edge_index.get(edge)
                if holders is not None:
                    holders.discard(sha)
                    if not holders:
                        del self._edge_index[edge]
            self._selected = ()
            self._dropped = ()
            self._reasons = {}
            self._minimized = False
            return True

    def samples(self) -> tuple[Sample, ...]:
        with self._lock:
            return tuple(self._samples[sha] for sha in sorted(self._samples))

    def coverage(self) -> tuple[int, ...]:
        with self._lock:
            return tuple(sorted(self._edge_index))

    def minimize(self, total_edges, *, max_selected: int | None = None) -> MinimizeResult:
        with self._lock:
            targets = self._normalize_edges(total_edges)
            if max_selected is not None:
                if (isinstance(max_selected, bool)
                        or not isinstance(max_selected, int)
                        or max_selected < 0):
                    raise FuzzError("FUZZ_BUDGET_INVALID", max_selected)

            ordered = sorted(self._samples)
            unconditional: list[str] = []
            graceful: list[str] = []
            candidates: list[str] = []
            for sha in ordered:
                sample = self._samples[sha]
                if sample.crash or sample.first_seen:
                    unconditional.append(sha)
                elif not sample.edges:
                    graceful.append(sha)
                else:
                    candidates.append(sha)

            covered: set[int] = set()
            for sha in unconditional:
                covered.update(self._samples[sha].edges)

            greedy: list[str] = []
            remaining = set(targets) - covered
            pool = list(candidates)
            while remaining and pool:
                best_sha: str | None = None
                best_gain = 0
                best_hash: bytes | None = None
                exhausted: list[str] = []
                for sha in pool:
                    gain = sum(1 for edge in self._samples[sha].edges
                               if edge in remaining)
                    if gain == 0:
                        exhausted.append(sha)
                        continue
                    content_hash = self._hashes[sha]
                    if (gain > best_gain
                            or (gain == best_gain
                                and (best_hash is None or content_hash < best_hash))):
                        best_gain = gain
                        best_hash = content_hash
                        best_sha = sha
                if best_sha is None:
                    break
                greedy.append(best_sha)
                remaining.difference_update(self._samples[best_sha].edges)
                pool = [sha for sha in pool
                        if sha != best_sha and sha not in exhausted]

            chosen = unconditional + greedy + graceful
            budget_hit = max_selected is not None and len(chosen) > max_selected
            if budget_hit:
                chosen = chosen[:max_selected]

            selected = tuple(sorted(chosen))
            chosen_set = set(chosen)
            dropped = tuple(sha for sha in ordered if sha not in chosen_set)

            selected_edges: set[int] = set()
            for sha in chosen:
                selected_edges.update(self._samples[sha].edges)
            uncovered = tuple(edge for edge in targets
                              if edge not in selected_edges)
            complete = not uncovered and not budget_hit
            stopped_reason = "BUDGET" if budget_hit else "DONE"

            reasons: dict[str, str] = {}
            for sha in dropped:
                reasons[sha] = "DROPPED_COVERED"
            for sha in chosen:
                sample = self._samples[sha]
                if sample.crash:
                    reasons[sha] = "SELECTED_CRASH"
                elif sample.first_seen:
                    reasons[sha] = "SELECTED_FIRST_SEEN"
                else:
                    reasons[sha] = "SELECTED_COVERAGE"

            self._selected = selected
            self._dropped = dropped
            self._reasons = reasons
            self._minimized = True
            self._minimizations += 1

            return MinimizeResult(selected, dropped, uncovered, complete,
                                  stopped_reason)

    def result(self) -> tuple[str, ...]:
        with self._lock:
            return self._selected

    def explain(self, sha: str) -> str:
        with self._lock:
            if sha not in self._samples:
                raise FuzzError("FUZZ_UNKNOWN_SAMPLE", sha)
            if not self._minimized or sha not in self._reasons:
                return "UNMINIMIZED"
            return self._reasons[sha]

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "version": 1,
                "samples": [
                    {
                        "sha": sample.sha,
                        "edges": list(sample.edges),
                        "crash": sample.crash,
                        "first_seen": sample.first_seen,
                    }
                    for sample in self.samples()
                ],
                "selected": list(self._selected),
                "dropped": list(self._dropped),
                "stats": self.stats(),
            }

    def restore(self, state: dict) -> None:
        with self._lock:
            parsed = self._parse_snapshot(state)
            samples, hashes, edge_index, selected, dropped, reasons, \
                minimized, counters = parsed
            self._samples = samples
            self._hashes = hashes
            self._edge_index = edge_index
            self._selected = selected
            self._dropped = dropped
            self._reasons = reasons
            self._minimized = minimized
            self._minimizations = counters["minimizations"]
            self._restores = counters["restores"] + 1

    def _parse_snapshot(self, state: object):
        required = ("version", "samples", "selected", "dropped", "stats")
        invalid = FuzzError("FUZZ_SNAPSHOT_INVALID", state)
        if not isinstance(state, dict) or any(key not in state for key in required):
            raise invalid
        if state.get("version") != 1:
            raise invalid
        raw_samples = state["samples"]
        raw_selected = state["selected"]
        raw_dropped = state["dropped"]
        raw_stats = state["stats"]
        if (not isinstance(raw_samples, list) or not isinstance(raw_selected, list)
                or not isinstance(raw_dropped, list)
                or not isinstance(raw_stats, dict)):
            raise invalid
        if any(not isinstance(key, str) for key in raw_stats) or \
                any(key not in raw_stats for key in _STATS_KEYS):
            raise invalid
        for key in _STATS_KEYS:
            if isinstance(raw_stats[key], bool) or not isinstance(raw_stats[key], int):
                raise invalid

        samples: dict[str, Sample] = {}
        hashes: dict[str, bytes] = {}
        edge_index: dict[int, set[str]] = {}
        for record in raw_samples:
            if not isinstance(record, dict):
                raise invalid
            if any(key not in record for key in
                   ("sha", "edges", "crash", "first_seen")):
                raise invalid
            sha = record["sha"]
            raw_edges = record["edges"]
            if (not isinstance(sha, str) or _SHA_RE.fullmatch(sha) is None
                    or not isinstance(raw_edges, list)
                    or not isinstance(record["crash"], bool)
                    or not isinstance(record["first_seen"], bool)):
                raise invalid
            if sha in samples:
                raise invalid
            edges: list[int] = []
            for edge in raw_edges:
                if isinstance(edge, bool) or not isinstance(edge, int) or edge < 0:
                    raise invalid
                edges.append(edge)
            if len(edges) != len(set(edges)) or any(
                    edges[index] > edges[index + 1]
                    for index in range(len(edges) - 1)):
                raise invalid
            sample = Sample(sha, tuple(edges), record["crash"],
                            record["first_seen"])
            samples[sha] = sample
            hashes[sha] = self._content_hash(sample)
            for edge in edges:
                edge_index.setdefault(edge, set()).add(sha)

        for sha in raw_selected:
            if not isinstance(sha, str) or sha not in samples:
                raise invalid
        for sha in raw_dropped:
            if not isinstance(sha, str) or sha not in samples:
                raise invalid
        selected_set = set(raw_selected)
        dropped_set = set(raw_dropped)
        if len(selected_set) != len(raw_selected) or \
                len(dropped_set) != len(raw_dropped) or \
                selected_set & dropped_set or \
                (raw_stats["minimizations"] > 0
                 and selected_set | dropped_set != set(samples)):
            raise invalid

        selected_tuple = tuple(sorted(raw_selected))
        dropped_tuple = tuple(sorted(raw_dropped))
        minimized = raw_stats["minimizations"] > 0
        reasons: dict[str, str] = {}
        for sha in dropped_tuple:
            reasons[sha] = "DROPPED_COVERED"
        for sha in selected_tuple:
            sample = samples[sha]
            if sample.crash:
                reasons[sha] = "SELECTED_CRASH"
            elif sample.first_seen:
                reasons[sha] = "SELECTED_FIRST_SEEN"
            else:
                reasons[sha] = "SELECTED_COVERAGE"

        return (samples, hashes, edge_index, selected_tuple, dropped_tuple,
                reasons, minimized, dict(raw_stats))

    def stats(self) -> dict:
        with self._lock:
            return {
                "samples": len(self._samples),
                "minimizations": self._minimizations,
                "selected": len(self._selected),
                "dropped": len(self._dropped),
                "coverage": len(self._edge_index),
                "restores": self._restores,
            }
