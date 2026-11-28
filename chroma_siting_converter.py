"""Chroma siting converter: subsampling phase, odd sizes and rounding."""

from __future__ import annotations

import threading

FORMAT_SUBSAMPLING = {"4:4:4": (1, 1), "4:2:2": (2, 1), "4:2:0": (2, 2)}
SITING_PHASE = {"left": 0.0, "center": 0.5}
BIT_DEPTHS = (8, 10, 12)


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
        self._counters = {"frames": 0, "input_samples": 0, "output_samples": 0}

    def configure(self, src_format, dst_format, siting, bit_depth=8):
        """Install the source and target formats, the siting and the depth."""
        raise NotImplementedError

    def convert(self, planes):
        """Convert one frame of planes and return a new plane dictionary."""
        raise NotImplementedError

    def chroma_shape(self, width, height, fmt=None):
        """Return the chroma plane size for one format and frame size."""
        raise NotImplementedError

    def output_shape(self, width, height):
        """Return the y, u and v plane sizes produced by convert()."""
        raise NotImplementedError

    def phase_offsets(self):
        """Return the horizontal and vertical chroma phase in luma samples."""
        raise NotImplementedError

    def is_identity(self):
        """Report whether source and target formats are the same."""
        raise NotImplementedError

    def value_limits(self):
        """Return the inclusive sample range for the configured bit depth."""
        raise NotImplementedError

    def reset(self):
        """Zero the frame and sample counters, keeping the configuration."""
        raise NotImplementedError

    def stats(self):
        """Return the frame, input sample and output sample counters."""
        raise NotImplementedError

    def snapshot(self):
        """Return a detached snapshot of formats, siting, depth and counters."""
        raise NotImplementedError

    def restore(self, state):
        """Rebuild the converter from a snapshot produced by snapshot()."""
        raise NotImplementedError
