"""Seek index builder: keyframe table, 64-bit offsets, live appends."""

from __future__ import annotations

import bisect
import json
import threading
from dataclasses import dataclass

INDEX_VERSION = 1
_COUNTER_KEYS = ("inserts", "appends", "locates", "hits", "misses", "evicted")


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
        if (not isinstance(max_entries, int)
                or isinstance(max_entries, bool) or max_entries < 1):
            raise SeekIndexError("SI_INVALID_ENTRY",
                                 "max_entries must be a positive integer")
        self._max_entries = max_entries
        self._lock = threading.RLock()
        self._rows = []
        self._counters = {key: 0 for key in _COUNTER_KEYS}

    @staticmethod
    def _valid_int(value):
        return (isinstance(value, int) and not isinstance(value, bool)
                and value >= 0)

    @classmethod
    def _build_entry(cls, time_ms, byte_offset, sample_no, is_keyframe,
                     code):
        if not (cls._valid_int(time_ms) and cls._valid_int(byte_offset)
                and cls._valid_int(sample_no)
                and isinstance(is_keyframe, bool)):
            raise SeekIndexError(code, "invalid entry fields")
        return SeekEntry(time_ms, byte_offset, sample_no, is_keyframe)

    @staticmethod
    def _times(rows):
        return [row.time_ms for row in rows]

    def add_entry(self, time_ms, byte_offset, sample_no, is_keyframe=True):
        """Insert one entry and return its position in the ordered table."""
        entry = self._build_entry(time_ms, byte_offset, sample_no,
                                  is_keyframe, "SI_INVALID_ENTRY")
        with self._lock:
            if self._max_entries < 2:
                raise SeekIndexError("SI_INDEX_FULL",
                                     "max_entries below 2 rejects inserts")
            times = self._times(self._rows)
            position = bisect.bisect_left(times, entry.time_ms)
            if (position < len(self._rows)
                    and self._rows[position].time_ms == entry.time_ms):
                raise SeekIndexError("SI_DUPLICATE_TIME",
                                     "timestamp already indexed")
            self._rows.insert(position, entry)
            self._counters["inserts"] += 1
            while len(self._rows) > self._max_entries:
                # Never evict the first frame; drop the next oldest.
                del self._rows[1]
                self._counters["evicted"] += 1
            return self._rows.index(entry)

    def append_live(self, entries):
        """Append a batch of live segment entries and return how many landed."""
        if not isinstance(entries, (list, tuple)):
            raise SeekIndexError("SI_INVALID_ENTRY", "entries must be a list")
        batch = []
        for item in entries:
            if not isinstance(item, dict):
                raise SeekIndexError("SI_INVALID_ENTRY",
                                     "live entries must be mappings")
            try:
                batch.append(self._build_entry(
                    item.get("time_ms"), item.get("byte_offset"),
                    item.get("sample_no"), item.get("is_keyframe"),
                    "SI_INVALID_ENTRY"))
            except SeekIndexError:
                raise SeekIndexError("SI_INVALID_ENTRY",
                                     "invalid live entry fields")
        with self._lock:
            last_time = self._rows[-1].time_ms if self._rows else None
            previous = last_time
            for entry in batch:
                if previous is not None and entry.time_ms <= previous:
                    raise SeekIndexError(
                        "SI_LIVE_OUT_OF_ORDER",
                        "live batch must extend past the last frame in order")
                previous = entry.time_ms
            if len(self._rows) + len(batch) > self._max_entries:
                raise SeekIndexError("SI_INDEX_FULL",
                                     "live batch exceeds index capacity")
            self._rows.extend(batch)
            self._counters["appends"] += len(batch)
            return len(batch)

    def locate(self, time_ms):
        """Return the last keyframe at or before ``time_ms``, or None."""
        with self._lock:
            self._counters["locates"] += 1
            keyframes = [row for row in self._rows if row.is_keyframe]
            times = self._times(keyframes)
            position = bisect.bisect_right(times, time_ms) - 1
            hit = keyframes[position] if position >= 0 else None
            self._counters["hits" if hit is not None else "misses"] += 1
            return hit

    def entries(self):
        """Return the whole table as a tuple ordered by time."""
        with self._lock:
            return tuple(self._rows)

    def remove_range(self, start_ms, end_ms):
        """Delete entries inside the half-open time range and return the count."""
        with self._lock:
            kept = [row for row in self._rows
                    if not (start_ms <= row.time_ms < end_ms)]
            removed = len(self._rows) - len(kept)
            if removed:
                self._rows = kept
            return removed

    def entry_count(self):
        """Return the number of stored entries."""
        with self._lock:
            return len(self._rows)

    def duration_ms(self):
        """Return the timestamp of the last entry."""
        with self._lock:
            return self._rows[-1].time_ms if self._rows else 0

    @staticmethod
    def _entry_to_dict(entry):
        return {"time_ms": entry.time_ms, "byte_offset": entry.byte_offset,
                "sample_no": entry.sample_no, "is_keyframe": entry.is_keyframe}

    @classmethod
    def _parse_entries(cls, raw, code):
        if not isinstance(raw, list):
            raise SeekIndexError(code, "entries must be a list")
        parsed = []
        seen = set()
        for item in raw:
            if not isinstance(item, dict):
                raise SeekIndexError(code, "entry must be an object")
            if set(item.keys()) != {"time_ms", "byte_offset", "sample_no",
                                    "is_keyframe"}:
                raise SeekIndexError(code, "entry fields missing or unknown")
            entry = cls._build_entry(item["time_ms"], item["byte_offset"],
                                     item["sample_no"], item["is_keyframe"],
                                     code)
            if entry.time_ms in seen:
                raise SeekIndexError(code, "duplicate timestamp in payload")
            seen.add(entry.time_ms)
            parsed.append(entry)
        parsed.sort(key=lambda entry: entry.time_ms)
        return parsed

    def serialize(self):
        """Render the versioned index as JSON text."""
        with self._lock:
            payload = {"version": INDEX_VERSION,
                       "entries": [self._entry_to_dict(row)
                                   for row in self._rows]}
        return json.dumps(payload)

    def deserialize(self, text):
        """Replace the table from a payload produced by serialize()."""
        try:
            payload = json.loads(text)
        except (TypeError, ValueError):
            raise SeekIndexError("SI_SERIALIZE_INVALID", "payload is not JSON")
        if not isinstance(payload, dict):
            raise SeekIndexError("SI_SERIALIZE_INVALID",
                                 "payload must be an object")
        if payload.get("version") != INDEX_VERSION:
            raise SeekIndexError("SI_SERIALIZE_INVALID", "version mismatch")
        parsed = self._parse_entries(payload.get("entries"),
                                     "SI_SERIALIZE_INVALID")
        with self._lock:
            if len(parsed) > self._max_entries:
                raise SeekIndexError("SI_SERIALIZE_INVALID",
                                     "payload exceeds index capacity")
            self._rows = parsed

    def stats(self):
        """Return the insert, append, locate and eviction counters."""
        with self._lock:
            return dict(self._counters)

    def snapshot(self):
        """Return a detached snapshot of the table, capacity and counters."""
        with self._lock:
            return {"version": INDEX_VERSION,
                    "max_entries": self._max_entries,
                    "entries": [self._entry_to_dict(row) for row in self._rows],
                    "counters": dict(self._counters)}

    def restore(self, state):
        """Rebuild the index from a snapshot produced by snapshot()."""
        code = "SI_SNAPSHOT_INVALID"
        if not isinstance(state, dict):
            raise SeekIndexError(code, "snapshot must be a mapping")
        if state.get("version") != INDEX_VERSION:
            raise SeekIndexError(code, "version mismatch")
        max_entries = state.get("max_entries")
        if (not isinstance(max_entries, int)
                or isinstance(max_entries, bool) or max_entries < 1):
            raise SeekIndexError(code, "invalid max_entries")
        parsed = self._parse_entries(state.get("entries"), code)
        if len(parsed) > max_entries:
            raise SeekIndexError(code, "snapshot exceeds index capacity")
        counters = state.get("counters")
        if (not isinstance(counters, dict)
                or set(counters.keys()) != set(_COUNTER_KEYS)
                or not all(self._valid_int(counters[key])
                           for key in _COUNTER_KEYS)):
            raise SeekIndexError(code, "invalid counters")
        with self._lock:
            self._max_entries = max_entries
            self._rows = parsed
            self._counters = {key: counters[key] for key in _COUNTER_KEYS}
