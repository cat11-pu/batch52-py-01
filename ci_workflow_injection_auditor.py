"""Audit CI workflow documents for expression injection into command sinks."""

from __future__ import annotations

import copy
import hashlib
import json
import re
import threading
from collections import OrderedDict
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path


class CiAuditError(ValueError):
    """Raised when a workflow document or audit request is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


UNTRUSTED_CONTEXTS = tuple(sorted((
    "github.event.comment.body",
    "github.event.commits[*].author.email",
    "github.event.commits[*].author.name",
    "github.event.commits[*].message",
    "github.event.discussion.body",
    "github.event.discussion.title",
    "github.event.head_commit.author.email",
    "github.event.head_commit.author.name",
    "github.event.head_commit.message",
    "github.event.issue.body",
    "github.event.issue.title",
    "github.event.pages[*].page_name",
    "github.event.pull_request.body",
    "github.event.pull_request.head.label",
    "github.event.pull_request.head.ref",
    "github.event.pull_request.head.repo.default_branch",
    "github.event.pull_request.title",
    "github.event.review.body",
    "github.event.review_comment.body",
    "github.event.workflow_run.head_branch",
    "github.event.workflow_run.head_commit.message",
    "github.head_ref",
)))

_VALID_VERDICTS = ("none", "low", "medium", "high")
_SEVERITY = {"none": 0, "low": 1, "medium": 2, "high": 3}
_VALID_PERMISSION_LEVELS = ("none", "read", "write")
_FULL_PERMISSION_KEY = "*"
_EXPRESSION_RE = re.compile(r"\$\{\{(.*?)\}\}", re.DOTALL)
_BRACKET_KEY_RE = re.compile(
    r"\[\s*(['\"])([A-Za-z_][A-Za-z0-9_-]*)\1\s*\]"
)
_ENV_EXPRESSION_RE = re.compile(
    r"\$\{\{\s*env(?:\.([A-Za-z_][A-Za-z0-9_]*)|"
    r"\[\s*(['\"])([A-Za-z_][A-Za-z0-9_]*)\2\s*\])\s*\}\}"
)
_ENV_SHELL_RE = re.compile(
    r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?:[:?+\-=][^}]*)?\}"
    r"|\$env:([A-Za-z_][A-Za-z0-9_]*)"
    r"|\$([A-Za-z_][A-Za-z0-9_]*)"
    r"|%([A-Za-z_][A-Za-z0-9_]*)%"
)


@dataclass(frozen=True)
class Workflow:
    name: str
    triggers: tuple[str, ...]
    permissions: dict
    jobs: dict
    digest: str
    workflow_env: dict = field(default_factory=dict, repr=False, compare=False)
    job_env: dict = field(default_factory=dict, repr=False, compare=False)


@dataclass(frozen=True)
class Finding:
    rule: str
    job: str
    step: int
    sink: str
    expressions: tuple[str, ...]


@dataclass(frozen=True)
class AuditReport:
    workflow: str
    digest: str
    findings: tuple[Finding, ...]
    verdict: str
    cached: bool


def _invalid(detail: object = None) -> CiAuditError:
    return CiAuditError("CI_WORKFLOW_INVALID", detail)


def _node_invalid(detail: object = None) -> CiAuditError:
    return CiAuditError("CI_NODE_INVALID", detail)


def _snapshot_invalid(detail: object = None) -> CiAuditError:
    return CiAuditError("CI_SNAPSHOT_INVALID", detail)


def _empty_stats() -> dict:
    return {"audits": 0, "parsed": 0, "findings": 0, "cache_hits": 0}


def _normalize_env(value: object) -> dict:
    if not isinstance(value, Mapping):
        raise _invalid("env must be an object")
    result = {}
    for key, item in value.items():
        if not isinstance(key, str) or not key:
            raise _invalid("env keys must be non-empty strings")
        if isinstance(item, (Mapping, list, tuple, set, frozenset)):
            raise _invalid("env values must be scalar")
        result[key] = copy.deepcopy(item)
    return result


def _normalize_permissions(value: object) -> dict:
    if isinstance(value, str):
        mode = value.strip()
        if mode == "write-all":
            return {_FULL_PERMISSION_KEY: "write"}
        if mode == "read-all":
            return {_FULL_PERMISSION_KEY: "read"}
        raise _invalid("invalid permissions mode")
    if not isinstance(value, Mapping):
        raise _invalid("permissions must be an object or all-scope mode")
    result = {}
    for key, level in value.items():
        if not isinstance(key, str) or not key:
            raise _invalid("permission keys must be non-empty strings")
        if not isinstance(level, str) or level not in _VALID_PERMISSION_LEVELS:
            raise _invalid("invalid permission level")
        result[key] = level
    return result


def _normalize_triggers(value: object) -> tuple[str, ...]:
    if isinstance(value, str):
        values = [value]
    elif isinstance(value, (list, tuple)):
        values = list(value)
    else:
        raise _invalid("on must be a string or string list")
    triggers = set()
    for item in values:
        if not isinstance(item, str):
            raise _invalid("on must contain strings")
        triggers.add(item)
    return tuple(sorted(triggers))


def _normalize_step(step: object) -> dict:
    if not isinstance(step, Mapping):
        raise _invalid("step must be an object")
    if not any(key in step for key in ("run", "uses", "env", "with")):
        raise _invalid("step has no run, uses, env, or with")
    result = copy.deepcopy(dict(step))
    if "run" in result and not isinstance(result["run"], str):
        raise _invalid("run must be a string")
    if "uses" in result and not isinstance(result["uses"], str):
        raise _invalid("uses must be a string")
    if "env" in result:
        result["env"] = _normalize_env(result["env"])
    if "with" in result:
        with_value = result["with"]
        if not isinstance(with_value, Mapping):
            raise _invalid("with must be an object")
        for key in with_value:
            if not isinstance(key, str):
                raise _invalid("with keys must be strings")
        result["with"] = copy.deepcopy(dict(with_value))
    return result


def _canonical_json(value: object) -> str:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def _digest_document(document: dict, triggers: tuple[str, ...],
                     permissions: dict) -> str:
    canonical = copy.deepcopy(document)
    canonical["on"] = list(triggers)
    canonical["permissions"] = dict(permissions)
    try:
        payload = _canonical_json(canonical).encode("utf-8")
    except (TypeError, ValueError, OverflowError, UnicodeError) as exc:
        raise _invalid(exc) from exc
    return hashlib.sha256(payload).hexdigest()


def _iter_strings(value: object):
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for item in value.values():
            yield from _iter_strings(item)
    elif isinstance(value, (list, tuple, set, frozenset)):
        for item in value:
            yield from _iter_strings(item)


def _canonical_expression(body: str) -> str:
    text = re.sub(r"\s+", "", body)
    return _BRACKET_KEY_RE.sub(r".\2", text)


def _context_pattern(context: str) -> re.Pattern[str]:
    escaped = re.escape(context).replace(
        re.escape("[*]"), r"(?:\[[^\]]+\]|\.[A-Za-z0-9_*]+)"
    )
    return re.compile(r"(?<![A-Za-z0-9_.])" + escaped + r"(?![A-Za-z0-9_.])")


_CONTEXT_PATTERNS = tuple(
    (context, _context_pattern(context)) for context in UNTRUSTED_CONTEXTS
)


def _expression_bodies(text: str, max_length: int) -> tuple[str, ...]:
    bodies = []
    for match in _EXPRESSION_RE.finditer(text):
        body = match.group(1).strip()
        if not body:
            continue
        if max_length > 0 and len(body) > max_length:
            continue
        bodies.append(body)
    return tuple(bodies)


def _untrusted_in_text(text: object, max_length: int) -> tuple[str, ...]:
    if not isinstance(text, str):
        return ()
    found = set()
    for body in _expression_bodies(text, max_length):
        canonical = _canonical_expression(body)
        for context, pattern in _CONTEXT_PATTERNS:
            if pattern.search(canonical):
                found.add(context)
    return tuple(sorted(found))


def _run_env_references(run: str) -> set[str]:
    references = set()
    for match in _ENV_EXPRESSION_RE.finditer(run):
        references.add(match.group(1) or match.group(3))
    for match in _ENV_SHELL_RE.finditer(run):
        references.update(group for group in match.groups() if group)
    return references


def _node_parts(node: object) -> tuple[str, dict, dict, dict]:
    if not isinstance(node, Mapping):
        raise _node_invalid("node must be an object")
    if not any(key in node for key in ("run", "uses", "env", "with")):
        raise _node_invalid("node has no run, uses, env, or with")
    run = node.get("run", "")
    if not isinstance(run, str):
        raise _node_invalid("run must be a string")
    if "uses" in node and not isinstance(node["uses"], str):
        raise _node_invalid("uses must be a string")
    env = node.get("env", {})
    if not isinstance(env, Mapping):
        raise _node_invalid("env must be an object")
    with_value = node.get("with", {})
    if not isinstance(with_value, Mapping):
        raise _node_invalid("with must be an object")
    return run, dict(env), dict(with_value), node


def _finding_state(finding: Finding) -> dict:
    return {
        "rule": finding.rule,
        "job": finding.job,
        "step": finding.step,
        "sink": finding.sink,
        "expressions": list(finding.expressions),
    }


def _report_state(report: AuditReport) -> dict:
    return {
        "workflow": report.workflow,
        "digest": report.digest,
        "findings": [_finding_state(item) for item in report.findings],
        "verdict": report.verdict,
        "cached": False,
    }


class CiWorkflowAuditor:
    """Decide whether workflow expressions reach a command interpreter."""

    def __init__(self, *, max_steps_per_job: int = 64,
                 max_expression_len: int = 512,
                 cache_size: int = 128) -> None:
        self.max_steps_per_job = max(0, int(max_steps_per_job))
        self.max_expression_len = max(0, int(max_expression_len))
        self.cache_size = max(0, int(cache_size))
        self._lock = threading.RLock()
        self._cache: OrderedDict[str, AuditReport] = OrderedDict()
        self._stats = _empty_stats()
        self._last_verdict = "none"

    def parse_workflow(self, path) -> Workflow:
        try:
            text = Path(path).read_text(encoding="utf-8")
        except (OSError, TypeError, UnicodeError) as exc:
            raise CiAuditError("CI_WORKFLOW_UNREADABLE", exc) from exc
        try:
            document = json.loads(text)
        except (json.JSONDecodeError, ValueError) as exc:
            raise _invalid(exc) from exc
        return self.parse_document(document)

    def parse_document(self, doc) -> Workflow:
        if not isinstance(doc, Mapping):
            raise _invalid("workflow must be an object")
        document = dict(doc)

        name = document.get("name")
        if not isinstance(name, str) or not name.strip():
            raise _invalid("name must be a non-empty string")

        if "on" not in document:
            raise _invalid("on is required")
        triggers = _normalize_triggers(document["on"])

        permissions = _normalize_permissions(document.get("permissions", {}))

        jobs_value = document.get("jobs")
        if not isinstance(jobs_value, Mapping) or not jobs_value:
            raise _invalid("jobs must be a non-empty object")

        jobs = {}
        job_env = {}
        for job_name, job in jobs_value.items():
            if not isinstance(job_name, str) or not job_name:
                raise _invalid("job names must be non-empty strings")
            if not isinstance(job, Mapping):
                raise _invalid("job must be an object")
            steps_value = job.get("steps", [])
            if not isinstance(steps_value, list):
                raise _invalid("steps must be a list")
            if len(steps_value) > self.max_steps_per_job:
                raise CiAuditError("CI_STEP_LIMIT", job_name)
            jobs[job_name] = tuple(
                _normalize_step(step) for step in steps_value
            )
            job_env[job_name] = _normalize_env(job.get("env", {}))

        workflow_env = _normalize_env(document.get("env", {}))
        digest = _digest_document(document, triggers, permissions)

        with self._lock:
            self._stats["parsed"] += 1

        return Workflow(
            name=name,
            triggers=triggers,
            permissions=permissions,
            jobs=jobs,
            digest=digest,
            workflow_env=workflow_env,
            job_env=job_env,
        )

    def untrusted_contexts(self) -> tuple[str, ...]:
        return UNTRUSTED_CONTEXTS

    def classify_sink(self, node) -> str:
        run, env, with_value, _ = _node_parts(node)
        direct = _untrusted_in_text(run, self.max_expression_len)
        if direct:
            return "direct"

        env_contexts = {}
        for key, value in env.items():
            contexts = _untrusted_in_text(value, self.max_expression_len)
            if contexts:
                env_contexts[key] = contexts
        if env_contexts and run:
            if _run_env_references(run) & set(env_contexts):
                return "env"

        with_contexts = any(
            _untrusted_in_text(value, self.max_expression_len)
            for value in _iter_strings(with_value)
        )
        if with_contexts:
            return "with"
        if env_contexts:
            return "env"
        return "clean"

    def find_sinks(self, workflow: Workflow) -> tuple[Finding, ...]:
        if not isinstance(workflow, Workflow):
            raise _invalid("workflow must be a Workflow")
        findings = []
        jobs = workflow.jobs
        if not isinstance(jobs, Mapping):
            raise _invalid("workflow jobs must be an object")

        for job_name in sorted(jobs):
            job_steps = jobs[job_name]
            if isinstance(job_steps, Mapping):
                step_source = job_steps.get("steps", ())
            else:
                step_source = job_steps
            if isinstance(step_source, (str, bytes)) or not hasattr(
                    step_source, "__iter__"):
                raise _invalid("job steps must be iterable")

            inherited_env = dict(workflow.workflow_env)
            inherited_env.update(workflow.job_env.get(job_name, {}))

            for index, step in enumerate(step_source):
                run, step_env, with_value, _ = _node_parts(step)
                env = dict(inherited_env)
                env.update(step_env)

                direct = _untrusted_in_text(run, self.max_expression_len)
                if direct:
                    findings.append(Finding(
                        rule="injection/direct",
                        job=job_name,
                        step=index,
                        sink="run",
                        expressions=direct,
                    ))
                elif run:
                    references = _run_env_references(run)
                    transferred = set()
                    for reference in references:
                        if reference in env:
                            transferred.update(_untrusted_in_text(
                                env[reference], self.max_expression_len))
                    if transferred:
                        findings.append(Finding(
                            rule="injection/env",
                            job=job_name,
                            step=index,
                            sink="env",
                            expressions=tuple(sorted(transferred)),
                        ))

                with_contexts = set()
                for value in _iter_strings(with_value):
                    with_contexts.update(_untrusted_in_text(
                        value, self.max_expression_len))
                if with_contexts:
                    findings.append(Finding(
                        rule="injection/with",
                        job=job_name,
                        step=index,
                        sink="with",
                        expressions=tuple(sorted(with_contexts)),
                    ))

        findings.sort(key=lambda item: (
            item.job, item.step, item.rule, item.sink, item.expressions))
        return tuple(findings)

    def _metadata_findings(self, workflow: Workflow) -> list[Finding]:
        findings = []
        permissions = workflow.permissions
        full_write = False
        if isinstance(permissions, str):
            full_write = permissions.strip() == "write-all"
        elif isinstance(permissions, Mapping):
            full_write = any(
                permissions.get(key) == "write"
                for key in (_FULL_PERMISSION_KEY, "all", "write-all")
            )
        if full_write:
            findings.append(Finding(
                rule="permissions/write-all",
                job="",
                step=-1,
                sink="permissions",
                expressions=(),
            ))

        if "pull_request_target" in workflow.triggers:
            findings.append(Finding(
                rule="trigger/pull-request-target",
                job="",
                step=-1,
                sink="trigger",
                expressions=(),
            ))
        return findings

    def _collect_findings(self, workflow: Workflow) -> tuple[Finding, ...]:
        merged = {}
        for finding in (
                tuple(self._metadata_findings(workflow))
                + self.find_sinks(workflow)):
            key = (finding.job, finding.step, finding.rule)
            existing = merged.get(key)
            if existing is None:
                merged[key] = finding
                continue
            expressions = tuple(sorted(
                set(existing.expressions) | set(finding.expressions)))
            merged[key] = Finding(
                rule=existing.rule,
                job=existing.job,
                step=existing.step,
                sink=existing.sink,
                expressions=expressions,
            )
        return tuple(sorted(
            merged.values(),
            key=lambda item: (
                item.job, item.step, item.rule, item.sink, item.expressions),
        ))

    def _finding_verdict(self, finding: Finding) -> str:
        if finding.rule == "injection/direct":
            return "high"
        if finding.rule == "injection/env":
            return "medium"
        if finding.rule == "injection/with":
            return "low"
        if finding.rule == "permissions/write-all":
            return "medium"
        if finding.rule == "trigger/pull-request-target":
            return "medium"
        return "low"

    def _verdict_for(self, findings: tuple[Finding, ...]) -> str:
        verdict = "none"
        for finding in findings:
            candidate = self._finding_verdict(finding)
            if _SEVERITY[candidate] > _SEVERITY[verdict]:
                verdict = candidate
        return verdict

    def audit(self, workflow: Workflow) -> AuditReport:
        if not isinstance(workflow, Workflow):
            raise _invalid("workflow must be a Workflow")
        digest = workflow.digest

        with self._lock:
            self._stats["audits"] += 1
            cached = self._cache.get(digest)
            if cached is not None:
                self._cache.move_to_end(digest)
                self._stats["cache_hits"] += 1
                self._last_verdict = cached.verdict
                return replace(cached, cached=True)

        findings = self._collect_findings(workflow)
        verdict = self._verdict_for(findings)
        report = AuditReport(
            workflow=workflow.name,
            digest=digest,
            findings=findings,
            verdict=verdict,
            cached=False,
        )

        with self._lock:
            cached = self._cache.get(digest)
            if cached is not None:
                self._cache.move_to_end(digest)
                self._stats["cache_hits"] += 1
                self._last_verdict = cached.verdict
                return replace(cached, cached=True)
            if self.cache_size > 0:
                self._cache[digest] = report
                while len(self._cache) > self.cache_size:
                    self._cache.popitem(last=False)
            self._stats["findings"] += len(findings)
            self._last_verdict = verdict
            return report

    def verdict(self) -> str:
        with self._lock:
            return self._last_verdict

    def stats(self) -> dict:
        with self._lock:
            return dict(self._stats)

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "version": 1,
                "cache": {
                    digest: _report_state(report)
                    for digest, report in self._cache.items()
                },
                "stats": dict(self._stats),
            }

    def restore(self, state: dict) -> None:
        try:
            if not isinstance(state, Mapping):
                raise _snapshot_invalid("state must be an object")
            if set(state) != {"version", "cache", "stats"}:
                raise _snapshot_invalid("state has the wrong shape")
            if type(state["version"]) is not int or state["version"] != 1:
                raise _snapshot_invalid("unsupported snapshot version")

            cache_source = state["cache"]
            stats_source = state["stats"]
            if not isinstance(cache_source, Mapping):
                raise _snapshot_invalid("cache must be an object")
            if not isinstance(stats_source, Mapping):
                raise _snapshot_invalid("stats must be an object")
            if set(stats_source) != set(_empty_stats()):
                raise _snapshot_invalid("stats has the wrong shape")

            stats = {}
            for key in _empty_stats():
                value = stats_source[key]
                if type(value) is not int or value < 0:
                    raise _snapshot_invalid("stats values must be integers")
                stats[key] = value

            cache = OrderedDict()
            for digest, entry in cache_source.items():
                if not isinstance(digest, str) or not re.fullmatch(
                        r"[0-9a-f]{64}", digest):
                    raise _snapshot_invalid("cache key is not a digest")
                if not isinstance(entry, Mapping):
                    raise _snapshot_invalid("cache entry must be an object")
                if set(entry) != {
                        "workflow", "digest", "findings", "verdict", "cached"}:
                    raise _snapshot_invalid("cache entry has the wrong shape")
                if entry["digest"] != digest:
                    raise _snapshot_invalid("cache digest mismatch")
                if not isinstance(entry["workflow"], str):
                    raise _snapshot_invalid("workflow name must be a string")
                if entry["verdict"] not in _VALID_VERDICTS:
                    raise _snapshot_invalid("invalid verdict")
                if not isinstance(entry["cached"], bool):
                    raise _snapshot_invalid("cached flag must be a boolean")
                if not isinstance(entry["findings"], (list, tuple)):
                    raise _snapshot_invalid("findings must be a list")

                findings = []
                for item in entry["findings"]:
                    if not isinstance(item, Mapping):
                        raise _snapshot_invalid("finding must be an object")
                    if set(item) != {
                            "rule", "job", "step", "sink", "expressions"}:
                        raise _snapshot_invalid("finding has the wrong shape")
                    if not all(isinstance(item[key], str)
                               for key in ("rule", "job", "sink")):
                        raise _snapshot_invalid("finding strings are invalid")
                    if type(item["step"]) is not int:
                        raise _snapshot_invalid("finding step must be an integer")
                    if not isinstance(item["expressions"], (list, tuple)):
                        raise _snapshot_invalid("expressions must be a list")
                    if not all(isinstance(expr, str)
                               for expr in item["expressions"]):
                        raise _snapshot_invalid("expressions must be strings")
                    findings.append(Finding(
                        rule=item["rule"],
                        job=item["job"],
                        step=item["step"],
                        sink=item["sink"],
                        expressions=tuple(item["expressions"]),
                    ))
                cache[digest] = AuditReport(
                    workflow=entry["workflow"],
                    digest=digest,
                    findings=tuple(findings),
                    verdict=entry["verdict"],
                    cached=False,
                )
        except CiAuditError:
            raise
        except Exception as exc:
            raise _snapshot_invalid(exc) from exc

        last_verdict = "none"
        if cache:
            last_verdict = next(reversed(cache.values())).verdict
        with self._lock:
            self._cache = cache
            self._stats = stats
            self._last_verdict = last_verdict

    def reset(self) -> None:
        with self._lock:
            self._cache.clear()
            self._stats = _empty_stats()
            self._last_verdict = "none"
