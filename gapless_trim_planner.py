"""Gapless trim planning: encoder delay, tail padding and timestamp rebasing."""

from __future__ import annotations

import copy
import threading
from dataclasses import dataclass

MAX_DECODED_SAMPLES = 100_000_000
SNAPSHOT_VERSION = 1
_STAT_KEYS = ("plans", "samples_in", "samples_out")


class GaplessError(ValueError):
    """Raised when a trim plan or a configuration change is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class TrimPlan:
    """Sample window selected for one track or segment."""

    start_sample: int
    end_sample: int
    output_samples: int
    first_timestamp: int
    duration_ms: float


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _validate_config(
    encoder_delay: object, padding: object, sample_rate: object
) -> tuple[int, int, int]:
    if not _is_int(encoder_delay) or encoder_delay < 0:
        raise GaplessError(
            "GAPLESS_ENCODER_DELAY_INVALID", {"encoder_delay": encoder_delay}
        )
    if not _is_int(padding) or padding < 0:
        raise GaplessError("GAPLESS_PADDING_INVALID", {"padding": padding})
    if not _is_int(sample_rate) or sample_rate <= 0:
        raise GaplessError(
            "GAPLESS_SAMPLE_RATE_INVALID", {"sample_rate": sample_rate}
        )
    return encoder_delay, padding, sample_rate


def _validate_decoded_samples(decoded_samples: object) -> int:
    if not _is_int(decoded_samples) or decoded_samples < 0:
        raise GaplessError(
            "GAPLESS_DECODED_SAMPLES_INVALID",
            {"decoded_samples": decoded_samples},
        )
    if decoded_samples > MAX_DECODED_SAMPLES:
        raise GaplessError(
            "GAPLESS_DECODED_SAMPLES_TOO_LARGE",
            {
                "decoded_samples": decoded_samples,
                "max": MAX_DECODED_SAMPLES,
            },
        )
    return decoded_samples


def _parse_trim(trim: object, decoded_samples: int) -> tuple[int, int]:
    if trim is None:
        return 0, decoded_samples
    if isinstance(trim, (str, bytes)):
        raise GaplessError("GAPLESS_TRIM_INVALID", {"trim": trim})
    try:
        start_sample, end_sample = trim
    except (TypeError, ValueError):
        raise GaplessError("GAPLESS_TRIM_INVALID", {"trim": trim}) from None
    if not _is_int(start_sample) or not _is_int(end_sample):
        raise GaplessError("GAPLESS_TRIM_INVALID", {"trim": trim})
    if start_sample > end_sample:
        raise GaplessError(
            "GAPLESS_TRIM_REVERSED",
            {"start_sample": start_sample, "end_sample": end_sample},
        )
    if start_sample < 0 or end_sample > decoded_samples:
        raise GaplessError(
            "GAPLESS_TRIM_OUT_OF_RANGE",
            {
                "start_sample": start_sample,
                "end_sample": end_sample,
                "decoded_samples": decoded_samples,
            },
        )
    return start_sample, end_sample


class GaplessTrimPlanner:
    """Compute gapless sample windows for encoder-delayed, padded streams."""

    MAX_DECODED_SAMPLES = MAX_DECODED_SAMPLES

    def __init__(self, encoder_delay: int = 0, padding: int = 0,
                 sample_rate: int = 44100) -> None:
        encoder_delay, padding, sample_rate = _validate_config(
            encoder_delay, padding, sample_rate
        )
        self.encoder_delay = encoder_delay
        self.padding = padding
        self.sample_rate = sample_rate
        self._lock = threading.RLock()
        self._stats = {key: 0 for key in _STAT_KEYS}

    def configure(self, *, encoder_delay: int | None = None,
                  padding: int | None = None,
                  sample_rate: int | None = None) -> None:
        with self._lock:
            new_delay = (
                self.encoder_delay
                if encoder_delay is None
                else encoder_delay
            )
            new_padding = self.padding if padding is None else padding
            new_rate = self.sample_rate if sample_rate is None else sample_rate
            new_delay, new_padding, new_rate = _validate_config(
                new_delay, new_padding, new_rate
            )
            self.encoder_delay = new_delay
            self.padding = new_padding
            self.sample_rate = new_rate

    @staticmethod
    def _bounds(
        decoded_samples: object,
        trim: object,
        encoder_delay: int,
        padding: int,
    ) -> tuple[int, int]:
        decoded_samples = _validate_decoded_samples(decoded_samples)
        trim_start, trim_end = _parse_trim(trim, decoded_samples)
        start_sample = max(encoder_delay, trim_start)
        end_sample = min(decoded_samples - padding, trim_end)
        if end_sample < start_sample:
            end_sample = start_sample
        return start_sample, end_sample

    @staticmethod
    def _make_plan(
        decoded_samples: object,
        trim: object,
        encoder_delay: int,
        padding: int,
        sample_rate: int,
        first_timestamp: int,
    ) -> TrimPlan:
        start_sample, end_sample = GaplessTrimPlanner._bounds(
            decoded_samples, trim, encoder_delay, padding
        )
        output_samples = end_sample - start_sample
        duration_ms = output_samples * 1000.0 / sample_rate
        return TrimPlan(
            start_sample=start_sample,
            end_sample=end_sample,
            output_samples=output_samples,
            first_timestamp=first_timestamp,
            duration_ms=duration_ms,
        )

    def plan(self, decoded_samples: int, trim=None) -> TrimPlan:
        with self._lock:
            encoder_delay, padding, sample_rate = _validate_config(
                self.encoder_delay, self.padding, self.sample_rate
            )
            result = self._make_plan(
                decoded_samples,
                trim,
                encoder_delay,
                padding,
                sample_rate,
                0,
            )
            self._stats["plans"] += 1
            self._stats["samples_in"] += decoded_samples
            self._stats["samples_out"] += result.output_samples
            return result

    def trim_bounds(self, decoded_samples: int,
                    trim=None) -> tuple[int, int]:
        with self._lock:
            encoder_delay, padding, _ = _validate_config(
                self.encoder_delay, self.padding, self.sample_rate
            )
            return self._bounds(
                decoded_samples, trim, encoder_delay, padding
            )

    def apply_trim(self, decoded_samples: int, trim=None) -> int:
        with self._lock:
            encoder_delay, padding, _ = _validate_config(
                self.encoder_delay, self.padding, self.sample_rate
            )
            start_sample, end_sample = self._bounds(
                decoded_samples, trim, encoder_delay, padding
            )
            return max(0, end_sample - start_sample)

    def rebase(self, timestamps: list[int]) -> list[int]:
        if isinstance(timestamps, (str, bytes)):
            raise GaplessError(
                "GAPLESS_TIMESTAMPS_INVALID", {"timestamps": timestamps}
            )
        try:
            values = list(timestamps)
        except TypeError:
            raise GaplessError(
                "GAPLESS_TIMESTAMPS_INVALID", {"timestamps": timestamps}
            ) from None
        if not values:
            raise GaplessError(
                "GAPLESS_TIMESTAMPS_EMPTY", {"timestamps": timestamps}
            )
        if not all(_is_int(value) for value in values):
            raise GaplessError(
                "GAPLESS_TIMESTAMPS_INVALID", {"timestamps": timestamps}
            )
        for previous, current in zip(values, values[1:]):
            if current <= previous:
                raise GaplessError(
                    "GAPLESS_TIMESTAMPS_NOT_INCREASING",
                    {"previous": previous, "current": current},
                )
        first = values[0]
        return [value - first for value in values]

    def declared_delay(self, container_value) -> int:
        if container_value is None:
            return 0
        if not _is_int(container_value) or container_value < 0:
            raise GaplessError(
                "GAPLESS_DECLARED_DELAY_INVALID",
                {"container_value": container_value},
            )
        return container_value

    def split_frames(self, sample_count: int, frame_size: int) -> list[int]:
        if not _is_int(sample_count) or sample_count < 0:
            raise GaplessError(
                "GAPLESS_SAMPLE_COUNT_INVALID",
                {"sample_count": sample_count},
            )
        if not _is_int(frame_size) or frame_size < 1:
            raise GaplessError(
                "GAPLESS_FRAME_SIZE_INVALID", {"frame_size": frame_size}
            )
        full_frames, remainder = divmod(sample_count, frame_size)
        result = [frame_size] * full_frames
        if remainder:
            result.append(remainder)
        return result

    def chain(self, decoded_list: list[int],
              trims=None) -> list[TrimPlan]:
        if isinstance(decoded_list, (str, bytes)):
            raise GaplessError(
                "GAPLESS_CHAIN_INVALID", {"decoded_list": decoded_list}
            )
        try:
            decoded_values = list(decoded_list)
        except TypeError:
            raise GaplessError(
                "GAPLESS_CHAIN_INVALID", {"decoded_list": decoded_list}
            ) from None

        if trims is None:
            trim_values = [None] * len(decoded_values)
        else:
            if isinstance(trims, (str, bytes)):
                raise GaplessError(
                    "GAPLESS_TRIMS_INVALID", {"trims": trims}
                )
            try:
                trim_values = list(trims)
            except TypeError:
                raise GaplessError(
                    "GAPLESS_TRIMS_INVALID", {"trims": trims}
                ) from None
            if len(trim_values) != len(decoded_values):
                raise GaplessError(
                    "GAPLESS_TRIMS_LENGTH_MISMATCH",
                    {
                        "decoded": len(decoded_values),
                        "trims": len(trim_values),
                    },
                )

        with self._lock:
            encoder_delay, padding, sample_rate = _validate_config(
                self.encoder_delay, self.padding, self.sample_rate
            )
            plans: list[TrimPlan] = []
            cursor = 0
            samples_in = 0
            samples_out = 0
            for decoded_samples, trim in zip(decoded_values, trim_values):
                result = self._make_plan(
                    decoded_samples,
                    trim,
                    encoder_delay,
                    padding,
                    sample_rate,
                    cursor,
                )
                plans.append(result)
                cursor += result.output_samples
                samples_in += decoded_samples
                samples_out += result.output_samples
            self._stats["plans"] += len(plans)
            self._stats["samples_in"] += samples_in
            self._stats["samples_out"] += samples_out
            return plans

    def stats(self) -> dict:
        with self._lock:
            return dict(self._stats)

    def snapshot(self) -> dict:
        with self._lock:
            return copy.deepcopy(
                {
                    "version": SNAPSHOT_VERSION,
                    "encoder_delay": self.encoder_delay,
                    "padding": self.padding,
                    "sample_rate": self.sample_rate,
                    "stats": dict(self._stats),
                }
            )

    @staticmethod
    def _parse_snapshot(state: object) -> tuple[int, int, int, dict]:
        def invalid(detail: object) -> None:
            raise GaplessError("GAPLESS_SNAPSHOT_INVALID", detail)

        if not isinstance(state, dict):
            invalid({"reason": "state_not_mapping"})
        version = state.get("version")
        if not _is_int(version) or version != SNAPSHOT_VERSION:
            invalid({"reason": "version", "version": version})

        config = state.get("config")
        if config is None:
            config = state
        if not isinstance(config, dict):
            invalid({"reason": "config_not_mapping"})
        try:
            encoder_delay = config["encoder_delay"]
            padding = config["padding"]
            sample_rate = config["sample_rate"]
        except KeyError as exc:
            invalid({"reason": "config_missing", "key": exc.args[0]})
        try:
            encoder_delay, padding, sample_rate = _validate_config(
                encoder_delay, padding, sample_rate
            )
        except GaplessError as exc:
            invalid({"reason": "config", "code": exc.code, "detail": exc.detail})

        stats_raw = state.get("stats")
        if not isinstance(stats_raw, dict):
            invalid({"reason": "stats_not_mapping"})
        missing = set(_STAT_KEYS) - set(stats_raw)
        if missing:
            invalid({"reason": "stats_missing", "keys": sorted(missing)})
        stats: dict[str, int] = {}
        for key in _STAT_KEYS:
            value = stats_raw[key]
            if not _is_int(value) or value < 0:
                invalid({"reason": "stat_invalid", "key": key, "value": value})
            stats[key] = value
        return encoder_delay, padding, sample_rate, stats

    def restore(self, state: dict) -> None:
        with self._lock:
            try:
                snapshot = copy.deepcopy(state)
            except Exception:
                raise GaplessError(
                    "GAPLESS_SNAPSHOT_INVALID",
                    {"reason": "state_not_copyable"},
                ) from None
            encoder_delay, padding, sample_rate, stats = self._parse_snapshot(
                snapshot
            )
            self.encoder_delay = encoder_delay
            self.padding = padding
            self.sample_rate = sample_rate
            self._stats = stats

    def reset(self) -> None:
        with self._lock:
            self._stats = {key: 0 for key in _STAT_KEYS}
