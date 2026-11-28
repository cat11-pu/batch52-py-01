"""Seek index builder: keyframe table, 64-bit offsets, live appends."""

from __future__ import annotations

import threading
from dataclasses import dataclass

INDEX_VERSION = 1


class SeekIndexError(ValueError):
    """Raised when the seek index refuses an entry or a payload."""

    def __init__(self, code, detail=None):
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class SeekEntry:
    """One addressable position inside a media file."""

    time_ms: int
    byte_offset: int
    sample_no: int
    is_keyframe: bool


class SeekIndexBuilder:
    """Maintain the ordered keyframe table used by the player scrubber."""

    def __init__(self, *, max_entries=10000):
        self._max_entries = max_entries
        self._lock = threading.RLock()
        self._rows = []
        self._counters = {"inserts": 0, "appends": 0, "locates": 0,
                          "hits": 0, "misses": 0, "evicted": 0}

    def add_entry(self, time_ms, byte_offset, sample_no, is_keyframe=True):
        """Insert one entry and return its position in the ordered table."""
        raise NotImplementedError

    def append_live(self, entries):
        """Append a batch of live segment entries and return how many landed."""
        raise NotImplementedError

    def locate(self, time_ms):
        """Return the last keyframe at or before ``time_ms``, or None."""
        raise NotImplementedError

    def entries(self):
        """Return the whole table as a tuple ordered by time."""
        raise NotImplementedError

    def remove_range(self, start_ms, end_ms):
        """Delete entries inside the half-open time range and return the count."""
        raise NotImplementedError

    def entry_count(self):
        """Return the number of stored entries."""
        raise NotImplementedError

    def duration_ms(self):
        """Return the timestamp of the last entry."""
        raise NotImplementedError

    def serialize(self):
        """Render the versioned index as JSON text."""
        raise NotImplementedError

    def deserialize(self, text):
        """Replace the table from a payload produced by serialize()."""
        raise NotImplementedError

    def stats(self):
        """Return the insert, append, locate and eviction counters."""
        raise NotImplementedError

    def snapshot(self):
        """Return a detached snapshot of the table, capacity and counters."""
        raise NotImplementedError

    def restore(self, state):
        """Rebuild the index from a snapshot produced by snapshot()."""
        raise NotImplementedError
