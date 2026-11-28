"""Merge per-chunk two-pass encode statistics into one global table."""

from __future__ import annotations

import threading
from dataclasses import dataclass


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


class TwoPassStatsMerger:
    """Rebuild the global per-frame table from parallel chunk analyses."""

    def __init__(self, *, max_entries=100000, max_gap=4096):
        self._max_entries = max_entries
        self._max_gap = max_gap
        self._lock = threading.RLock()
        self._chunks = {}
        self._ranges = ()
        self._merged = ()
        self._counters = {"chunks": 0, "merges": 0, "merged": 0,
                          "duplicates": 0, "interpolated": 0}

    def add_chunk(self, chunk_id, start_frame, entries):
        """Register one chunk of per-frame entries and return its size."""
        raise NotImplementedError

    def pending_chunks(self):
        """Return the registered chunk identifiers in registration order."""
        raise NotImplementedError

    def drop_chunk(self, chunk_id):
        """Forget one registered chunk and return how many entries it held."""
        raise NotImplementedError

    def merge(self):
        """Remap, deduplicate and gap-fill every chunk into one ordered table."""
        raise NotImplementedError

    def merged_ranges(self):
        """Return the half-open global frame ranges covered by the chunks."""
        raise NotImplementedError

    def entry_count(self):
        """Return the number of entries produced by the last merge."""
        raise NotImplementedError

    def frame_at(self, frame):
        """Return the merged entry for one global frame, or None."""
        raise NotImplementedError

    def interpolated_count(self):
        """Return how many entries of the last merge were extrapolated."""
        raise NotImplementedError

    def stats(self):
        """Return the chunk, merge, duplicate and interpolation counters."""
        raise NotImplementedError

    def snapshot(self):
        """Return a detached snapshot of chunks, ranges and counters."""
        raise NotImplementedError

    def restore(self, state):
        """Rebuild the merger from a snapshot produced by snapshot()."""
        raise NotImplementedError
