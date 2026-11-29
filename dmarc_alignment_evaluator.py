"""DMARC and SPF alignment evaluation for inbound mail."""

from __future__ import annotations

import copy
import hashlib
import ipaddress
import threading
from dataclasses import dataclass


class DmarcError(ValueError):
    """Raised when an evaluation request is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


class _SpfAbort(Exception):
    """Internal signal to stop SPF expansion with a permanent error."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class SpfRecord:
    mechanisms: tuple[str, ...]
    all_qualifier: str
    redirect: str | None


@dataclass(frozen=True)
class SpfResult:
    domain: str
    ip: str
    verdict: str
    matched: str | None
    reason: str


@dataclass(frozen=True)
class AlignmentResult:
    from_domain: str
    auth_domain: str
    mode: str
    verdict: str
    reason: str


@dataclass(frozen=True)
class DmarcRecord:
    policy: str
    subdomain_policy: str | None
    pct: int
    rua: tuple[str, ...]


@dataclass(frozen=True)
class Evaluation:
    from_domain: str
    verdict: str
    reason: str
    spf: SpfResult
    dkim: AlignmentResult | None
    policy: str
    disposition: str
    report_key: str


class DmarcAlignmentEvaluator:
    """Evaluate SPF expansion and DMARC alignment for a message."""

    _QUALIFIER_VERDICTS = {"+": "pass", "-": "fail",
                           "~": "softfail", "?": "neutral"}
    _STATS_KEYS = ("zones", "evaluations", "spf_checks", "dmarc_pass",
                   "dmarc_fail", "dmarc_none", "restores")

    def __init__(self, *, max_lookups: int = 10, max_depth: int = 8) -> None:
        self.max_lookups = max_lookups
        self.max_depth = max_depth
        self._lock = threading.RLock()
        self._zones: dict[str, dict[str, str | None]] = {}
        self._cache: dict[str, dict] = {}
        self._pending: dict[str, dict] = {}
        self._stats = {"evaluations": 0, "spf_checks": 0, "dmarc_pass": 0,
                       "dmarc_fail": 0, "dmarc_none": 0, "restores": 0}

    @staticmethod
    def _normalize_domain(value: object) -> str:
        return str(value or "").strip().lower().rstrip(".")

    @classmethod
    def _org_domain(cls, domain: str) -> str:
        labels = domain.split(".")
        if len(labels) <= 2:
            return domain
        return ".".join(labels[-2:])

    @staticmethod
    def _extract_domain(address: object) -> str:
        text = str(address or "").strip()
        if "@" in text:
            text = text.rsplit("@", 1)[1]
        return DmarcAlignmentEvaluator._normalize_domain(text)

    def publish(self, domain: str, *, spf: str | None = None,
                dmarc: str | None = None) -> None:
        with self._lock:
            name = self._normalize_domain(domain)
            zone = self._zones.setdefault(name, {"spf": None, "dmarc": None})
            if spf is not None:
                zone["spf"] = spf
            if dmarc is not None:
                zone["dmarc"] = dmarc
            self._cache.pop(name, None)

    def record_for(self, domain: str) -> DmarcRecord | None:
        with self._lock:
            zone = self._zones.get(self._normalize_domain(domain))
            raw = zone.get("dmarc") if zone else None
            if not raw:
                return None
            return self._parse_dmarc(raw)

    @staticmethod
    def _parse_dmarc(raw: str) -> DmarcRecord | None:
        parts = [part.strip() for part in str(raw).split(";") if part.strip()]
        if not parts or parts[0].lower() != "v=dmarc1":
            return None
        tags: dict[str, str] = {}
        for part in parts[1:]:
            if "=" in part:
                key, _, value = part.partition("=")
                tags[key.strip().lower()] = value.strip()
        policy = tags.get("p", "none").lower()
        sp = tags.get("sp")
        subdomain_policy = sp.lower() if sp else None
        try:
            pct = int(tags.get("pct", "100"))
        except ValueError:
            pct = 100
        rua = tuple(uri.strip() for uri in tags.get("rua", "").split(",")
                    if uri.strip())
        return DmarcRecord(policy, subdomain_policy, pct, rua)

    def parse_spf(self, record: str) -> SpfRecord:
        tokens = str(record or "").split()
        if not tokens or tokens[0] != "v=spf1":
            raise DmarcError("DMARC_PARSE_ERROR", record)
        mechanisms: list[str] = []
        all_qualifier = "+"
        redirect: str | None = None
        for token in tokens[1:]:
            if token.startswith("redirect="):
                target = token[len("redirect="):]
                if not target:
                    raise DmarcError("DMARC_PARSE_ERROR", record)
                redirect = self._normalize_domain(target)
                continue
            qualifier = "+"
            body = token
            if token[0] in "+-~?":
                qualifier, body = token[0], token[1:]
            if not body:
                raise DmarcError("DMARC_PARSE_ERROR", record)
            if body == "all":
                all_qualifier = qualifier
                continue
            if ":" in body and not body.split(":", 1)[1]:
                raise DmarcError("DMARC_PARSE_ERROR", record)
            mechanisms.append(token)
        return SpfRecord(tuple(mechanisms), all_qualifier, redirect)

    @staticmethod
    def _ip_matches(ip: str, target: str) -> bool:
        try:
            address = ipaddress.ip_address(ip)
            if "/" in target:
                return address in ipaddress.ip_network(target, strict=False)
            return address == ipaddress.ip_address(target)
        except ValueError:
            return False

    def _fetch_spf(self, domain: str, state: dict) -> dict:
        cached = self._cache.get(domain)
        if cached is not None:
            return cached
        state["lookups"] += 1
        if state["lookups"] > self.max_lookups:
            raise _SpfAbort("SPF_LOOKUP_LIMIT")
        zone = self._zones.get(domain)
        raw = zone.get("spf") if zone else None
        if raw is None:
            entry: dict = {"error": "SPF_MISSING"}
        else:
            try:
                parsed = self.parse_spf(raw)
                entry = {"mechanisms": list(parsed.mechanisms),
                         "all_qualifier": parsed.all_qualifier,
                         "redirect": parsed.redirect}
            except DmarcError:
                entry = {"error": "SPF_SYNTAX"}
        self._cache[domain] = entry
        return entry

    def _expand(self, domain: str, ip: str, state: dict,
                depth: int) -> SpfResult:
        if depth > self.max_depth:
            raise _SpfAbort("SPF_DEPTH_EXCEEDED")
        entry = self._fetch_spf(domain, state)
        if "error" in entry:
            return SpfResult(domain, ip, "permerror", None, entry["error"])
        record = SpfRecord(tuple(entry["mechanisms"]),
                           entry["all_qualifier"], entry["redirect"])
        for mechanism in record.mechanisms:
            qualifier = "+"
            body = mechanism
            if mechanism[0] in "+-~?":
                qualifier, body = mechanism[0], mechanism[1:]
            if body.startswith(("ip4:", "ip6:")):
                if self._ip_matches(ip, body[4:]):
                    verdict = self._QUALIFIER_VERDICTS[qualifier]
                    return SpfResult(domain, ip, verdict, mechanism, "")
            elif body.startswith("include:"):
                target = self._normalize_domain(body[len("include:"):])
                sub = self._expand(target, ip, state, depth + 1)
                if sub.verdict == "permerror":
                    return SpfResult(domain, ip, "permerror", None,
                                     "SPF_INCLUDE_ERROR")
                if sub.verdict == "pass":
                    return SpfResult(domain, ip, "pass",
                                     f"include:{target}", "")
        if record.redirect:
            target = record.redirect
            sub = self._expand(target, ip, state, depth + 1)
            matched = f"redirect:{target}" if sub.verdict == "pass" \
                else sub.matched
            return SpfResult(domain, ip, sub.verdict, matched, sub.reason)
        verdict = self._QUALIFIER_VERDICTS[record.all_qualifier]
        return SpfResult(domain, ip, verdict, None, "")

    def expand_spf(self, domain: str, ip: str) -> SpfResult:
        name = self._normalize_domain(domain)
        with self._lock:
            self._stats["spf_checks"] += 1
            state = {"lookups": 0}
            try:
                return self._expand(name, ip, state, 0)
            except _SpfAbort as abort:
                return SpfResult(name, ip, "permerror", None, abort.reason)

    def check_alignment(self, from_domain: str, auth_domain: str,
                        mode: str) -> AlignmentResult:
        if mode not in ("relaxed", "strict"):
            raise DmarcError("DMARC_MODE_INVALID", mode)
        from_name = self._normalize_domain(from_domain)
        auth_name = self._normalize_domain(auth_domain)
        if mode == "strict":
            aligned = from_name == auth_name
        else:
            aligned = (from_name == auth_name or
                       self._org_domain(from_name) ==
                       self._org_domain(auth_name))
        verdict = "pass" if aligned else "fail"
        reason = "" if aligned else "ALIGNMENT_MISMATCH"
        return AlignmentResult(from_name, auth_name, mode, verdict, reason)

    def evaluate(self, message: dict) -> Evaluation:
        with self._lock:
            self._stats["evaluations"] += 1
            from_domain = self._extract_domain(message.get("from"))
            mail_from = message.get("mail_from")
            mail_domain = (self._extract_domain(mail_from)
                           if mail_from else from_domain)
            ip = str(message.get("ip", ""))
            spf_result = self.expand_spf(mail_domain, ip)
            record = self.record_for(from_domain)

            spf_aligned = False
            if spf_result.verdict == "pass":
                spf_aligned = self.check_alignment(
                    from_domain, mail_domain, "relaxed").verdict == "pass"
            dkim_result: AlignmentResult | None = None
            dkim_aligned = False
            for dkim_domain in message.get("dkim_domains") or []:
                result = self.check_alignment(from_domain, dkim_domain,
                                              "relaxed")
                dkim_result = result
                if result.verdict == "pass":
                    dkim_aligned = True
                    break

            if record is None:
                verdict, reason = "none", "DMARC_MISSING"
                policy, disposition = "none", "none"
            elif spf_aligned or dkim_aligned:
                verdict, reason = "pass", ""
                policy, disposition = record.policy, "none"
            else:
                verdict, reason = "fail", "DMARC_FAIL"
                policy = record.policy
                disposition = record.policy
            self._stats[f"dmarc_{verdict}"] += 1

            key = self.report_key(message)
            pct = record.pct if record else 100
            if self._sampled(key, pct):
                self._pending.setdefault(key, {
                    "report_id": key,
                    "from_domain": from_domain,
                    "verdict": verdict,
                    "disposition": disposition,
                })
            return Evaluation(from_domain, verdict, reason, spf_result,
                              dkim_result, policy, disposition, key)

    @staticmethod
    def _sampled(key: str, pct: int) -> bool:
        if pct >= 100:
            return True
        if pct <= 0:
            return False
        digest = int(hashlib.sha256(key.encode("utf-8")).hexdigest(), 16)
        return digest % 100 < pct

    def report_key(self, message: dict) -> str:
        report_id = message.get("report_id")
        if report_id:
            return str(report_id)
        from_domain = self._extract_domain(message.get("from"))
        ip = str(message.get("ip", ""))
        material = f"{from_domain}|{ip}".encode("utf-8")
        return hashlib.sha256(material).hexdigest()[:16]

    def pending_reports(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(sorted(self._pending))

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "version": 1,
                "zones": copy.deepcopy(self._zones),
                "cache": copy.deepcopy(self._cache),
                "pending": copy.deepcopy(
                    [self._pending[key] for key in sorted(self._pending)]),
                "stats": self.stats(),
            }

    def restore(self, state: dict) -> None:
        with self._lock:
            required = {"version", "zones", "cache", "pending", "stats"}
            if not isinstance(state, dict) or not required <= set(state):
                raise DmarcError("DMARC_SNAPSHOT_INVALID", state)
            if state["version"] != 1:
                raise DmarcError("DMARC_SNAPSHOT_INVALID", state)
            zones, cache, pending, stats = (state["zones"], state["cache"],
                                            state["pending"], state["stats"])
            if not (isinstance(zones, dict) and isinstance(cache, dict)
                    and isinstance(pending, list)
                    and isinstance(stats, dict)):
                raise DmarcError("DMARC_SNAPSHOT_INVALID", state)
            if (set(stats) != set(self._STATS_KEYS)
                    or not all(isinstance(stats[key], int)
                               for key in self._STATS_KEYS)):
                raise DmarcError("DMARC_SNAPSHOT_INVALID", state)
            self._zones = copy.deepcopy(zones)
            self._cache = copy.deepcopy(cache)
            self._pending = {}
            for entry in copy.deepcopy(pending):
                if isinstance(entry, dict) and entry.get("report_id"):
                    self._pending[str(entry["report_id"])] = entry
            for key in self._STATS_KEYS:
                if key != "zones":
                    self._stats[key] = stats[key]
            self._stats["restores"] += 1

    def stats(self) -> dict:
        with self._lock:
            return {"zones": len(self._zones), **self._stats}
