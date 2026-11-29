"""Deterministic film-grain synthesis scheduling for per-frame grain layers."""

from __future__ import annotations

import math
import threading


class GrainError(ValueError):
    """Raised when a grain request or a configuration change is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


CONFIG_ERROR = "invalid_config"
DIMENSION_ERROR = "invalid_dimension"
SNAPSHOT_ERROR = "invalid_snapshot"

MASK64 = (1 << 64) - 1
_UINT64_DIVISOR = float(1 << 53)
_LUMA_SALT = 0xA0761D6478BD642F
_CHROMA_SALT = 0xE7037ED1A0B428DB
_X_STRIDE = 0x9E3779B97F4A7C15
_Y_STRIDE = 0xC2B2AE3D27D4EB4F
MAX_FRAME_PIXELS = 64_000_000


def _splitmix64(value: int) -> int:
    """Pure 64-bit SplitMix64 mixing step; holds no mutable state."""
    value = (value + 0x9E3779B97F4A7C15) & MASK64
    value = ((value ^ (value >> 30)) * 0xBF58476D1CE4E5B9) & MASK64
    value = ((value ^ (value >> 27)) * 0x94D049BB133111EB) & MASK64
    return value ^ (value >> 31)


def _fnv1a64(data: bytes) -> int:
    digest = 0xCBF29CE484222325
    for byte in data:
        digest ^= byte
        digest = (digest * 0x100000001B3) & MASK64
    return digest


def _is_real_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_real_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


class GrainSynthesisScheduler:
    """Generate a repeatable grain layer for any (stream, absolute frame) pair."""

    def __init__(self, seed: int = 0, tile: int = 64, intensity: float = 0.15,
                 chroma: float = 0.5) -> None:
        self._validate_config(seed, tile, intensity, chroma)
        self.seed = seed
        self.tile = tile
        self.intensity = intensity
        self.chroma = chroma
        self._lock = threading.RLock()
        self._renders = 0
        self._pixels = 0
        self._tiles = 0

    @staticmethod
    def _validate_config(seed: object, tile: object, intensity: object,
                         chroma: object) -> None:
        if not _is_real_int(seed) or seed < 0:
            raise GrainError(CONFIG_ERROR, "seed must be a non-negative integer")
        if not _is_real_int(tile) or tile < 1:
            raise GrainError(CONFIG_ERROR, "tile must be a positive integer")
        if not _is_real_number(intensity) or not math.isfinite(intensity) \
                or intensity < 0:
            raise GrainError(CONFIG_ERROR,
                             "intensity must be a finite non-negative number")
        if not _is_real_number(chroma) or not math.isfinite(chroma) \
                or not 0 <= chroma <= 1:
            raise GrainError(CONFIG_ERROR,
                             "chroma must be a finite number within [0, 1]")

    def _validate_request(self, stream_id: object, frame_index: object,
                          width: object, height: object) -> None:
        if not isinstance(stream_id, str) or stream_id == "":
            raise GrainError(DIMENSION_ERROR,
                             "stream_id must be a non-empty string")
        if not _is_real_int(frame_index) or frame_index < 0:
            raise GrainError(DIMENSION_ERROR,
                             "frame_index must be a non-negative integer")
        if not _is_real_int(width) or width < 1:
            raise GrainError(DIMENSION_ERROR,
                             "width must be a positive integer")
        if not _is_real_int(height) or height < 1:
            raise GrainError(DIMENSION_ERROR,
                             "height must be a positive integer")
        if width * height > MAX_FRAME_PIXELS:
            raise GrainError(DIMENSION_ERROR,
                             "frame pixel count exceeds %d" % MAX_FRAME_PIXELS)

    def configure(self, *, seed: int | None = None, tile: int | None = None,
                  intensity: float | None = None,
                  chroma: float | None = None) -> None:
        next_seed = self.seed if seed is None else seed
        next_tile = self.tile if tile is None else tile
        next_intensity = self.intensity if intensity is None else intensity
        next_chroma = self.chroma if chroma is None else chroma
        self._validate_config(next_seed, next_tile, next_intensity, next_chroma)
        with self._lock:
            self.seed = next_seed
            self.tile = next_tile
            self.intensity = next_intensity
            self.chroma = next_chroma

    def seed_for(self, stream_id: str, frame_index: int) -> int:
        if not isinstance(stream_id, str) or stream_id == "":
            raise GrainError(DIMENSION_ERROR,
                             "stream_id must be a non-empty string")
        if not _is_real_int(frame_index) or frame_index < 0:
            raise GrainError(DIMENSION_ERROR,
                             "frame_index must be a non-negative integer")
        stream_hash = _fnv1a64(stream_id.encode("utf-8"))
        mixed = _splitmix64((self.seed & MASK64) ^ stream_hash)
        mixed = _splitmix64(mixed ^ (frame_index & MASK64))
        return mixed & MASK64

    def frame_grain(self, stream_id: str, frame_index: int, width: int,
                    height: int, luma: list[float] | None = None) -> list[float]:
        self._validate_request(stream_id, frame_index, width, height)
        total = width * height
        if luma is not None:
            try:
                luma_length = len(luma)
            except TypeError:
                raise GrainError(DIMENSION_ERROR,
                                 "luma plane must be a sized sequence")
            if luma_length != total:
                raise GrainError(
                    DIMENSION_ERROR,
                    "luma plane length %d does not match frame size %d"
                    % (luma_length, total))
        frame_seed = self.seed_for(stream_id, frame_index)
        offsets = self._offsets(width, height)
        grain = self._render_layer(frame_seed, width, height, offsets,
                                   float(self.intensity), _LUMA_SALT)
        if luma is not None:
            for index, pixel_luma in enumerate(luma):
                grain[index] *= self.luma_weight(pixel_luma)
        with self._lock:
            self._renders += 1
            self._pixels += total
            self._tiles += len(offsets)
        return grain

    def luma_weight(self, mean_luma: float) -> float:
        clamped = min(255.0, max(0.0, float(mean_luma)))
        return 1.5 - (clamped / 255.0) * 0.5

    def modulate(self, grain: list[float], mean_luma: float) -> list[float]:
        weight = self.luma_weight(mean_luma)
        return [float(value) * weight for value in grain]

    def chroma_grain(self, stream_id: str, frame_index: int, width: int,
                     height: int) -> list[float]:
        self._validate_request(stream_id, frame_index, width, height)
        if self.chroma == 0:
            return [0.0] * (width * height)
        frame_seed = self.seed_for(stream_id, frame_index)
        offsets = self._offsets(width, height)
        return self._render_layer(frame_seed, width, height, offsets,
                                  float(self.chroma), _CHROMA_SALT)

    def _offsets(self, width: int, height: int) -> list[tuple[int, int]]:
        offsets = []
        y = 0
        while y < height:
            x = 0
            while x < width:
                offsets.append((x, y))
                x += self.tile
            y += self.tile
        return offsets

    def _render_layer(self, frame_seed: int, width: int, height: int,
                      offsets: list[tuple[int, int]], scale: float,
                      salt: int) -> list[float]:
        layer = [0.0] * (width * height)
        if scale == 0.0:
            return layer
        tile = self.tile
        for origin_x, origin_y in offsets:
            x_end = min(origin_x + tile, width)
            y_end = min(origin_y + tile, height)
            for y in range(origin_y, y_end):
                row_start = y * width
                coordinate_mix_y = (y * _Y_STRIDE) & MASK64
                for x in range(origin_x, x_end):
                    coordinate_mix = ((x * _X_STRIDE) & MASK64) ^ coordinate_mix_y
                    digest = _splitmix64(frame_seed ^ salt ^ coordinate_mix)
                    unit = (digest >> 11) / _UINT64_DIVISOR
                    layer[row_start + x] = (unit + unit - 1.0) * scale
        return layer

    def tile_offsets(self, width: int, height: int) -> list[tuple[int, int]]:
        if not _is_real_int(width) or width < 1:
            raise GrainError(DIMENSION_ERROR,
                             "width must be a positive integer")
        if not _is_real_int(height) or height < 1:
            raise GrainError(DIMENSION_ERROR,
                             "height must be a positive integer")
        return self._offsets(width, height)

    def blend_overlap(self, left: list[float], right: list[float],
                      overlap: int) -> list[float]:
        if not _is_real_int(overlap) or overlap < 0 \
                or overlap > len(left) or overlap > len(right):
            raise GrainError(DIMENSION_ERROR,
                             "overlap must stay within both input sequences")
        merged = list(left[:len(left) - overlap])
        left_start = len(left) - overlap
        for index in range(overlap):
            right_weight = (index + 1) / (overlap + 1)
            left_weight = 1.0 - right_weight
            merged.append(float(left[left_start + index]) * left_weight
                          + float(right[index]) * right_weight)
        merged.extend(float(value) for value in right[overlap:])
        return merged

    def stats(self) -> dict:
        with self._lock:
            return {
                "renders": self._renders,
                "pixels": self._pixels,
                "tiles": self._tiles,
            }

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "version": 1,
                "config": {
                    "seed": self.seed,
                    "tile": self.tile,
                    "intensity": self.intensity,
                    "chroma": self.chroma,
                },
                "stats": {
                    "renders": self._renders,
                    "pixels": self._pixels,
                    "tiles": self._tiles,
                },
            }

    def restore(self, state: dict) -> None:
        if not isinstance(state, dict):
            raise GrainError(SNAPSHOT_ERROR, "snapshot must be a dict")
        config = state.get("config")
        counters = state.get("stats")
        if not isinstance(config, dict) or not isinstance(counters, dict):
            raise GrainError(SNAPSHOT_ERROR,
                             "snapshot must contain config and stats sections")
        try:
            seed = config["seed"]
            tile = config["tile"]
            intensity = config["intensity"]
            chroma = config["chroma"]
        except (KeyError, TypeError):
            raise GrainError(SNAPSHOT_ERROR, "snapshot config is incomplete")
        try:
            self._validate_config(seed, tile, intensity, chroma)
        except GrainError:
            raise GrainError(SNAPSHOT_ERROR, "snapshot config is corrupted")
        restored_stats = {}
        for key in ("renders", "pixels", "tiles"):
            value = counters.get(key)
            if not _is_real_int(value) or value < 0:
                raise GrainError(SNAPSHOT_ERROR,
                                 "snapshot stats are corrupted")
            restored_stats[key] = value
        with self._lock:
            self.seed = seed
            self.tile = tile
            self.intensity = intensity
            self.chroma = chroma
            self._renders = restored_stats["renders"]
            self._pixels = restored_stats["pixels"]
            self._tiles = restored_stats["tiles"]

    def reset(self) -> None:
        with self._lock:
            self._renders = 0
            self._pixels = 0
            self._tiles = 0
