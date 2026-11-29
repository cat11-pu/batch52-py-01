"""Merge per-chunk two-pass encode statistics into one global table."""

from __future__ import annotations

import math
import threading
from dataclasses import dataclass


_ENTRY_KEYS = frozenset(("qscale", "bits", "complexity", "weight",
                         "scene_cut"))
_COUNTER_KEYS = ("chunks", "merges", "merged", "duplicates",
                 "interpolated")
_SNAPSHOT_KEYS = frozenset(("version", "max_entries", "max_gap",
                            "chunks", "ranges", "counters"))


class TwoPassStatsError(ValueError):
    """Raised when the statistics merger refuses a chunk or a merge."""

    def __init__(self, code, detail=None):
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class FrameStat:
    """One global frame of two-pass statistics."""

    frame: int
    qscale: int
    bits: int
    complexity: float
    weight: float
    scene_cut: bool
    interpolated: bool = False


class _Accumulator:
    """Mutable merge state for one global frame."""

    __slots__ = ("frame", "qscale", "bits", "weighted_complexity",
                 "weight", "scene_cut", "contributors")

    def __init__(self, frame, entry):
        self.frame = frame
        self.qscale = entry["qscale"]
        self.bits = entry["bits"]
        self.weighted_complexity = float(entry["complexity"]) * entry["weight"]
        self.weight = float(entry["weight"])
        self.scene_cut = entry["scene_cut"]
        self.contributors = 1

    def add(self, entry):
        self.weighted_complexity += float(entry["complexity"]) * entry["weight"]
        self.weight += float(entry["weight"])
        if entry["qscale"] < self.qscale:
            self.qscale = entry["qscale"]
        if entry["bits"] > self.bits:
            self.bits = entry["bits"]
        self.scene_cut = self.scene_cut or entry["scene_cut"]
        self.contributors += 1


def _is_real_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _is_real_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _validate_entry(entry, code):
    if not isinstance(entry, dict) or frozenset(entry) != _ENTRY_KEYS:
        raise TwoPassStatsError(code, "entry must be a dict with exactly "
                                      "qscale, bits, complexity, weight and "
                                      "scene_cut")
    if not _is_real_int(entry["qscale"]) or entry["qscale"] <= 0:
        raise TwoPassStatsError(code, "qscale must be a positive integer")
    if not _is_real_int(entry["bits"]) or entry["bits"] < 0:
        raise TwoPassStatsError(code, "bits must be a non-negative integer")
    complexity = entry["complexity"]
    if (not _is_real_number(complexity) or complexity < 0
            or not math.isfinite(complexity)):
        raise TwoPassStatsError(code, "complexity must be a finite "
                                      "non-negative number")
    weight = entry["weight"]
    if (not _is_real_number(weight) or weight <= 0
            or not math.isfinite(weight)):
        raise TwoPassStatsError(code, "weight must be a finite positive "
                                      "number")
    if not isinstance(entry["scene_cut"], bool):
        raise TwoPassStatsError(code, "scene_cut must be a bool")


class TwoPassStatsMerger:
    """Rebuild the global per-frame table from parallel chunk analyses."""

    def __init__(self, *, max_entries=100000, max_gap=4096):
        self._max_entries = max_entries
        self._max_gap = max_gap
        self._lock = threading.RLock()
        self._chunks = {}
        self._order = []
        self._ranges = ()
        self._merged = ()
        self._index = {}
        self._counters = {"chunks": 0, "merges": 0, "merged": 0,
                          "duplicates": 0, "interpolated": 0}

    def add_chunk(self, chunk_id, start_frame, entries):
        """Register one chunk of per-frame entries and return its size."""
        if not isinstance(chunk_id, str) or not chunk_id:
            raise TwoPassStatsError("TP_INVALID_CHUNK",
                                    "chunk_id must be a non-empty string")
        if not _is_real_int(start_frame) or start_frame < 0:
            raise TwoPassStatsError("TP_INVALID_CHUNK",
                                    "start_frame must be a non-negative "
                                    "integer")
        if not isinstance(entries, list) or not entries:
            raise TwoPassStatsError("TP_INVALID_CHUNK",
                                    "entries must be a non-empty list")
        for entry in entries:
            _validate_entry(entry, "TP_INVALID_CHUNK")

        with self._lock:
            if chunk_id in self._chunks:
                raise TwoPassStatsError(
                    "TP_DUPLICATE_CHUNK",
                    "chunk_id %r is already registered" % chunk_id)
            stored = [dict(entry) for entry in entries]
            self._chunks[chunk_id] = (start_frame, stored)
            self._order.append(chunk_id)
            self._counters["chunks"] += 1
            self._ranges = self._compute_ranges()
            return len(stored)

    def pending_chunks(self):
        """Return the registered chunk identifiers in registration order."""
        with self._lock:
            return tuple(self._order)

    def drop_chunk(self, chunk_id):
        """Forget one registered chunk and return how many entries it held."""
        with self._lock:
            chunk = self._chunks.pop(chunk_id, None)
            if chunk is None:
                return 0
            self._order.remove(chunk_id)
            removed = len(chunk[1])
            self._counters["chunks"] -= 1
            self._ranges = self._compute_ranges()
            return removed

    def merge(self):
        """Remap, deduplicate and gap-fill every chunk into one ordered table."""
        with self._lock:
            frames = {}
            for start_frame, entries in self._chunks.values():
                for local_index, entry in enumerate(entries):
                    global_frame = start_frame + local_index
                    accumulator = frames.get(global_frame)
                    if accumulator is None:
                        frames[global_frame] = _Accumulator(global_frame,
                                                            entry)
                    else:
                        accumulator.add(entry)

            ordered = sorted(frames.values(), key=lambda item: item.frame)
            table = []
            duplicate_count = 0
            interpolated_count = 0
            previous = None
            for accumulator in ordered:
                if previous is not None:
                    gap = accumulator.frame - previous.frame - 1
                    if gap > self._max_gap:
                        raise TwoPassStatsError(
                            "TP_GAP_TOO_LARGE",
                            "gap of %d frames after frame %d exceeds "
                            "max_gap %d"
                            % (gap, previous.frame, self._max_gap))
                    for missing_frame in range(previous.frame + 1,
                                               accumulator.frame):
                        table.append(FrameStat(
                            missing_frame, previous.qscale, previous.bits,
                            previous.complexity, previous.weight,
                            previous.scene_cut, True))
                        interpolated_count += 1
                row = FrameStat(
                    accumulator.frame, accumulator.qscale,
                    accumulator.bits,
                    accumulator.weighted_complexity / accumulator.weight,
                    accumulator.weight, accumulator.scene_cut, False)
                table.append(row)
                previous = row
                if accumulator.contributors > 1:
                    duplicate_count += accumulator.contributors - 1

            if len(table) > self._max_entries:
                raise TwoPassStatsError(
                    "TP_STATS_OVERFLOW",
                    "merged table has %d entries, max_entries is %d"
                    % (len(table), self._max_entries))

            merged_tuple = tuple(table)
            self._merged = merged_tuple
            self._index = {row.frame: row for row in table}
            self._ranges = self._compute_ranges()
            self._counters["merges"] += 1
            self._counters["merged"] = len(merged_tuple)
            self._counters["duplicates"] = duplicate_count
            self._counters["interpolated"] = interpolated_count
            return merged_tuple

    def merged_ranges(self):
        """Return the half-open global frame ranges covered by the chunks."""
        with self._lock:
            return self._compute_ranges()

    def entry_count(self):
        """Return the number of entries produced by the last merge."""
        with self._lock:
            return len(self._merged)

    def frame_at(self, frame):
        """Return the merged entry for one global frame, or None."""
        with self._lock:
            return self._index.get(frame)

    def interpolated_count(self):
        """Return how many entries of the last merge were extrapolated."""
        with self._lock:
            return sum(1 for row in self._merged if row.interpolated)

    def stats(self):
        """Return the chunk, merge, duplicate and interpolation counters."""
        with self._lock:
            return dict(self._counters)

    def snapshot(self):
        """Return a detached snapshot of chunks, ranges and counters."""
        with self._lock:
            chunks = {chunk_id: (start_frame, [dict(entry) for entry in entries])
                      for chunk_id, (start_frame, entries)
                      in self._chunks.items()}
            return {
                "version": 1,
                "max_entries": self._max_entries,
                "max_gap": self._max_gap,
                "chunks": chunks,
                "ranges": self._compute_ranges(),
                "counters": dict(self._counters),
            }

    def restore(self, state):
        """Rebuild the merger from a snapshot produced by snapshot()."""
        with self._lock:
            self._validate_snapshot(state)
            chunks = {}
            order = []
            for chunk_id, payload in state["chunks"].items():
                start_frame, entries = payload
                chunks[chunk_id] = (start_frame, [dict(entry)
                                                  for entry in entries])
                order.append(chunk_id)
            self._max_entries = state["max_entries"]
            self._max_gap = state["max_gap"]
            self._chunks = chunks
            self._order = order
            self._ranges = self._compute_ranges()
            self._merged = ()
            self._index = {}
            counters = dict(state["counters"])
            counters["merges"] = 0
            self._counters = counters

    def _compute_ranges(self):
        intervals = [(start_frame, start_frame + len(entries))
                     for start_frame, entries in self._chunks.values()]
        intervals.sort()
        merged = []
        for start, end in intervals:
            if merged and start <= merged[-1][1]:
                if end > merged[-1][1]:
                    merged[-1] = (merged[-1][0], end)
            else:
                merged.append((start, end))
        return tuple(merged)

    @staticmethod
    def _validate_snapshot(state):
        if not isinstance(state, dict) or frozenset(state) != _SNAPSHOT_KEYS:
            raise TwoPassStatsError("TP_SNAPSHOT_INVALID",
                                    "snapshot must be a dict with exactly "
                                    "version, max_entries, max_gap, chunks, "
                                    "ranges and counters")
        if state["version"] != 1:
            raise TwoPassStatsError("TP_SNAPSHOT_INVALID",
                                    "unsupported snapshot version")
        if not _is_real_int(state["max_entries"]) or state["max_entries"] <= 0:
            raise TwoPassStatsError("TP_SNAPSHOT_INVALID",
                                    "max_entries must be a positive integer")
        if not _is_real_int(state["max_gap"]) or state["max_gap"] < 0:
            raise TwoPassStatsError("TP_SNAPSHOT_INVALID",
                                    "max_gap must be a non-negative integer")

        chunks = state["chunks"]
        if not isinstance(chunks, dict):
            raise TwoPassStatsError("TP_SNAPSHOT_INVALID",
                                    "chunks must be a dict")
        for chunk_id, payload in chunks.items():
            if not isinstance(chunk_id, str) or not chunk_id:
                raise TwoPassStatsError("TP_SNAPSHOT_INVALID",
                                        "chunk ids must be non-empty strings")
            if (not isinstance(payload, tuple) or len(payload) != 2
                    or not _is_real_int(payload[0]) or payload[0] < 0
                    or not isinstance(payload[1], list)
                    or not payload[1]):
                raise TwoPassStatsError("TP_SNAPSHOT_INVALID",
                                        "invalid chunk payload")
            for entry in payload[1]:
                _validate_entry(entry, "TP_SNAPSHOT_INVALID")

        ranges = state["ranges"]
        if not isinstance(ranges, tuple):
            raise TwoPassStatsError("TP_SNAPSHOT_INVALID",
                                    "ranges must be a tuple")
        previous_end = None
        for interval in ranges:
            if (not isinstance(interval, tuple) or len(interval) != 2
                    or not all(_is_real_int(value) for value in interval)
                    or interval[0] >= interval[1]):
                raise TwoPassStatsError("TP_SNAPSHOT_INVALID",
                                        "ranges must contain half-open "
                                        "integer intervals")
            if previous_end is not None and interval[0] <= previous_end:
                raise TwoPassStatsError("TP_SNAPSHOT_INVALID",
                                        "ranges must be disjoint and sorted")
            previous_end = interval[1]

        counters = state["counters"]
        if not isinstance(counters, dict) or tuple(counters) != _COUNTER_KEYS:
            raise TwoPassStatsError("TP_SNAPSHOT_INVALID",
                                    "counters must contain exactly chunks, "
                                    "merges, merged, duplicates and "
                                    "interpolated")
        for name, value in counters.items():
            if not _is_real_int(value) or value < 0:
                raise TwoPassStatsError("TP_SNAPSHOT_INVALID",
                                        "counter %r must be a non-negative "
                                        "integer" % name)
        if counters["chunks"] != len(chunks):
            raise TwoPassStatsError("TP_SNAPSHOT_INVALID",
                                    "chunks counter does not match chunk "
                                    "table")
