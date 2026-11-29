"""DANE TLSA verification guard: DNSSEC-gated records, usage/selector semantics, rotation."""

from __future__ import annotations

import copy
import hashlib
import re
import threading
from dataclasses import dataclass

USAGE_PKIX_TA = 0
USAGE_PKIX_EE = 1
USAGE_DANE_TA = 2
USAGE_DANE_EE = 3

SELECTOR_FULL_CERT = 0
SELECTOR_SPKI = 1

MATCHING_EXACT = 0
MATCHING_SHA256 = 1
MATCHING_SHA512 = 2

DNSSEC_SECURE = "secure"
DNSSEC_INSECURE = "insecure"
DNSSEC_BOGUS = "bogus"

STATUS_MATCHED = "matched"
STATUS_REJECTED = "rejected"
STATUS_FALLBACK = "fallback"

SNAPSHOT_VERSION = 1

_RECORD_FIELD_HEX = re.compile(r"[0-9a-fA-F]+")
_RECORD_FIELD_INT = re.compile(r"[0-9]+")
_STAT_KEYS = ("verifications", "matched", "rejected", "fallback", "bogus")
_STAT_KEY_SET = frozenset(_STAT_KEYS)


class DaneError(ValueError):
    """Raised when a TLSA record or a verification request is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class TlsaRecord:
    usage: int
    selector: int
    matching: int
    data: str


@dataclass(frozen=True)
class DaneResult:
    status: str
    host: str
    port: int
    matched_index: int
    reason: str
    fallback_pkix: bool
    matched_data: str


def parse_record(text: str) -> TlsaRecord:
    """Parse a TLSA record from '<usage> <selector> <matching> <hex>' text."""
    if not isinstance(text, str):
        raise DaneError("DANE_RECORD_INVALID", "record text must be a string")

    fields = text.split()
    if len(fields) != 4:
        raise DaneError("DANE_RECORD_INVALID", "record must contain four fields")

    usage_text, selector_text, matching_text, data_text = fields
    if not (_RECORD_FIELD_INT.fullmatch(usage_text)
            and _RECORD_FIELD_INT.fullmatch(selector_text)
            and _RECORD_FIELD_INT.fullmatch(matching_text)):
        raise DaneError("DANE_RECORD_INVALID", "record fields must be decimal integers")

    if (not _RECORD_FIELD_HEX.fullmatch(data_text)
            or len(data_text) % 2 != 0):
        raise DaneError("DANE_RECORD_INVALID", "record data must be whole hexadecimal bytes")

    record = TlsaRecord(
        usage=int(usage_text),
        selector=int(selector_text),
        matching=int(matching_text),
        data=data_text.lower(),
    )
    return validate_record(record)


def validate_record(record: TlsaRecord) -> TlsaRecord:
    """Return a normalized record or raise DaneError when field values are invalid."""
    try:
        usage = record.usage
        selector = record.selector
        matching = record.matching
        data = record.data
    except AttributeError as exc:
        raise DaneError("DANE_RECORD_INVALID", "record is missing required fields") from exc

    if not _valid_int(usage) or not 0 <= usage <= 3:
        raise DaneError("DANE_RECORD_INVALID", "usage must be between 0 and 3")
    if not _valid_int(selector) or selector not in (SELECTOR_FULL_CERT, SELECTOR_SPKI):
        raise DaneError("DANE_RECORD_INVALID", "selector must be 0 or 1")
    if not _valid_int(matching) or matching not in (
            MATCHING_EXACT, MATCHING_SHA256, MATCHING_SHA512):
        raise DaneError("DANE_RECORD_INVALID", "matching must be between 0 and 2")
    if not isinstance(data, str) or not data:
        raise DaneError("DANE_RECORD_INVALID", "record data must be non-empty hexadecimal")
    if not _RECORD_FIELD_HEX.fullmatch(data) or len(data) % 2 != 0:
        raise DaneError("DANE_RECORD_INVALID", "record data must be whole hexadecimal bytes")

    return TlsaRecord(
        usage=int(usage),
        selector=int(selector),
        matching=int(matching),
        data=data.lower(),
    )


def _valid_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _normalize_host(host: str) -> str:
    if not isinstance(host, str):
        raise DaneError("DANE_QUERY_INVALID", "host must be a non-empty string")
    normalized = host.strip().lower()
    if not normalized:
        raise DaneError("DANE_QUERY_INVALID", "host must be a non-empty string")
    return normalized


def _normalize_port(port: int) -> int:
    if not _valid_int(port) or not 1 <= port <= 65535:
        raise DaneError("DANE_QUERY_INVALID", "port must be an integer between 1 and 65535")
    return port


def _normalize_transport(transport: str) -> str:
    if transport not in ("tcp", "udp"):
        raise DaneError("DANE_QUERY_INVALID", "transport must be 'tcp' or 'udp'")
    return transport


def _pin_key(host: str, port: int) -> str:
    return f"{host}:{port}"


def _record_sequence(records: object) -> tuple:
    if records is None:
        return ()
    if isinstance(records, TlsaRecord):
        return (records,)
    return tuple(records)


def _chain_sequence(chain: object) -> tuple:
    if chain is None:
        return ()
    if isinstance(chain, (bytes, bytearray, memoryview)):
        return (chain,)
    return tuple(chain)


def _lookup_key(host: object, port: object) -> str | None:
    if not isinstance(host, str) or not _valid_int(port):
        return None
    normalized = host.strip().lower()
    if not normalized or not 1 <= port <= 65535:
        return None
    return _pin_key(normalized, port)


def _bytes_value(value: object) -> bytes | None:
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value)
    return None


def _certificate_der(certificate: object) -> bytes | None:
    """Best-effort extraction of DER bytes from a certificate-like object."""
    if isinstance(certificate, dict):
        for key in ("cert", "certificate", "cert_bytes", "certificate_bytes", "der", "data"):
            if key in certificate:
                value = _certificate_der(certificate[key])
                if value is not None:
                    return value
        return None

    if isinstance(certificate, (tuple, list)):
        if certificate:
            return _certificate_der(certificate[0])
        return None

    direct = _bytes_value(certificate)
    if direct is not None:
        return direct

    for attr in ("cert_bytes", "certificate_bytes", "der", "cert", "certificate", "data"):
        try:
            value = getattr(certificate, attr)
        except (AttributeError, TypeError):
            continue
        if callable(value):
            try:
                value = value()
            except Exception:
                continue
        extracted = _certificate_der(value)
        if extracted is not None:
            return extracted

    public_bytes = getattr(certificate, "public_bytes", None)
    if callable(public_bytes):
        try:
            from cryptography.hazmat.primitives.serialization import Encoding
            value = public_bytes(Encoding.DER)
        except Exception:
            value = None
        return _bytes_value(value)

    return None


def _public_key_info(certificate: object) -> bytes | None:
    """Best-effort extraction of SubjectPublicKeyInfo bytes from a certificate."""
    if isinstance(certificate, dict):
        for key in ("spki", "spki_bytes", "subject_public_key_info", "public_key_bytes"):
            if key in certificate:
                value = _bytes_value(certificate[key])
                if value is not None:
                    return value
        for key in ("cert", "certificate", "cert_bytes", "certificate_bytes", "der", "data"):
            if key in certificate:
                value = _public_key_info(certificate[key])
                if value is not None:
                    return value
        return None

    if isinstance(certificate, (tuple, list)):
        if len(certificate) > 1:
            value = _bytes_value(certificate[1])
            if value is not None:
                return value
        if certificate:
            return _public_key_info(certificate[0])
        return None

    direct = _bytes_value(certificate)
    if direct is not None:
        return _spki_from_der(direct)

    for attr in ("spki", "spki_bytes", "subject_public_key_info", "public_key_bytes"):
        try:
            value = getattr(certificate, attr)
        except (AttributeError, TypeError):
            continue
        if callable(value):
            try:
                value = value()
            except Exception:
                continue
        extracted = _bytes_value(value)
        if extracted is not None:
            return extracted

    public_key = getattr(certificate, "public_key", None)
    if callable(public_key):
        try:
            key = public_key()
            from cryptography.hazmat.primitives.serialization import (
                Encoding,
                PublicFormat,
            )
            value = key.public_bytes(
                Encoding.DER,
                PublicFormat.SubjectPublicKeyInfo,
            )
        except Exception:
            value = None
        return _bytes_value(value)

    certificate_der = _certificate_der(certificate)
    if certificate_der is None:
        return None
    return _spki_from_der(certificate_der)


def _spki_from_der(certificate_bytes: bytes) -> bytes | None:
    """Return the SPKI when the input is a parseable X.509 certificate."""
    try:
        from cryptography import x509
        from cryptography.hazmat.primitives.serialization import (
            Encoding,
            PublicFormat,
        )
    except Exception:
        return None

    try:
        certificate = x509.load_der_x509_certificate(certificate_bytes)
    except Exception:
        try:
            certificate = x509.load_pem_x509_certificate(certificate_bytes)
        except Exception:
            return None

    try:
        return certificate.public_key().public_bytes(
            Encoding.DER,
            PublicFormat.SubjectPublicKeyInfo,
        )
    except Exception:
        return None


def _record_material(chain_item: object, selector: int) -> bytes | None:
    if selector == SELECTOR_FULL_CERT:
        return _certificate_der(chain_item)
    if selector == SELECTOR_SPKI:
        spki = _public_key_info(chain_item)
        if spki is not None:
            return spki
        # Callers may supply the SPKI directly rather than a whole certificate.
        return _bytes_value(chain_item)
    return None


def _record_matches_material(record: TlsaRecord, material: bytes) -> bool:
    if record.matching == MATCHING_EXACT:
        try:
            expected = bytes.fromhex(record.data)
        except ValueError:
            return False
        return material == expected
    if record.matching == MATCHING_SHA256:
        return hashlib.sha256(material).hexdigest() == record.data
    if record.matching == MATCHING_SHA512:
        return hashlib.sha512(material).hexdigest() == record.data
    return False


class DaneTlsaGuard:
    """Verify peer certificates against TLSA records published under DNSSEC."""

    def __init__(self, *, max_pins: int = 128) -> None:
        if not _valid_int(max_pins) or max_pins < 0:
            raise ValueError("max_pins must be a non-negative integer")
        self.max_pins = max_pins
        self._lock = threading.RLock()
        self._pins: dict[str, str] = {}
        self._stats: dict[str, int] = {key: 0 for key in _STAT_KEYS}

    def query_name(self, host: str, port: int, transport: str = "tcp") -> str:
        normalized_host = _normalize_host(host)
        normalized_port = _normalize_port(port)
        normalized_transport = _normalize_transport(transport)
        return f"_{normalized_port}._{normalized_transport}.{normalized_host}"

    def verify(self, *, host: str, port: int, transport: str = "tcp",
               records=(), chain=(), dnssec_status: str = DNSSEC_SECURE) -> DaneResult:
        normalized_host = _normalize_host(host)
        normalized_port = _normalize_port(port)
        _normalize_transport(transport)

        record_items = _record_sequence(records)
        chain_items = _chain_sequence(chain)

        with self._lock:
            self._stats["verifications"] += 1

            if dnssec_status == DNSSEC_BOGUS:
                self._stats["rejected"] += 1
                self._stats["bogus"] += 1
                return DaneResult(
                    status=STATUS_REJECTED,
                    host=normalized_host,
                    port=normalized_port,
                    matched_index=-1,
                    reason="dnssec_bogus",
                    fallback_pkix=False,
                    matched_data="",
                )

            # Records are only trustworthy when the DNSSEC validation chain is
            # secure.  Anything else is treated exactly like an empty RRset.
            if dnssec_status != DNSSEC_SECURE or not record_items:
                self._stats["fallback"] += 1
                return DaneResult(
                    status=STATUS_FALLBACK,
                    host=normalized_host,
                    port=normalized_port,
                    matched_index=-1,
                    reason="no_tlsa",
                    fallback_pkix=True,
                    matched_data="",
                )

            validated_records = [validate_record(record) for record in record_items]
            for index, record in enumerate(validated_records):
                if self._match_validated(record, chain_items):
                    self._remember_pin(normalized_host, normalized_port, record.data)
                    self._stats["matched"] += 1
                    return DaneResult(
                        status=STATUS_MATCHED,
                        host=normalized_host,
                        port=normalized_port,
                        matched_index=index,
                        reason="",
                        fallback_pkix=False,
                        matched_data=record.data,
                    )

            self._stats["rejected"] += 1
            return DaneResult(
                status=STATUS_REJECTED,
                host=normalized_host,
                port=normalized_port,
                matched_index=-1,
                reason="no_match",
                fallback_pkix=False,
                matched_data="",
            )

    def match_record(self, record: TlsaRecord, chain) -> bool:
        validated = validate_record(record)
        chain_items = _chain_sequence(chain)
        return self._match_validated(validated, chain_items)

    def pinned(self, host: str, port: int) -> str | None:
        key = _lookup_key(host, port)
        if key is None:
            return None
        with self._lock:
            return self._pins.get(key)

    def clear_pin(self, host: str, port: int) -> bool:
        key = _lookup_key(host, port)
        if key is None:
            return False
        with self._lock:
            return self._pins.pop(key, None) is not None

    def pin_count(self) -> int:
        with self._lock:
            return len(self._pins)

    def stats(self) -> dict:
        with self._lock:
            return dict(self._stats)

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "version": SNAPSHOT_VERSION,
                "pins": copy.deepcopy(self._pins),
                "stats": copy.deepcopy(self._stats),
            }

    def restore(self, state: dict) -> None:
        if not isinstance(state, dict):
            raise DaneError("DANE_SNAPSHOT_INVALID", "snapshot must be a dictionary")
        if set(state) != {"version", "pins", "stats"}:
            raise DaneError("DANE_SNAPSHOT_INVALID", "snapshot must contain version, pins, stats")
        if not _valid_int(state["version"]) or state["version"] != SNAPSHOT_VERSION:
            raise DaneError("DANE_SNAPSHOT_INVALID", "unsupported snapshot version")

        pins_state = state["pins"]
        stats_state = state["stats"]
        if not isinstance(pins_state, dict):
            raise DaneError("DANE_SNAPSHOT_INVALID", "pins must be a dictionary")
        if not isinstance(stats_state, dict):
            raise DaneError("DANE_SNAPSHOT_INVALID", "stats must be a dictionary")

        pins: dict[str, str] = {}
        try:
            for key, value in pins_state.items():
                normalized_key = _restore_pin_key(key)
                if not isinstance(value, str) or not _is_hex_bytes(value):
                    raise DaneError(
                        "DANE_SNAPSHOT_INVALID",
                        "pin values must be non-empty hexadecimal data",
                    )
                normalized_value = value.lower()
                existing = pins.get(normalized_key)
                if existing is not None and existing != normalized_value:
                    raise DaneError(
                        "DANE_SNAPSHOT_INVALID",
                        "duplicate pin key after normalization",
                    )
                pins[normalized_key] = normalized_value
        except DaneError:
            raise
        except Exception as exc:
            raise DaneError("DANE_SNAPSHOT_INVALID", "invalid pins mapping") from exc

        if set(stats_state) != _STAT_KEY_SET:
            raise DaneError("DANE_SNAPSHOT_INVALID", "stats must contain the five counters")
        stats: dict[str, int] = {}
        for key in _STAT_KEYS:
            value = stats_state[key]
            if not _valid_int(value) or value < 0:
                raise DaneError(
                    "DANE_SNAPSHOT_INVALID",
                    "stats counters must be non-negative integers",
                )
            stats[key] = value

        if len(pins) > self.max_pins:
            keep = list(pins.items())[-self.max_pins:] if self.max_pins else []
            pins = dict(keep)

        with self._lock:
            self._pins = copy.deepcopy(pins)
            self._stats = copy.deepcopy(stats)

    def _match_validated(self, record: TlsaRecord, chain_items: tuple) -> bool:
        if not chain_items:
            return False
        if record.usage in (USAGE_PKIX_TA, USAGE_PKIX_EE):
            candidates = chain_items[1:]
        else:
            candidates = chain_items[:1]

        for chain_item in candidates:
            material = _record_material(chain_item, record.selector)
            if material is None:
                continue
            if _record_matches_material(record, material):
                return True
        return False

    def _remember_pin(self, host: str, port: int, data: str) -> None:
        key = _pin_key(host, port)
        if key in self._pins:
            return
        self._pins[key] = data
        while len(self._pins) > self.max_pins:
            oldest = next(iter(self._pins))
            del self._pins[oldest]


def _is_hex_bytes(value: str) -> bool:
    return (isinstance(value, str)
            and bool(value)
            and _RECORD_FIELD_HEX.fullmatch(value) is not None
            and len(value) % 2 == 0)


def _restore_pin_key(key: object) -> str:
    if not isinstance(key, str) or not key:
        raise DaneError("DANE_SNAPSHOT_INVALID", "pin keys must be non-empty strings")
    host, separator, port_text = key.rpartition(":")
    if not separator or not host.strip() or not port_text.isdigit():
        raise DaneError("DANE_SNAPSHOT_INVALID", "pin keys must have the form host:port")
    port = int(port_text)
    if not 1 <= port <= 65535:
        raise DaneError("DANE_SNAPSHOT_INVALID", "pin port must be between 1 and 65535")
    return _pin_key(host.strip().lower(), port)
