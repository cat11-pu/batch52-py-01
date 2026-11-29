"""LDAP filter construction and audit: RFC 4515 escaping, DN escaping kept separate, size budgets."""

from __future__ import annotations

import copy
import hashlib
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

FILTER_ESCAPES = {
    "\\": "\\5c",
    "*": "\\2a",
    "(": "\\28",
    ")": "\\29",
    "\x00": "\\00",
}

# RFC 4514 distinguished-value escaping.  Intentionally a separate rule set
# from filter escaping: the two entry points must never call each other.
DN_ESCAPES = {
    "\\": "\\5c",
    "#": "\\23",
    '"': "\\22",
    "+": "\\2b",
    ",": "\\2c",
    ";": "\\3b",
    "<": "\\3c",
    "=": "\\3d",
    ">": "\\3e",
}

SLOT_PATTERN = re.compile(r"\{([^{}]*)\}")

CODE_ORDER = (
    "LDAP_EMPTY_FILTER",
    "LDAP_MALFORMED",
    "LDAP_UNBALANCED_PARENS",
    "LDAP_DEPTH_EXCEEDED",
    "LDAP_ITEMS_EXCEEDED",
)

FINGERPRINT_LENGTH = 16


class LdapFilterError(ValueError):
    """Raised when a filter cannot be built or audited."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class AuditResult:
    ok: bool
    depth: int
    items: int
    codes: tuple


@dataclass(frozen=True)
class AuditEntry:
    fingerprint: str
    code: str
    expression: str
    count: int


class LdapFilterAuditor:
    """Escape user input for LDAP filters and audit hand-built filter expressions."""

    def __init__(self, *, max_depth: int = 8, max_items: int = 16,
                 max_entries: int = 512, clock=None) -> None:
        self.max_depth = max_depth
        self.max_items = max_items
        self.max_entries = max_entries
        self._clock = clock
        self._lock = threading.Lock()
        self._counts = {
            "audits": 0,
            "built": 0,
            "escaped": 0,
            "suppressed": 0,
        }
        self._entries: list[AuditEntry] = []
        self._index: dict[tuple[str, str], int] = {}

    def escape_filter_value(self, value: str) -> str:
        if not isinstance(value, str):
            raise LdapFilterError("LDAP_MALFORMED", "filter value must be a string")
        pieces = []
        escaped = False
        for char in value:
            replacement = FILTER_ESCAPES.get(char)
            if replacement is None:
                pieces.append(char)
            else:
                pieces.append(replacement)
                escaped = True
        if escaped:
            with self._lock:
                self._counts["escaped"] += 1
        return "".join(pieces)

    def escape_dn_value(self, value: str) -> str:
        if not isinstance(value, str):
            raise LdapFilterError("LDAP_MALFORMED", "dn value must be a string")
        pieces = []
        last_index = len(value) - 1
        escaped = False
        for index, char in enumerate(value):
            replacement = DN_ESCAPES.get(char)
            if replacement is not None:
                pieces.append(replacement)
                escaped = True
            elif char == " " and (index == 0 or index == last_index):
                pieces.append("\\20")
                escaped = True
            else:
                pieces.append(char)
        if escaped:
            with self._lock:
                self._counts["escaped"] += 1
        return "".join(pieces)

    def build_filter(self, template: str, values: dict) -> str:
        if not isinstance(template, str):
            raise LdapFilterError("LDAP_MALFORMED", "template must be a string")

        def replace(match: re.Match) -> str:
            slot = match.group(1)
            if slot not in values:
                raise LdapFilterError("LDAP_MISSING_VALUE", slot)
            return self.escape_filter_value(values[slot])

        expression = SLOT_PATTERN.sub(replace, template)
        codes = self._evaluate(expression)
        if codes:
            code = codes[0]
            raise LdapFilterError(
                code,
                {"expression": expression, "codes": list(codes)},
            )
        with self._lock:
            self._counts["built"] += 1
        return expression

    def audit_expression(self, text: str) -> AuditResult:
        depth, items, structural = self._scan(text)
        codes = list(structural)
        if depth > self.max_depth:
            codes.append("LDAP_DEPTH_EXCEEDED")
        if items > self.max_items:
            codes.append("LDAP_ITEMS_EXCEEDED")
        result = AuditResult(
            ok=not codes,
            depth=depth,
            items=items,
            codes=tuple(codes),
        )
        with self._lock:
            self._counts["audits"] += 1
            if codes:
                self._record_failure(text, codes)
        return result

    def filter_fingerprint(self, expression: str) -> str:
        digest = hashlib.sha256(expression.encode("utf-8")).hexdigest()
        return digest[:FINGERPRINT_LENGTH]

    def depth_of(self, text: str) -> int:
        depth, _, _ = self._scan(text)
        return depth

    def item_count(self, text: str) -> int:
        _, items, _ = self._scan(text)
        return items

    def violations(self) -> list[AuditEntry]:
        with self._lock:
            return sorted(
                copy.deepcopy(self._entries),
                key=lambda entry: (entry.fingerprint, entry.code),
            )

    def audit_batch(self, expressions) -> list:
        expressions = list(expressions)
        with ThreadPoolExecutor(max_workers=min(8, max(1, len(expressions)))) as pool:
            return list(pool.map(self.audit_expression, expressions))

    def stats(self) -> dict:
        with self._lock:
            return {
                "audits": self._counts["audits"],
                "built": self._counts["built"],
                "escaped": self._counts["escaped"],
                "violations": len(self._entries),
                "suppressed": self._counts["suppressed"],
            }

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "counts": copy.deepcopy(self._counts),
                "entries": copy.deepcopy(self._entries),
            }

    def restore(self, state: dict) -> None:
        counts = copy.deepcopy(state["counts"])
        entries = copy.deepcopy(state["entries"])
        restored_counts = {
            "audits": int(counts.get("audits", 0)),
            "built": int(counts.get("built", 0)),
            "escaped": int(counts.get("escaped", 0)),
            "suppressed": int(counts.get("suppressed", 0)),
        }
        restored_entries = list(entries)
        restored_index = {
            (entry.fingerprint, entry.code): index
            for index, entry in enumerate(restored_entries)
        }
        with self._lock:
            self._counts = restored_counts
            self._entries = restored_entries
            self._index = restored_index

    def _evaluate(self, text: str) -> list:
        depth, items, structural = self._scan(text)
        codes = list(structural)
        if depth > self.max_depth:
            codes.append("LDAP_DEPTH_EXCEEDED")
        if items > self.max_items:
            codes.append("LDAP_ITEMS_EXCEEDED")
        return codes

    @staticmethod
    def _scan(text: str) -> tuple[int, int, tuple]:
        """Single-pass parse: depth, top-level item count and structural codes."""
        if text == "":
            return 0, 0, ("LDAP_EMPTY_FILTER",)

        depth = 0
        max_depth = 0
        top_items = 0
        root_groups = 0
        outside_content = False
        balanced = True

        for char in text:
            if char == "(":
                if depth == 0:
                    root_groups += 1
                elif depth == 1 and root_groups == 1:
                    top_items += 1
                depth += 1
                if depth > max_depth:
                    max_depth = depth
            elif char == ")":
                if depth == 0:
                    balanced = False
                    continue
                depth -= 1
            elif depth == 0:
                outside_content = True

        if depth != 0:
            balanced = False

        malformed = root_groups != 1 or outside_content
        codes = []
        if malformed:
            codes.append("LDAP_MALFORMED")
        if not balanced:
            codes.append("LDAP_UNBALANCED_PARENS")
        ordered = [code for code in CODE_ORDER if code in codes]
        return max_depth, top_items, tuple(ordered)

    def _record_failure(self, text: str, codes: tuple) -> None:
        fingerprint = self.filter_fingerprint(text)
        for code in codes:
            key = (fingerprint, code)
            position = self._index.get(key)
            if position is None:
                entry = AuditEntry(
                    fingerprint=fingerprint,
                    code=code,
                    expression=text,
                    count=1,
                )
                self._entries.append(entry)
                self._index[key] = len(self._entries) - 1
                if len(self._entries) > self.max_entries:
                    evicted = self._entries.pop(0)
                    self._index.pop((evicted.fingerprint, evicted.code), None)
                    self._index = {
                        (item.fingerprint, item.code): index
                        for index, item in enumerate(self._entries)
                    }
            else:
                existing = self._entries[position]
                self._entries[position] = AuditEntry(
                    fingerprint=existing.fingerprint,
                    code=existing.code,
                    expression=existing.expression,
                    count=existing.count + 1,
                )
                self._counts["suppressed"] += 1
