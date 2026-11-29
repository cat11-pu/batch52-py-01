"""Decode obfuscated web shell samples and classify dangerous capabilities."""

from __future__ import annotations

import base64
import binascii
import copy
import gzip
import hashlib
import re
import threading
import zlib
from dataclasses import dataclass


class WebShellError(ValueError):
    """Raised when a classification request is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class DecodeChain:
    steps: tuple[str, ...]
    plaintext: str
    truncated: bool
    reason: str


@dataclass(frozen=True)
class PlaintextScore:
    hits: tuple[str, ...]
    categories: tuple[str, ...]
    score: int


@dataclass(frozen=True)
class Classification:
    sha: str
    steps: tuple[str, ...]
    hits: tuple[str, ...]
    score: int
    verdict: str
    cached: bool


_BUDGET_KEYS = ("max_layers", "max_bytes")
_STATS_KEYS = ("scans", "cache_hits", "layers", "truncated", "restores")

_BASE64_RE = re.compile(r"[A-Za-z0-9+/]*={0,2}\Z")
_HEX_RE = re.compile(r"[0-9A-Fa-f]*\Z")

_FUNCTION_WEIGHTS = {
    "exec": (
        3,
        ("eval", "assert", "system", "shell_exec", "passthru", "popen"),
    ),
    "write": (
        2,
        ("file_put_contents", "fwrite", "fopen", "move_uploaded_file"),
    ),
    "net": (
        1,
        ("fsockopen", "curl_exec", "file_get_contents", "socket"),
    ),
}

_FUNCTION_PATTERNS = tuple(
    (
        category,
        weight,
        tuple(
            (name, re.compile(r"(?<![A-Za-z0-9_])" + re.escape(name) +
                             r"(?![A-Za-z0-9_])", re.IGNORECASE))
            for name in names
        ),
    )
    for category, (weight, names) in _FUNCTION_WEIGHTS.items()
)

_INVALID = object()
_OVER_BUDGET = object()


def _as_bytes(blob: object) -> bytes:
    if isinstance(blob, bytes):
        return blob
    if isinstance(blob, (bytearray, memoryview)):
        return bytes(blob)
    raise WebShellError("SAMPLE_INVALID", type(blob).__name__)


def _printable_text(data: bytes) -> str | None:
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if not text:
        return text
    printable = sum(
        1 for char in text
        if char.isprintable() or char in "\r\n\t\f\v"
    )
    if printable * 10 < len(text) * 9:
        return None
    return text


def _compression_kind(data: bytes) -> str:
    if data.startswith(b"\x1f\x8b"):
        return "gzip"
    if len(data) >= 2:
        cmf, flg = data[0], data[1]
        if (cmf & 0x0F) == 8 and (cmf >> 4) <= 7 and (cmf * 256 + flg) % 31 == 0:
            return "zlib"
    return ""


def _decompress(data: bytes, kind: str) -> bytes:
    if kind == "gzip":
        return gzip.decompress(data)
    return zlib.decompress(data)


def _prepare_layer(raw: bytes, max_bytes: int):
    current = raw
    compressed = False
    for _ in range(16):
        kind = _compression_kind(current)
        if not kind:
            break
        compressed = True
        try:
            current = _decompress(current, kind)
        except (OSError, EOFError, zlib.error):
            return _INVALID
        if len(current) > max_bytes:
            return _OVER_BUDGET
    else:
        return _INVALID

    if compressed:
        if _printable_text(current) is None:
            return _INVALID
        if len(current) > max_bytes:
            return _OVER_BUDGET
        return current

    if _printable_text(raw) is None:
        return _INVALID
    if len(raw) > max_bytes:
        return _OVER_BUDGET
    return raw


def _try_base64(data: bytes, max_bytes: int):
    if not data:
        return None
    try:
        source = data.decode("ascii")
    except UnicodeDecodeError:
        return None
    if len(source) % 4 != 0 or _BASE64_RE.fullmatch(source) is None:
        return None
    try:
        raw = base64.b64decode(source, validate=True)
    except (binascii.Error, ValueError):
        return None
    result = _prepare_layer(raw, max_bytes)
    if result is _INVALID:
        return None
    return result


def _try_hex(data: bytes, max_bytes: int):
    if not data:
        return None
    try:
        source = data.decode("ascii")
    except UnicodeDecodeError:
        return None
    if len(source) % 2 != 0 or _HEX_RE.fullmatch(source) is None:
        return None
    try:
        raw = bytes.fromhex(source)
    except ValueError:
        return None
    result = _prepare_layer(raw, max_bytes)
    if result is _INVALID:
        return None
    return result


def _next_decode(data: bytes, max_bytes: int):
    for name, decoder in (("base64", _try_base64), ("hex", _try_hex)):
        result = decoder(data, max_bytes)
        if result is None:
            continue
        if result is _OVER_BUDGET:
            return name, _OVER_BUDGET
        return name, result
    return None


class WebShellClassifier:
    """Iteratively decode dropped samples and score dangerous function usage."""

    def __init__(self, *, max_layers: int = 3, max_layer_bytes: int = 65536) -> None:
        self.max_layers = max_layers
        self.max_layer_bytes = max_layer_bytes
        self._lock = threading.RLock()
        self._cache: dict[str, Classification] = {}
        self._stats = {
            "scans": 0,
            "cache_hits": 0,
            "layers": 0,
            "truncated": 0,
            "restores": 0,
        }

    def decode_chain(self, blob) -> DecodeChain:
        return self.iter_decode(
            blob,
            {"max_layers": self.max_layers, "max_bytes": self.max_layer_bytes},
        )

    def iter_decode(self, blob, budget: dict) -> DecodeChain:
        if not isinstance(budget, dict):
            raise WebShellError("BUDGET_INVALID", budget)
        if any(key not in budget for key in _BUDGET_KEYS):
            raise WebShellError("BUDGET_INVALID", budget)
        for key in _BUDGET_KEYS:
            value = budget[key]
            if type(value) is not int or value < 0:
                raise WebShellError("BUDGET_INVALID", budget)

        max_layers = budget["max_layers"]
        max_bytes = budget["max_bytes"]
        current = _as_bytes(blob)
        steps: list[str] = []
        truncated = False
        reason = ""

        if _compression_kind(current):
            try:
                expanded = _decompress(current, _compression_kind(current))
            except (OSError, EOFError, zlib.error):
                expanded = None
            if expanded is not None:
                if len(expanded) > max_bytes:
                    truncated = True
                    reason = "MAX_BYTES"
                else:
                    current = expanded

        layers = 0
        while not truncated:
            if _compression_kind(current):
                try:
                    expanded = _decompress(
                        current, _compression_kind(current)
                    )
                except (OSError, EOFError, zlib.error):
                    break
                if len(expanded) > max_bytes:
                    truncated = True
                    reason = "MAX_BYTES"
                    break
                current = expanded
                continue

            decoded = _next_decode(current, max_bytes)
            if decoded is None:
                break

            name, output = decoded
            if layers >= max_layers:
                truncated = True
                reason = "MAX_LAYERS"
                break
            if output is _OVER_BUDGET:
                truncated = True
                reason = "MAX_BYTES"
                break

            current = output
            steps.append(name)
            layers += 1

        plaintext = current.decode("utf-8", errors="replace")
        return DecodeChain(
            steps=tuple(steps),
            plaintext=plaintext,
            truncated=truncated,
            reason=reason,
        )

    def score_plaintext(self, text: str) -> PlaintextScore:
        hits: set[str] = set()
        categories: set[str] = set()
        score = 0
        for category, weight, patterns in _FUNCTION_PATTERNS:
            count = 0
            for name, pattern in patterns:
                if pattern.search(text):
                    hits.add(name)
                    count += 1
            if count:
                categories.add(category)
                score += count * weight
        return PlaintextScore(
            hits=tuple(sorted(hits)),
            categories=tuple(sorted(categories)),
            score=score,
        )

    def classify(self, path: str) -> Classification:
        try:
            with open(path, "rb") as sample:
                blob = sample.read()
        except FileNotFoundError as exc:
            raise WebShellError("SAMPLE_MISSING", path) from exc
        return self.scan_bytes(blob, path)

    def scan_bytes(self, blob, label: str = "") -> Classification:
        data = _as_bytes(blob)
        sha = self.cache_key(data)
        with self._lock:
            cached = self._cache.get(sha)
            if cached is not None:
                self._stats["cache_hits"] += 1
                return Classification(
                    sha=cached.sha,
                    steps=cached.steps,
                    hits=cached.hits,
                    score=cached.score,
                    verdict=cached.verdict,
                    cached=True,
                )

            chain = self.iter_decode(
                data,
                {"max_layers": self.max_layers, "max_bytes": self.max_layer_bytes},
            )
            scored = self.score_plaintext(chain.plaintext)
            categories = set(scored.categories)
            if "exec" in categories and "write" in categories:
                verdict = "malicious"
            elif scored.hits or chain.truncated:
                verdict = "suspicious"
            else:
                verdict = "clean"

            report = Classification(
                sha=sha,
                steps=chain.steps,
                hits=scored.hits,
                score=scored.score,
                verdict=verdict,
                cached=False,
            )
            self._cache[sha] = report
            self._stats["scans"] += 1
            self._stats["layers"] += len(chain.steps)
            if chain.truncated:
                self._stats["truncated"] += 1
            return report

    def cache_key(self, blob) -> str:
        return hashlib.sha256(_as_bytes(blob)).hexdigest()

    def reports(self) -> tuple[Classification, ...]:
        with self._lock:
            return tuple(self._cache[sha] for sha in sorted(self._cache))

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "version": 1,
                "entries": copy.deepcopy(self._cache),
                "stats": copy.deepcopy(self._stats),
            }

    def restore(self, state: dict) -> None:
        if not isinstance(state, dict):
            raise WebShellError("SNAPSHOT_INVALID", state)
        if set(("version", "entries", "stats")) - set(state):
            raise WebShellError("SNAPSHOT_INVALID", state)
        if type(state["version"]) is not int or state["version"] != 1:
            raise WebShellError("SNAPSHOT_INVALID", state)
        if not isinstance(state["entries"], dict) or not isinstance(state["stats"], dict):
            raise WebShellError("SNAPSHOT_INVALID", state)
        if any(key not in state["stats"] for key in _STATS_KEYS):
            raise WebShellError("SNAPSHOT_INVALID", state)
        for key in _STATS_KEYS:
            value = state["stats"][key]
            if type(value) is not int or value < 0:
                raise WebShellError("SNAPSHOT_INVALID", state)

        entries: dict[str, Classification] = {}
        for sha, entry in state["entries"].items():
            if not isinstance(sha, str):
                raise WebShellError("SNAPSHOT_INVALID", state)
            if isinstance(entry, Classification):
                if entry.sha != sha:
                    raise WebShellError("SNAPSHOT_INVALID", state)
                if (not isinstance(entry.steps, tuple)
                        or not isinstance(entry.hits, tuple)
                        or type(entry.score) is not int
                        or not isinstance(entry.verdict, str)
                        or type(entry.cached) is not bool):
                    raise WebShellError("SNAPSHOT_INVALID", state)
                entries[sha] = Classification(
                    sha=entry.sha,
                    steps=tuple(entry.steps),
                    hits=tuple(entry.hits),
                    score=entry.score,
                    verdict=entry.verdict,
                    cached=entry.cached,
                )
                continue
            if not isinstance(entry, dict):
                raise WebShellError("SNAPSHOT_INVALID", state)
            needed = ("sha", "steps", "hits", "score", "verdict", "cached")
            if any(key not in entry for key in needed):
                raise WebShellError("SNAPSHOT_INVALID", state)
            if entry["sha"] != sha:
                raise WebShellError("SNAPSHOT_INVALID", state)
            try:
                steps = tuple(str(item) for item in entry["steps"])
                hits = tuple(str(item) for item in entry["hits"])
            except TypeError as exc:
                raise WebShellError("SNAPSHOT_INVALID", state) from exc
            if (type(entry["score"]) is not int
                    or not isinstance(entry["verdict"], str)
                    or type(entry["cached"]) is not bool):
                raise WebShellError("SNAPSHOT_INVALID", state)
            entries[sha] = Classification(
                sha=entry["sha"],
                steps=steps,
                hits=hits,
                score=entry["score"],
                verdict=entry["verdict"],
                cached=entry["cached"],
            )

        stats = {key: state["stats"][key] for key in _STATS_KEYS}
        with self._lock:
            self._cache = entries
            self._stats = stats
            self._stats["restores"] += 1

    def stats(self) -> dict:
        with self._lock:
            return dict(self._stats)
