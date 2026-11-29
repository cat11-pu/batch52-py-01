"""GOP structure planning: IDR alignment, B-pyramid depth and decode timestamp offsets."""

from __future__ import annotations

import copy
import threading
from bisect import bisect_right
from dataclasses import dataclass


class GopStructureError(ValueError):
    """Raised when a GOP plan or a configuration change is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


CONFIG_ERROR = "invalid_config"
RANGE_ERROR = "invalid_range"
SNAPSHOT_ERROR = "invalid_snapshot"

MAX_FRAMES = 100_000
SNAPSHOT_VERSION = 1

_CONFIG_FIELDS = (
    "keyframe_interval",
    "max_b",
    "pyramid_depth",
    "ref_frames",
    "closed_gop",
)
_STAT_KEYS = ("frames", "gops", "b_frames", "idr_frames", "max_dts")
_FRAME_TYPES = frozenset(("I", "B", "P"))


@dataclass(frozen=True)
class FramePlan:
    """One planned frame: type, pyramid level, decode timestamp and owning GOP."""

    index: int
    frame_type: str
    level: int
    dts: int
    gop: int
    disposable: bool


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _empty_stats() -> dict:
    return {key: 0 for key in _STAT_KEYS}


def _validate_config_values(config: dict) -> None:
    interval = config["keyframe_interval"]
    if not _is_int(interval) or interval < 1:
        raise GopStructureError(
            CONFIG_ERROR,
            {"field": "keyframe_interval", "value": interval},
        )

    max_b = config["max_b"]
    if not _is_int(max_b) or max_b < 0:
        raise GopStructureError(
            CONFIG_ERROR,
            {"field": "max_b", "value": max_b},
        )

    depth = config["pyramid_depth"]
    if not _is_int(depth) or depth < 1:
        raise GopStructureError(
            CONFIG_ERROR,
            {"field": "pyramid_depth", "value": depth},
        )

    refs = config["ref_frames"]
    if not _is_int(refs) or refs < 1:
        raise GopStructureError(
            CONFIG_ERROR,
            {"field": "ref_frames", "value": refs},
        )

    closed = config["closed_gop"]
    if not isinstance(closed, bool):
        raise GopStructureError(
            CONFIG_ERROR,
            {"field": "closed_gop", "value": closed},
        )


def _validate_frame_count(frame_count: object) -> int:
    if not _is_int(frame_count) or frame_count < 0 or frame_count > MAX_FRAMES:
        raise GopStructureError(RANGE_ERROR, {"frame_count": frame_count})
    return frame_count


def _normalize_segment_starts(frame_count: int,
                              segment_starts: object) -> tuple[int, ...]:
    if segment_starts is None:
        segment_starts = ()
    try:
        iterator = iter(segment_starts)
    except TypeError:
        raise GopStructureError(
            RANGE_ERROR,
            {"segment_starts": segment_starts},
        ) from None

    starts = set()
    for start in iterator:
        if not _is_int(start) or start < 0 or start >= frame_count:
            raise GopStructureError(RANGE_ERROR, {"segment_start": start})
        starts.add(start)
    return tuple(sorted(starts))


def _validate_index(index: object, frame_count: int) -> int:
    if not _is_int(index) or index < 0 or index >= frame_count:
        raise GopStructureError(
            RANGE_ERROR,
            {"index": index, "frame_count": frame_count},
        )
    return index


def _effective_depth(config: dict) -> int:
    # A level-L B frame needs L + 1 reference slots.  Never report a depth
    # that would silently exceed ref_frames, and do not advertise layers that
    # a B run of max_b frames cannot reach.
    if config["max_b"] == 0:
        return 0
    reference_depth = max(1, config["ref_frames"] - 1)
    return min(config["pyramid_depth"], config["max_b"], reference_depth)


def _gop_starts(config: dict, frame_count: int,
                segment_starts: tuple[int, ...]) -> list[int]:
    if frame_count == 0:
        return []

    forced = set(segment_starts)
    interval = config["keyframe_interval"]
    starts = [0]
    next_due = interval
    for index in range(1, frame_count):
        if index in forced or index == next_due:
            starts.append(index)
            next_due = index + interval
    return starts


def _build_plan(config: dict, frame_count: int,
                segment_starts: tuple[int, ...]) -> tuple[FramePlan, ...]:
    if frame_count == 0:
        return ()

    starts = _gop_starts(config, frame_count, segment_starts)
    depth = _effective_depth(config)
    max_b = config["max_b"]
    cycle = max_b + 1
    open_gop = not config["closed_gop"]
    plan: list[FramePlan] = []
    gop = 0
    seen_p = False
    dts = 0

    for index in range(frame_count):
        if gop + 1 < len(starts) and index == starts[gop + 1]:
            gop += 1
            seen_p = False
        start = starts[gop]

        if index == start:
            frame_type = "I"
            level = 0
            disposable = False
            advance = 1
        else:
            pos = index - start
            slot = pos % cycle
            if max_b > 0 and 1 <= slot <= max_b:
                frame_type = "B"
                level = min(slot, depth)
                disposable = open_gop and not seen_p
                advance = 1 + level
            else:
                frame_type = "P"
                level = 0
                disposable = False
                advance = 1
                seen_p = True

        if index > 0:
            dts += advance

        plan.append(FramePlan(
            index=index,
            frame_type=frame_type,
            level=level,
            dts=dts,
            gop=gop,
            disposable=disposable,
        ))

    return tuple(plan)


def _stats_for(plan: tuple[FramePlan, ...]) -> dict:
    if not plan:
        return _empty_stats()
    return {
        "frames": len(plan),
        "gops": plan[-1].gop + 1,
        "b_frames": sum(1 for frame in plan if frame.frame_type == "B"),
        "idr_frames": sum(1 for frame in plan if frame.frame_type == "I"),
        "max_dts": max(frame.dts for frame in plan),
    }


class GopStructurePlanner:
    """Plan frame types and decode timestamp offsets for a segmented encoder."""

    def __init__(self, keyframe_interval: int = 60, max_b: int = 0,
                 pyramid_depth: int = 1, ref_frames: int = 2,
                 closed_gop: bool = True) -> None:
        config = {
            "keyframe_interval": keyframe_interval,
            "max_b": max_b,
            "pyramid_depth": pyramid_depth,
            "ref_frames": ref_frames,
            "closed_gop": closed_gop,
        }
        _validate_config_values(config)
        self._lock = threading.RLock()
        self._config = config
        self._last_plan: tuple[FramePlan, ...] = ()
        self._stats = _empty_stats()

    @property
    def keyframe_interval(self) -> int:
        with self._lock:
            return self._config["keyframe_interval"]

    @property
    def max_b(self) -> int:
        with self._lock:
            return self._config["max_b"]

    @property
    def pyramid_depth(self) -> int:
        with self._lock:
            return self._config["pyramid_depth"]

    @property
    def ref_frames(self) -> int:
        with self._lock:
            return self._config["ref_frames"]

    @property
    def closed_gop(self) -> bool:
        with self._lock:
            return self._config["closed_gop"]

    def configure(self, *, keyframe_interval: int | None = None,
                  max_b: int | None = None, pyramid_depth: int | None = None,
                  ref_frames: int | None = None,
                  closed_gop: bool | None = None) -> None:
        with self._lock:
            config = dict(self._config)
            if keyframe_interval is not None:
                config["keyframe_interval"] = keyframe_interval
            if max_b is not None:
                config["max_b"] = max_b
            if pyramid_depth is not None:
                config["pyramid_depth"] = pyramid_depth
            if ref_frames is not None:
                config["ref_frames"] = ref_frames
            if closed_gop is not None:
                config["closed_gop"] = closed_gop

            _validate_config_values(config)
            self._config = config
            self._last_plan = ()
            self._stats = _empty_stats()

    def effective_depth(self) -> int:
        with self._lock:
            return _effective_depth(self._config)

    def _prepare(self, frame_count: object,
                 segment_starts: object) -> tuple[int, tuple[int, ...]]:
        count = _validate_frame_count(frame_count)
        segments = _normalize_segment_starts(count, segment_starts)
        return count, segments

    def gop_starts(self, frame_count: int, segment_starts=()) -> list[int]:
        with self._lock:
            count, segments = self._prepare(frame_count, segment_starts)
            return _gop_starts(self._config, count, segments)

    def gop_bounds(self, frame_count: int,
                   segment_starts=()) -> list[tuple[int, int]]:
        with self._lock:
            count, segments = self._prepare(frame_count, segment_starts)
            starts = _gop_starts(self._config, count, segments)
            if not starts:
                return []
            ends = starts[1:] + [count]
            return list(zip(starts, ends))

    def gop_index(self, index: int, frame_count: int,
                  segment_starts=()) -> int:
        with self._lock:
            count, segments = self._prepare(frame_count, segment_starts)
            frame = _validate_index(index, count)
            starts = _gop_starts(self._config, count, segments)
            return bisect_right(starts, frame) - 1

    def frame_type(self, index: int, frame_count: int,
                   segment_starts=()) -> str:
        with self._lock:
            count, segments = self._prepare(frame_count, segment_starts)
            frame = _validate_index(index, count)
            return _build_plan(self._config, count, segments)[frame].frame_type

    def frame_types(self, frame_count: int, segment_starts=()) -> list[str]:
        with self._lock:
            count, segments = self._prepare(frame_count, segment_starts)
            return [
                frame.frame_type
                for frame in _build_plan(self._config, count, segments)
            ]

    def reorder_level(self, index: int, frame_count: int,
                      segment_starts=()) -> int:
        with self._lock:
            count, segments = self._prepare(frame_count, segment_starts)
            frame = _validate_index(index, count)
            return _build_plan(self._config, count, segments)[frame].level

    def dts_offset(self, index: int, frame_count: int,
                   segment_starts=()) -> int:
        with self._lock:
            count, segments = self._prepare(frame_count, segment_starts)
            frame = _validate_index(index, count)
            return _build_plan(self._config, count, segments)[frame].dts

    def plan(self, frame_count: int, segment_starts=()) -> list[FramePlan]:
        with self._lock:
            count, segments = self._prepare(frame_count, segment_starts)
            plan = _build_plan(self._config, count, segments)
            self._last_plan = plan
            self._stats = _stats_for(plan)
            return list(plan)

    def stats(self) -> dict:
        with self._lock:
            return dict(self._stats)

    def snapshot(self) -> dict:
        with self._lock:
            state = {
                "version": SNAPSHOT_VERSION,
                "config": dict(self._config),
                "plan": [
                    {
                        "index": frame.index,
                        "frame_type": frame.frame_type,
                        "level": frame.level,
                        "dts": frame.dts,
                        "gop": frame.gop,
                        "disposable": frame.disposable,
                    }
                    for frame in self._last_plan
                ],
                "stats": dict(self._stats),
            }
            return copy.deepcopy(state)

    def restore(self, state: dict) -> None:
        with self._lock:
            config, plan, stats = self._parse_snapshot(state)
            self._config = config
            self._last_plan = plan
            self._stats = stats

    @staticmethod
    def _snapshot_error(detail: object = None) -> GopStructureError:
        return GopStructureError(SNAPSHOT_ERROR, detail)

    def _parse_snapshot(self, state):
        if not isinstance(state, dict):
            raise self._snapshot_error("snapshot must be a dict")
        try:
            value = copy.deepcopy(state)
        except Exception as exc:
            raise self._snapshot_error("snapshot is not copyable") from exc

        if set(value) != {"version", "config", "plan", "stats"}:
            raise self._snapshot_error("snapshot keys")
        if not _is_int(value["version"]) or value["version"] != SNAPSHOT_VERSION:
            raise self._snapshot_error("snapshot version")

        raw_config = value["config"]
        if not isinstance(raw_config, dict) \
                or set(raw_config) != set(_CONFIG_FIELDS):
            raise self._snapshot_error("snapshot config")
        config = {key: raw_config[key] for key in _CONFIG_FIELDS}
        try:
            _validate_config_values(config)
        except GopStructureError as exc:
            raise self._snapshot_error("snapshot config") from exc

        raw_plan = value["plan"]
        if not isinstance(raw_plan, (list, tuple)):
            raise self._snapshot_error("snapshot plan")
        if len(raw_plan) > MAX_FRAMES:
            raise self._snapshot_error("snapshot plan is too long")

        plan: list[FramePlan] = []
        for position, item in enumerate(raw_plan):
            if isinstance(item, FramePlan):
                frame = FramePlan(
                    index=item.index,
                    frame_type=item.frame_type,
                    level=item.level,
                    dts=item.dts,
                    gop=item.gop,
                    disposable=item.disposable,
                )
            elif isinstance(item, dict) \
                    and set(item) == {"index", "frame_type", "level",
                                      "dts", "gop", "disposable"}:
                frame = FramePlan(
                    index=item["index"],
                    frame_type=item["frame_type"],
                    level=item["level"],
                    dts=item["dts"],
                    gop=item["gop"],
                    disposable=item["disposable"],
                )
            else:
                raise self._snapshot_error(f"snapshot plan frame {position}")

            if frame.index != position \
                    or frame.frame_type not in _FRAME_TYPES \
                    or not _is_int(frame.level) or frame.level < 0 \
                    or not _is_int(frame.dts) or frame.dts < 0 \
                    or not _is_int(frame.gop) or frame.gop < 0 \
                    or not isinstance(frame.disposable, bool):
                raise self._snapshot_error(f"snapshot plan frame {position}")
            plan.append(frame)

        stored = tuple(plan)
        idr_starts = tuple(
            frame.index for frame in stored
            if frame.frame_type == "I" and frame.index > 0
        )
        expected = _build_plan(config, len(stored), idr_starts)
        if stored != expected:
            raise self._snapshot_error("snapshot plan is inconsistent")

        raw_stats = value["stats"]
        if not isinstance(raw_stats, dict) or set(raw_stats) != set(_STAT_KEYS):
            raise self._snapshot_error("snapshot stats")
        for key in _STAT_KEYS:
            item = raw_stats[key]
            if not _is_int(item) or item < 0:
                raise self._snapshot_error("snapshot stats")
        expected_stats = _stats_for(expected)
        if raw_stats != expected_stats:
            raise self._snapshot_error("snapshot stats are inconsistent")

        return config, expected, dict(expected_stats)

    def reset(self) -> None:
        with self._lock:
            self._last_plan = ()
            self._stats = _empty_stats()
