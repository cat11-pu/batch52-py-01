"""Chroma siting converter: subsampling phase, odd sizes and rounding."""

from __future__ import annotations

import threading

FORMAT_SUBSAMPLING = {"4:4:4": (1, 1), "4:2:2": (2, 1), "4:2:0": (2, 2)}
SITING_PHASE = {"left": 0.0, "center": 0.5}
BIT_DEPTHS = (8, 10, 12)

_MAX_FRAME_DIMENSION = 8192
_COUNTER_NAMES = ("frames", "input_samples", "output_samples")
_SNAPSHOT_KEYS = {
    "src_format",
    "dst_format",
    "siting",
    "bit_depth",
    "counters",
}


class ChromaSitingError(ValueError):
    """Raised when the converter refuses a configuration or a plane set."""

    def __init__(self, code, detail=None):
        super().__init__(code)
        self.code = code
        self.detail = detail


class ChromaSitingConverter:
    """Convert between 4:4:4, 4:2:2 and 4:2:0 with an explicit chroma phase."""

    def __init__(self):
        self._lock = threading.RLock()
        self._src_format = ""
        self._dst_format = ""
        self._siting = ""
        self._bit_depth = 8
        self._counters = {name: 0 for name in _COUNTER_NAMES}

    def configure(self, src_format, dst_format, siting, bit_depth=8):
        """Install the source and target formats, the siting and the depth."""
        with self._lock:
            config = self._validate_config(
                src_format, dst_format, siting, bit_depth
            )
            (
                self._src_format,
                self._dst_format,
                self._siting,
                self._bit_depth,
            ) = config

    def convert(self, planes):
        """Convert one frame of planes and return a new plane dictionary."""
        with self._lock:
            if not self._is_configured():
                self._error(
                    "CS_INVALID_CONFIG",
                    "configure() must be called before convert()",
                )

            y, u, v, width, height, src_chroma_shape = self._validate_planes(
                planes
            )
            src_format = self._src_format
            dst_format = self._dst_format
            siting = self._siting

            if src_format == dst_format:
                out_u = u
                out_v = v
            else:
                src_hsub, src_vsub = FORMAT_SUBSAMPLING[src_format]
                dst_hsub, dst_vsub = FORMAT_SUBSAMPLING[dst_format]
                out_u = self._resample_plane(
                    u,
                    width,
                    height,
                    src_hsub,
                    src_vsub,
                    dst_hsub,
                    dst_vsub,
                    siting,
                )
                out_v = self._resample_plane(
                    v,
                    width,
                    height,
                    src_hsub,
                    src_vsub,
                    dst_hsub,
                    dst_vsub,
                    siting,
                )

            dst_chroma_shape = self._shape_for_format(
                width, height, dst_format
            )
            input_samples = (
                width * height
                + 2 * src_chroma_shape[0] * src_chroma_shape[1]
            )
            output_samples = (
                width * height + 2 * dst_chroma_shape[0] * dst_chroma_shape[1]
            )

            self._counters["frames"] += 1
            self._counters["input_samples"] += input_samples
            self._counters["output_samples"] += output_samples
            return {"y": y, "u": out_u, "v": out_v}

    def chroma_shape(self, width, height, fmt=None):
        """Return the chroma plane size for one format and frame size."""
        width = self._validate_dimension(width, "width")
        height = self._validate_dimension(height, "height")
        with self._lock:
            if fmt is None:
                if not self._is_configured():
                    self._error(
                        "CS_INVALID_CONFIG",
                        "fmt is required before configure()",
                    )
                fmt = self._src_format
            return self._shape_for_format(width, height, fmt)

    def output_shape(self, width, height):
        """Return the y, u and v plane sizes produced by convert()."""
        width = self._validate_dimension(width, "width")
        height = self._validate_dimension(height, "height")
        with self._lock:
            if not self._is_configured():
                self._error(
                    "CS_INVALID_CONFIG",
                    "configure() must be called before output_shape()",
                )
            chroma = self._shape_for_format(width, height, self._dst_format)
            return {"y": (width, height), "u": chroma, "v": chroma}

    def phase_offsets(self):
        """Return the horizontal and vertical chroma phase in luma samples."""
        with self._lock:
            if not self._is_configured():
                self._error(
                    "CS_INVALID_CONFIG",
                    "configure() must be called before phase_offsets()",
                )
            phase = SITING_PHASE[self._siting]
            return (phase, phase)

    def is_identity(self):
        """Report whether source and target formats are the same."""
        with self._lock:
            return (
                self._is_configured()
                and self._src_format == self._dst_format
            )

    def value_limits(self):
        """Return the inclusive sample range for the configured bit depth."""
        with self._lock:
            return (0, (1 << self._bit_depth) - 1)

    def reset(self):
        """Zero the frame and sample counters, keeping the configuration."""
        with self._lock:
            self._counters = {name: 0 for name in _COUNTER_NAMES}

    def stats(self):
        """Return the frame, input sample and output sample counters."""
        with self._lock:
            return {name: self._counters[name] for name in _COUNTER_NAMES}

    def snapshot(self):
        """Return a detached snapshot of formats, siting, depth and counters."""
        with self._lock:
            return {
                "src_format": self._src_format,
                "dst_format": self._dst_format,
                "siting": self._siting,
                "bit_depth": self._bit_depth,
                "counters": {
                    name: self._counters[name] for name in _COUNTER_NAMES
                },
            }

    def restore(self, state):
        """Rebuild the converter from a snapshot produced by snapshot()."""
        with self._lock:
            config, counters = self._validate_snapshot(state)
            (
                self._src_format,
                self._dst_format,
                self._siting,
                self._bit_depth,
            ) = config
            self._counters = counters

    @staticmethod
    def _error(code, detail):
        raise ChromaSitingError(code, detail)

    @classmethod
    def _validate_config(cls, src_format, dst_format, siting, bit_depth):
        if (
            not isinstance(src_format, str)
            or src_format not in FORMAT_SUBSAMPLING
        ):
            cls._error(
                "CS_INVALID_CONFIG",
                f"unsupported source format: {src_format!r}",
            )
        if (
            not isinstance(dst_format, str)
            or dst_format not in FORMAT_SUBSAMPLING
        ):
            cls._error(
                "CS_INVALID_CONFIG",
                f"unsupported destination format: {dst_format!r}",
            )
        if not isinstance(siting, str) or siting not in SITING_PHASE:
            cls._error(
                "CS_INVALID_CONFIG", f"unsupported chroma siting: {siting!r}"
            )
        if (
            not isinstance(bit_depth, int)
            or isinstance(bit_depth, bool)
            or bit_depth not in BIT_DEPTHS
        ):
            cls._error(
                "CS_INVALID_CONFIG", f"unsupported bit depth: {bit_depth!r}"
            )
        return src_format, dst_format, siting, bit_depth

    @staticmethod
    def _validate_dimension(value, name):
        if (
            not isinstance(value, int)
            or isinstance(value, bool)
            or value < 1
            or value > _MAX_FRAME_DIMENSION
        ):
            raise ChromaSitingError(
                "CS_INVALID_PLANE",
                f"{name} must be an integer in [1, {_MAX_FRAME_DIMENSION}]",
            )
        return value

    def _is_configured(self):
        return bool(self._src_format and self._dst_format and self._siting)

    @staticmethod
    def _shape_for_format(width, height, fmt):
        if not isinstance(fmt, str) or fmt not in FORMAT_SUBSAMPLING:
            raise ChromaSitingError(
                "CS_INVALID_CONFIG", f"unsupported pixel format: {fmt!r}"
            )
        hsub, vsub = FORMAT_SUBSAMPLING[fmt]
        return ((width + hsub - 1) // hsub, (height + vsub - 1) // vsub)

    def _validate_planes(self, planes):
        if not isinstance(planes, dict):
            self._error("CS_INVALID_PLANE", "planes must be a dictionary")
        for name in ("y", "u", "v"):
            if name not in planes:
                self._error(
                    "CS_INVALID_PLANE", f"missing {name!r} plane"
                )

        y_plane = planes["y"]
        if not isinstance(y_plane, (list, tuple)) or not y_plane:
            self._error("CS_INVALID_PLANE", "y plane must be a non-empty matrix")
        first_row = y_plane[0]
        if not isinstance(first_row, (list, tuple)):
            self._error("CS_INVALID_PLANE", "y plane rows must be sequences")

        height = len(y_plane)
        width = len(first_row)
        width = self._validate_dimension(width, "width")
        height = self._validate_dimension(height, "height")

        src_chroma_shape = self._shape_for_format(
            width, height, self._src_format
        )
        low, high = self.value_limits()
        y = self._normalize_plane(
            planes["y"], "y", width, height, low, high
        )
        u = self._normalize_plane(
            planes["u"],
            "u",
            src_chroma_shape[0],
            src_chroma_shape[1],
            low,
            high,
        )
        v = self._normalize_plane(
            planes["v"],
            "v",
            src_chroma_shape[0],
            src_chroma_shape[1],
            low,
            high,
        )
        return y, u, v, width, height, src_chroma_shape

    @staticmethod
    def _normalize_plane(plane, name, expected_width, expected_height, low, high):
        if not isinstance(plane, (list, tuple)):
            raise ChromaSitingError(
                "CS_INVALID_PLANE", f"{name} plane must be a matrix"
            )
        if len(plane) != expected_height:
            raise ChromaSitingError(
                "CS_INVALID_PLANE",
                f"{name} plane height is {len(plane)}, expected "
                f"{expected_height}",
            )

        result = []
        for row_index, row in enumerate(plane):
            if not isinstance(row, (list, tuple)):
                raise ChromaSitingError(
                    "CS_INVALID_PLANE",
                    f"{name} plane row {row_index} must be a sequence",
                )
            if len(row) != expected_width:
                raise ChromaSitingError(
                    "CS_INVALID_PLANE",
                    f"{name} plane row {row_index} width is {len(row)}, "
                    f"expected {expected_width}",
                )
            result_row = []
            for column_index, value in enumerate(row):
                if (
                    not isinstance(value, int)
                    or isinstance(value, bool)
                    or value < low
                    or value > high
                ):
                    raise ChromaSitingError(
                        "CS_INVALID_PLANE",
                        f"{name}[{row_index}][{column_index}] must be an "
                        f"integer in [{low}, {high}]",
                    )
                result_row.append(value)
            result.append(result_row)
        return result

    @classmethod
    def _resample_plane(
        cls,
        plane,
        width,
        height,
        src_hsub,
        src_vsub,
        dst_hsub,
        dst_vsub,
        siting,
    ):
        dst_width = (width + dst_hsub - 1) // dst_hsub
        dst_height = (height + dst_vsub - 1) // dst_vsub
        src_height = len(plane)
        src_width = len(plane[0])
        x_weights = cls._axis_weights(
            src_width, dst_width, width, src_hsub, dst_hsub, siting
        )
        y_weights = cls._axis_weights(
            src_height, dst_height, height, src_vsub, dst_vsub, siting
        )

        out = []
        for y_entries in y_weights:
            out_row = []
            for x_entries in x_weights:
                total = 0
                denominator = 1
                for src_y, y_numerator, y_denominator in y_entries:
                    row = plane[src_y]
                    for src_x, x_numerator, x_denominator in x_entries:
                        total += row[src_x] * y_numerator * x_numerator
                        denominator = y_denominator * x_denominator
                out_row.append(cls._round_half_up(total, denominator))
            out.append(out_row)
        return out

    @staticmethod
    def _axis_weights(
        src_length, dst_length, full_length, src_sub, dst_sub, siting
    ):
        if src_sub == dst_sub:
            if src_length != dst_length:
                raise ChromaSitingError(
                    "CS_INVALID_PLANE",
                    "source chroma plane size does not match its format",
                )
            return [[(index, 1, 1)] for index in range(dst_length)]

        if src_sub == 1 and dst_sub == 2:
            result = []
            for index in range(dst_length):
                first = 2 * index
                if siting == "left":
                    result.append([(first, 1, 1)])
                else:
                    second = min(first + 1, src_length - 1)
                    result.append([(first, 1, 2), (second, 1, 2)])
            return result

        if src_sub == 2 and dst_sub == 1:
            result = []
            if siting == "left":
                for index in range(dst_length):
                    source_index = min(index // 2, src_length - 1)
                    result.append([(source_index, 1, 1)])
                return result

            for index in range(dst_length):
                position = 2 * index - 1
                limit = 4 * (src_length - 1)
                if position < 0:
                    result.append([(0, 1, 1)])
                elif position >= limit:
                    result.append([(src_length - 1, 1, 1)])
                else:
                    source_index = position // 4
                    fraction = position % 4
                    result.append(
                        [
                            (source_index, 4 - fraction, 4),
                            (
                                min(source_index + 1, src_length - 1),
                                fraction,
                                4,
                            ),
                        ]
                    )
            return result

        raise ChromaSitingError(
            "CS_INVALID_CONFIG", "unsupported chroma resampling ratio"
        )

    @staticmethod
    def _round_half_up(numerator, denominator):
        return (numerator + denominator // 2) // denominator

    @classmethod
    def _validate_snapshot(cls, state):
        invalid = ChromaSitingError(
            "CS_SNAPSHOT_INVALID", "snapshot structure is invalid"
        )
        if not isinstance(state, dict):
            raise invalid
        if set(state) != _SNAPSHOT_KEYS:
            raise invalid

        src_format = state["src_format"]
        dst_format = state["dst_format"]
        siting = state["siting"]
        bit_depth = state["bit_depth"]
        counters = state["counters"]

        if not isinstance(counters, dict) or set(counters) != set(_COUNTER_NAMES):
            raise invalid
        normalized_counters = {}
        for name in _COUNTER_NAMES:
            value = counters[name]
            if (
                not isinstance(value, int)
                or isinstance(value, bool)
                or value < 0
            ):
                raise invalid
            normalized_counters[name] = value

        unconfigured = (
            src_format == "" and dst_format == "" and siting == ""
        )
        if unconfigured:
            if (
                not isinstance(bit_depth, int)
                or isinstance(bit_depth, bool)
                or bit_depth not in BIT_DEPTHS
            ):
                raise invalid
            config = ("", "", "", bit_depth)
        else:
            try:
                config = cls._validate_config(
                    src_format, dst_format, siting, bit_depth
                )
            except ChromaSitingError as exc:
                raise invalid from exc
        return config, normalized_counters
