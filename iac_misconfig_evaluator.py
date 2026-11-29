"""Infrastructure-as-code resource graph policy evaluation."""

from __future__ import annotations

import copy
import fnmatch
import json
import os
import re
import threading
from dataclasses import dataclass
from datetime import datetime, timezone


class IacError(ValueError):
    """Raised when an evaluation request is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class ResourceNode:
    address: str
    kind: str
    name: str
    module_path: str
    attributes: dict


@dataclass(frozen=True)
class ModuleLoad:
    path: str
    module_name: str
    outputs: dict
    resources: tuple[ResourceNode, ...]


@dataclass(frozen=True)
class RefValue:
    expr: str
    status: str
    value: str


@dataclass(frozen=True)
class Finding:
    resource: str
    rule_id: str
    severity: str
    evidence: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class EvaluationResult:
    policy_version: str
    evaluated: int
    findings: tuple[Finding, ...]
    compliant: tuple[str, ...]
    waived: int


@dataclass(frozen=True)
class Waiver:
    waiver_id: str
    rule_id: str
    resource_pattern: str
    expires_at: str
    reason: str
    approver: str


@dataclass(frozen=True)
class CacheReport:
    reevaluated: tuple[str, ...]
    reused: tuple[str, ...]
    findings: tuple[Finding, ...]


@dataclass(frozen=True)
class _ModuleState:
    key: str
    path: str
    module_name: str
    outputs: dict
    resources: tuple[ResourceNode, ...]


@dataclass(frozen=True)
class _CacheEntry:
    policy_set: tuple[str, ...]
    findings: tuple[Finding, ...]


@dataclass(frozen=True)
class _Resolved:
    status: str
    value: object
    text: str


_RULES = {
    "s3_public_acl": "aws_s3_bucket",
    "s3_encryption": "aws_s3_bucket",
    "s3_logging": "aws_s3_bucket",
    "sg_public_admin": "aws_security_group",
}
_ADMIN_PORTS = (22, 3389, 5432)
_MAX_REF_FOLLOWS = 4
_DIRECT_REF = re.compile(
    r"^[A-Za-z_][A-Za-z0-9_-]*\.[A-Za-z_][A-Za-z0-9_-]*"
    r"(?:\[[^\]]+\])?\.[A-Za-z_][A-Za-z0-9_-]*$"
)
_INSTANCE_LIST_KEYS = frozenset({"ingress", "egress"})
_STAT_KEYS = (
    "modules",
    "resources",
    "evaluations",
    "reuses",
    "waived_findings",
    "restores",
)


def _text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (dict, list, tuple)):
        return json.dumps(value, ensure_ascii=False, sort_keys=True,
                          separators=(",", ":"))
    return str(value)


class IacMisconfigEvaluator:
    """Parse module descriptors into a resource graph and evaluate policies."""

    def __init__(self, *, max_resources: int = 2048) -> None:
        if (not isinstance(max_resources, int) or isinstance(max_resources, bool)
                or max_resources < 0):
            raise ValueError("max_resources must be a non-negative integer")
        self.max_resources = max_resources
        self._lock = threading.RLock()
        self._modules: dict[str, _ModuleState] = {}
        self._resources: dict[str, ResourceNode] = {}
        self._resources_by_module: dict[str, tuple[ResourceNode, ...]] = {}
        self._outputs_by_module: dict[str, dict] = {}
        self._display_to_key: dict[str, str] = {}
        self._waivers: dict[str, Waiver] = {}
        self._cache: dict[tuple[str, str], _CacheEntry] = {}
        self._last_policy_set: tuple[str, ...] | None = None
        self._last_policy_version: str | None = None
        self._stats = {key: 0 for key in _STAT_KEYS}

    def load_module(self, path: str) -> ModuleLoad:
        with self._lock:
            display_path, key = self._path_parts(path)
            module_name, outputs, resources = self._read_module(
                display_path, path
            )
            old = self._modules.get(key)
            old_addresses = (
                {node.address for node in old.resources} if old else set()
            )
            addresses = [node.address for node in resources]
            if len(set(addresses)) != len(addresses):
                raise IacError("IAC_DUPLICATE_RESOURCE",
                               {"path": display_path})

            duplicate = (
                set(addresses)
                & (set(self._resources) - old_addresses)
            )
            if duplicate:
                raise IacError(
                    "IAC_DUPLICATE_RESOURCE",
                    {"addresses": sorted(duplicate)},
                )

            for module_key, module in self._modules.items():
                if (module_key != key
                        and module.module_name == module_name):
                    raise IacError(
                        "IAC_LOAD_INVALID",
                        {"module": module_name, "duplicate_module": True},
                    )

            prospective = len(self._resources) - len(old_addresses) + len(resources)
            if prospective > self.max_resources:
                raise IacError(
                    "IAC_CAPACITY_EXCEEDED",
                    {"limit": self.max_resources, "attempted": prospective},
                )

            if old is not None:
                self._remove_module(old)

            module = _ModuleState(
                key=key,
                path=display_path,
                module_name=module_name,
                outputs=copy.deepcopy(outputs),
                resources=tuple(resources),
            )
            self._modules[key] = module
            self._outputs_by_module[module_name] = copy.deepcopy(outputs)
            self._display_to_key[display_path] = key
            for node in resources:
                self._resources[node.address] = node
            self._resources_by_module[key] = tuple(resources)

            return ModuleLoad(
                path=display_path,
                module_name=module_name,
                outputs=copy.deepcopy(outputs),
                resources=tuple(self._copy_node(node) for node in resources),
            )

    def resolve_ref(self, expr: str) -> RefValue:
        if not isinstance(expr, str) or not expr.strip():
            raise IacError("IAC_REF_INVALID", {"expr": expr})
        with self._lock:
            resolved = self._resolve_expression(expr.strip())
            value = resolved.text if resolved.status == "resolved" else ""
            return RefValue(expr=expr, status=resolved.status, value=value)

    def evaluate(self, policy_set, *, now=None) -> EvaluationResult:
        policies = self._normalize_policies(policy_set)
        evaluated_at = self._parse_time(now)
        version = self._policy_version(policies)

        with self._lock:
            self._stats["evaluations"] += 1
            nodes = self._sorted_nodes()
            raw_findings: list[Finding] = []
            evaluated = 0
            applicable_addresses: list[str] = []

            for node in nodes:
                applicable = any(
                    _RULES[rule] == node.kind for rule in policies
                )
                if applicable:
                    evaluated += 1
                    applicable_addresses.append(node.address)

                key = (node.address, version)
                entry = self._cache.get(key)
                if entry is None:
                    findings = self._evaluate_node(node, policies)
                    entry = _CacheEntry(policies, findings)
                    self._cache[key] = entry
                raw_findings.extend(entry.findings)

            findings, waived = self._apply_waivers(
                tuple(raw_findings), evaluated_at
            )
            finding_addresses = {finding.resource for finding in findings}
            compliant = tuple(
                address for address in applicable_addresses
                if address not in finding_addresses
            )

            self._stats["waived_findings"] += waived
            self._last_policy_set = policies
            self._last_policy_version = version
            return EvaluationResult(
                policy_version=version,
                evaluated=evaluated,
                findings=findings,
                compliant=compliant,
                waived=waived,
            )

    def add_waiver(self, waiver_id: str, *, rule_id: str, resource_pattern: str,
                   expires_at: str, reason: str, approver: str) -> Waiver:
        values = (waiver_id, rule_id, resource_pattern, expires_at, reason,
                  approver)
        if any(not isinstance(value, str) or not value.strip()
               for value in values):
            raise IacError("IAC_WAIVER_INVALID",
                           {"waiver_id": waiver_id})
        self._parse_time(expires_at)
        with self._lock:
            if waiver_id in self._waivers:
                raise IacError("IAC_WAIVER_EXISTS",
                               {"waiver_id": waiver_id})
            waiver = Waiver(
                waiver_id=waiver_id,
                rule_id=rule_id,
                resource_pattern=resource_pattern,
                expires_at=expires_at,
                reason=reason,
                approver=approver,
            )
            self._waivers[waiver_id] = waiver
            return waiver

    def waivers(self) -> tuple[Waiver, ...]:
        with self._lock:
            return tuple(
                self._waivers[key] for key in sorted(self._waivers)
            )

    def reevaluate(self, changed_paths, *, now=None) -> CacheReport:
        if isinstance(changed_paths, (str, bytes, os.PathLike)):
            requested_paths = [changed_paths]
        else:
            try:
                requested_paths = list(changed_paths)
            except TypeError as exc:
                raise IacError("IAC_UNKNOWN_MODULE",
                               {"paths": changed_paths}) from exc

        evaluated_at = self._parse_time(now)
        with self._lock:
            changed_keys: set[str] = set()
            for path in requested_paths:
                _, key = self._path_parts(path)
                if key not in self._modules:
                    raise IacError("IAC_UNKNOWN_MODULE", {"path": path})
                changed_keys.add(key)

            policies = self._last_policy_set or ()
            version = (
                self._last_policy_version
                if self._last_policy_version is not None
                else self._policy_version(policies)
            )
            raw_findings: list[Finding] = []
            reevaluated: list[str] = []
            reused: list[str] = []

            for node in self._sorted_nodes():
                node_key = self._display_to_key.get(node.module_path)
                key = (node.address, version)
                entry = self._cache.get(key)
                if node_key in changed_keys or entry is None:
                    findings = self._evaluate_node(node, policies)
                    self._cache[key] = _CacheEntry(policies, findings)
                    reevaluated.append(node.address)
                else:
                    findings = entry.findings
                    reused.append(node.address)
                    self._stats["reuses"] += 1
                raw_findings.extend(findings)

            findings, waived = self._apply_waivers(
                tuple(raw_findings), evaluated_at
            )
            self._stats["waived_findings"] += waived
            return CacheReport(
                reevaluated=tuple(sorted(reevaluated)),
                reused=tuple(sorted(reused)),
                findings=findings,
            )

    def graph(self) -> tuple[ResourceNode, ...]:
        with self._lock:
            return tuple(
                self._copy_node(node) for node in self._sorted_nodes()
            )

    def snapshot(self) -> dict:
        with self._lock:
            modules = {}
            for key in sorted(self._modules):
                module = self._modules[key]
                modules[key] = {
                    "path": module.path,
                    "module_name": module.module_name,
                    "outputs": copy.deepcopy(module.outputs),
                }

            resources = [
                self._node_dict(node) for node in self._sorted_nodes()
            ]
            waiver_list = [
                self._waiver_dict(self._waivers[key])
                for key in sorted(self._waivers)
            ]
            cache = {}
            for (address, version), entry in sorted(self._cache.items()):
                cache[self._cache_key(address, version)] = {
                    "address": address,
                    "policy_version": version,
                    "policy_set": list(entry.policy_set),
                    "last_policy": entry.policy_set == self._last_policy_set,
                    "findings": [
                        self._finding_dict(finding)
                        for finding in entry.findings
                    ],
                }

            return {
                "version": 1,
                "modules": modules,
                "resources": resources,
                "waivers": waiver_list,
                "cache": cache,
                "stats": self._stats_dict(),
            }

    def restore(self, state: dict) -> None:
        with self._lock:
            try:
                data = copy.deepcopy(state)
                restored = self._parse_snapshot(data)
            except IacError as exc:
                if exc.code != "IAC_CAPACITY_EXCEEDED":
                    raise IacError("IAC_SNAPSHOT_INVALID",
                                   exc.detail) from exc
                raise
            except Exception as exc:
                raise IacError("IAC_SNAPSHOT_INVALID",
                               {"error": str(exc)}) from exc

            (
                modules,
                resources,
                resources_by_module,
                outputs_by_module,
                display_to_key,
                waiver_map,
                cache,
                stats,
                last_policy_set,
                last_policy_version,
            ) = restored

            self._modules = modules
            self._resources = resources
            self._resources_by_module = resources_by_module
            self._outputs_by_module = outputs_by_module
            self._display_to_key = display_to_key
            self._waivers = waiver_map
            self._cache = cache
            self._stats = stats
            self._stats["restores"] += 1
            self._last_policy_set = last_policy_set
            self._last_policy_version = last_policy_version

    def stats(self) -> dict:
        with self._lock:
            return self._stats_dict()

    def _stats_dict(self) -> dict:
        result = copy.deepcopy(self._stats)
        result["modules"] = len(self._modules)
        result["resources"] = len(self._resources)
        return result

    def _read_module(self, display_path: str, path: str):
        try:
            with open(path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
        except FileNotFoundError as exc:
            raise IacError("IAC_LOAD_MISSING",
                           {"path": display_path}) from exc
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise IacError("IAC_LOAD_INVALID",
                           {"path": display_path, "error": str(exc)}) from exc

        if not isinstance(data, dict):
            raise IacError("IAC_LOAD_INVALID", {"path": display_path})
        module_name = data.get("module")
        resources_data = data.get("resources")
        outputs = data.get("outputs")
        if (not isinstance(module_name, str) or not module_name.strip()
                or not isinstance(resources_data, list)
                or not isinstance(outputs, dict)):
            raise IacError("IAC_LOAD_INVALID", {"path": display_path})

        resources: list[ResourceNode] = []
        for item in resources_data:
            resources.extend(
                self._expand_resource(item, display_path)
            )
        resources.sort(key=lambda node: node.address)
        return module_name, outputs, resources

    def _expand_resource(self, item: object,
                         module_path: str) -> list[ResourceNode]:
        if not isinstance(item, dict):
            raise IacError("IAC_LOAD_INVALID", {"resource": item})
        kind = item.get("kind")
        name = item.get("name")
        if (not isinstance(kind, str) or not kind.strip()
                or not isinstance(name, str) or not name.strip()):
            raise IacError("IAC_LOAD_INVALID", {"resource": item})

        raw_attributes = item.get("attributes")
        attribute_meta = raw_attributes if isinstance(raw_attributes, dict) else {}
        has_count = "count" in item or "count" in attribute_meta
        has_for_each = "for_each" in item or "for_each" in attribute_meta
        if has_count and has_for_each:
            raise IacError("IAC_LOAD_INVALID",
                           {"resource": f"{kind}.{name}"})

        if has_count:
            count_value = (
                item["count"] if "count" in item else attribute_meta["count"]
            )
            count = self._parse_count(count_value, kind, name)
            if count > self.max_resources:
                raise IacError(
                    "IAC_CAPACITY_EXCEEDED",
                    {"limit": self.max_resources, "attempted": count},
                )
            labels = [(index, str(index), None) for index in range(count)]
            mode = "count"
        elif has_for_each:
            for_each = (
                item["for_each"]
                if "for_each" in item
                else attribute_meta["for_each"]
            )
            labels = self._parse_for_each(for_each, kind, name)
            if len(labels) > self.max_resources:
                raise IacError(
                    "IAC_CAPACITY_EXCEEDED",
                    {"limit": self.max_resources, "attempted": len(labels)},
                )
            mode = "for_each"
        else:
            labels = [(None, None, None)]
            mode = None

        if isinstance(raw_attributes, list):
            if mode is None or len(raw_attributes) != len(labels):
                raise IacError("IAC_LOAD_INVALID",
                               {"resource": f"{kind}.{name}"})
            if not all(isinstance(value, dict) for value in raw_attributes):
                raise IacError("IAC_LOAD_INVALID",
                               {"resource": f"{kind}.{name}"})
            sequence_attributes = raw_attributes
            base_attributes: dict = {}
        elif isinstance(raw_attributes, dict):
            sequence_attributes = None
            base_attributes = {
                key: value for key, value in raw_attributes.items()
                if key not in {"count", "for_each"}
            }
        else:
            raise IacError("IAC_LOAD_INVALID",
                           {"resource": f"{kind}.{name}"})

        instances = item.get("instances")
        per_instance = item.get("per_instance")
        if instances is not None and not isinstance(instances, (dict, list)):
            raise IacError("IAC_LOAD_INVALID",
                           {"resource": f"{kind}.{name}"})
        if per_instance is not None and not isinstance(per_instance, dict):
            raise IacError("IAC_LOAD_INVALID",
                           {"resource": f"{kind}.{name}"})

        nodes: list[ResourceNode] = []
        base_address = f"{kind}.{name}"
        for index, (label, label_text, override) in enumerate(labels):
            attributes = copy.deepcopy(base_attributes)
            if sequence_attributes is not None:
                attributes.update(copy.deepcopy(sequence_attributes[index]))

            if mode is not None:
                labels_for_selection = [
                    str(entry[1]) for entry in labels
                ]
                for attribute_name, value in list(attributes.items()):
                    if (isinstance(value, dict)
                            and all(key in value
                                    for key in labels_for_selection)):
                        attributes[attribute_name] = copy.deepcopy(
                            value[label_text]
                        )
                    elif (isinstance(value, list)
                          and len(value) == len(labels)
                          and self._select_instance_list(
                              attribute_name, value
                          )):
                        attributes[attribute_name] = copy.deepcopy(
                            value[index]
                        )

            if override:
                attributes.update(copy.deepcopy(override))
            attributes.update(
                self._instance_override(
                    instances, per_instance, label, label_text, index
                )
            )
            for meta_key in ("count", "for_each"):
                attributes.pop(meta_key, None)

            if mode == "count":
                address = f"{base_address}[{label_text}]"
            elif mode == "for_each":
                encoded = json.dumps(
                    label, ensure_ascii=False, separators=(",", ":")
                )
                address = f"{base_address}[{encoded}]"
            else:
                address = base_address
            nodes.append(ResourceNode(
                address=address,
                kind=kind,
                name=name,
                module_path=module_path,
                attributes=attributes,
            ))
        return nodes

    def _parse_count(self, value: object, kind: str, name: str) -> int:
        if isinstance(value, bool):
            raise IacError("IAC_LOAD_INVALID",
                           {"resource": f"{kind}.{name}", "count": value})
        if isinstance(value, int):
            count = value
        elif isinstance(value, str) and value.strip().isdigit():
            count = int(value.strip())
        else:
            raise IacError("IAC_LOAD_INVALID",
                           {"resource": f"{kind}.{name}", "count": value})
        if count < 0:
            raise IacError("IAC_LOAD_INVALID",
                           {"resource": f"{kind}.{name}", "count": value})
        return count

    def _parse_for_each(self, value: object, kind: str, name: str):
        if isinstance(value, dict):
            labels = []
            for label, override in value.items():
                labels.append((
                    label,
                    str(label),
                    copy.deepcopy(override)
                    if isinstance(override, dict) else None,
                ))
            return labels
        if isinstance(value, list):
            labels = []
            for item in value:
                if isinstance(item, dict):
                    if "key" not in item:
                        raise IacError(
                            "IAC_LOAD_INVALID",
                            {"resource": f"{kind}.{name}",
                             "for_each": value},
                        )
                    label = item["key"]
                    override = item.get("attributes")
                    if override is None:
                        override = {
                            key: copy.deepcopy(entry)
                            for key, entry in item.items()
                            if key not in {"key", "attributes"}
                        }
                    elif not isinstance(override, dict):
                        raise IacError(
                            "IAC_LOAD_INVALID",
                            {"resource": f"{kind}.{name}",
                             "for_each": value},
                        )
                elif isinstance(item, (str, int, float)) and not isinstance(
                        item, bool):
                    label = item
                    override = None
                else:
                    raise IacError(
                        "IAC_LOAD_INVALID",
                        {"resource": f"{kind}.{name}", "for_each": value},
                    )
                labels.append((label, str(label), override))
            return labels
        raise IacError(
            "IAC_LOAD_INVALID",
            {"resource": f"{kind}.{name}", "for_each": value},
        )

    @staticmethod
    def _select_instance_list(name: str, value: list) -> bool:
        if name not in _INSTANCE_LIST_KEYS:
            return True
        return all(
            isinstance(item, (dict, list, tuple)) for item in value
        )

    @staticmethod
    def _instance_override(instances, per_instance, label, label_text,
                           index) -> dict:
        result: dict = {}
        if isinstance(instances, list) and index < len(instances):
            candidate = instances[index]
            if isinstance(candidate, dict):
                attrs = candidate.get("attributes")
                result.update(
                    copy.deepcopy(attrs)
                    if isinstance(attrs, dict)
                    else copy.deepcopy(candidate)
                )
        elif isinstance(instances, dict):
            for candidate_key in (label, label_text):
                if candidate_key in instances:
                    candidate = instances[candidate_key]
                    if isinstance(candidate, dict):
                        attrs = candidate.get("attributes")
                        result.update(
                            copy.deepcopy(attrs)
                            if isinstance(attrs, dict)
                            else copy.deepcopy(candidate)
                        )
                    break
        if isinstance(per_instance, dict):
            for candidate_key in (label, label_text):
                if candidate_key in per_instance:
                    candidate = per_instance[candidate_key]
                    if isinstance(candidate, dict):
                        result.update(copy.deepcopy(candidate))
                    break
        return result

    def _resolve_expression(self, expr: str) -> _Resolved:
        current = expr.strip()
        seen: set[str] = set()
        follows = 0
        while True:
            if not current or current in seen:
                return _Resolved("unknown", None, "")
            seen.add(current)
            reference = self._resolve_reference_once(current)
            if reference is None:
                return _Resolved("unknown", None, "")
            if reference.status != "resolved":
                return _Resolved("unknown", None, "")

            value = reference.value
            if isinstance(value, str) and self._looks_like_reference(value):
                follows += 1
                if follows > _MAX_REF_FOLLOWS:
                    return _Resolved("unknown", None, "")
                current = value.strip()
                continue
            return _Resolved("resolved", value, _text(value))

    def _resolve_reference_once(self, expr: str) -> _Resolved | None:
        if expr.startswith("module."):
            parts = expr.split(".")
            if len(parts) != 3 or not all(parts):
                return _Resolved("unknown", None, "")
            _, module_name, output_name = parts
            outputs = self._outputs_by_module.get(module_name)
            if outputs is None or output_name not in outputs:
                return _Resolved("unknown", None, "")
            return _Resolved(
                "resolved", outputs[output_name], _text(outputs[output_name])
            )

        if not _DIRECT_REF.match(expr):
            return None
        base, attribute = expr.rsplit(".", 1)
        node = self._find_reference_node(base)
        if node is None or attribute not in node.attributes:
            return _Resolved("unknown", None, "")
        value = node.attributes[attribute]
        return _Resolved("resolved", value, _text(value))

    def _find_reference_node(self, base: str) -> ResourceNode | None:
        node = self._resources.get(base)
        if node is not None:
            return node
        if "[" in base:
            return None
        matches = [
            candidate for address, candidate in self._resources.items()
            if address.startswith(base + "[") and address.endswith("]")
        ]
        if len(matches) == 1:
            return matches[0]
        return None

    @staticmethod
    def _looks_like_reference(value: str) -> bool:
        value = value.strip()
        if value.startswith("module."):
            parts = value.split(".")
            return len(parts) == 3 and all(parts)
        return _DIRECT_REF.match(value) is not None

    def _resolve_attribute(self, node: ResourceNode,
                           name: str) -> _Resolved:
        if name not in node.attributes:
            return _Resolved("missing", None, "")
        return self._resolve_raw(node.attributes[name])

    def _resolve_raw(self, value: object) -> _Resolved:
        if isinstance(value, str):
            if self._looks_like_reference(value):
                return self._resolve_expression(value)
            return _Resolved("resolved", value, value)
        if isinstance(value, list):
            resolved = [self._resolve_raw(item) for item in value]
            if any(item.status == "unknown" for item in resolved):
                return _Resolved("unknown", None, "")
            raw = [item.value for item in resolved]
            return _Resolved("resolved", raw, _text(raw))
        if isinstance(value, dict):
            resolved_dict = {
                key: self._resolve_raw(item)
                for key, item in value.items()
            }
            if any(item.status == "unknown"
                   for item in resolved_dict.values()):
                return _Resolved("unknown", None, "")
            raw = {
                key: item.value for key, item in resolved_dict.items()
            }
            return _Resolved("resolved", raw, _text(raw))
        return _Resolved("resolved", value, _text(value))

    def _evaluate_node(self, node: ResourceNode,
                       policies: tuple[str, ...]) -> tuple[Finding, ...]:
        findings = []
        for rule_id in policies:
            if _RULES[rule_id] != node.kind:
                continue
            if rule_id == "s3_public_acl":
                finding = self._rule_s3_public_acl(node)
            elif rule_id == "s3_encryption":
                finding = self._rule_s3_encryption(node)
            elif rule_id == "s3_logging":
                finding = self._rule_s3_logging(node)
            else:
                finding = self._rule_sg_public_admin(node)
            if finding is not None:
                findings.append(finding)
        return tuple(sorted(
            findings, key=lambda finding: (finding.resource, finding.rule_id)
        ))

    def _rule_s3_public_acl(self, node: ResourceNode) -> Finding | None:
        attribute = self._resolve_attribute(node, "acl")
        if attribute.status == "missing":
            return None
        if attribute.status == "unknown":
            return self._finding(
                node, "s3_public_acl", "critical", (("acl", ""),)
            )
        if attribute.text.strip().lower() in {
            "public-read", "public-read-write",
        }:
            return self._finding(
                node, "s3_public_acl", "critical",
                (("acl", attribute.text),),
            )
        return None

    def _rule_s3_encryption(self, node: ResourceNode) -> Finding | None:
        attribute = self._resolve_attribute(node, "server_side_encryption")
        value = attribute.text.strip()
        if (attribute.status in {"missing", "unknown"}
                or not value or value.lower() == "none"):
            return self._finding(
                node, "s3_encryption", "high",
                (("server_side_encryption", attribute.text),),
            )
        return None

    def _rule_s3_logging(self, node: ResourceNode) -> Finding | None:
        attribute = self._resolve_attribute(node, "access_logging")
        if (attribute.status in {"missing", "unknown"}
                or attribute.text.strip().lower() != "enabled"):
            return self._finding(
                node, "s3_logging", "low",
                (("access_logging", attribute.text),),
            )
        return None

    def _rule_sg_public_admin(self, node: ResourceNode) -> Finding | None:
        attribute = self._resolve_attribute(node, "ingress")
        if attribute.status == "missing":
            return None
        if attribute.status == "unknown":
            return self._finding(
                node, "sg_public_admin", "high", (("ingress", ""),)
            )

        evidence = sorted(self._dangerous_ingress(attribute.value))
        if not evidence:
            return None
        return self._finding(
            node, "sg_public_admin", "high",
            tuple(("ingress", item) for item in evidence),
        )

    def _dangerous_ingress(self, value: object) -> set[str]:
        if value is None or value == "":
            return set()
        if isinstance(value, dict):
            entries = [value]
        elif isinstance(value, (list, tuple)):
            entries = list(value)
        else:
            entries = [value]

        dangerous: set[str] = set()
        for entry in entries:
            if isinstance(entry, dict):
                cidrs = self._ingress_cidrs(entry)
                ports = self._ingress_ports(entry)
                for cidr in cidrs:
                    if cidr != "0.0.0.0/0":
                        continue
                    if ports is None:
                        dangerous.add(f"{cidr}:")
                    else:
                        for port in ports:
                            if port in _ADMIN_PORTS:
                                dangerous.add(f"{cidr}:{port}")
            elif isinstance(entry, (list, tuple)) and len(entry) >= 2:
                cidr = _text(entry[0]).strip()
                ports = self._ports_from_value(entry[1])
                if cidr == "0.0.0.0/0":
                    if ports is None:
                        dangerous.add(f"{cidr}:")
                    else:
                        for port in ports:
                            if port in _ADMIN_PORTS:
                                dangerous.add(f"{cidr}:{port}")
            else:
                text = _text(entry).strip()
                if not text:
                    continue
                cidr, ports = self._parse_ingress_text(text)
                if cidr != "0.0.0.0/0":
                    continue
                if ports is None:
                    dangerous.add(f"{cidr}:")
                else:
                    for port in ports:
                        if port in _ADMIN_PORTS:
                            dangerous.add(f"{cidr}:{port}")
        return dangerous

    @staticmethod
    def _ingress_cidrs(entry: dict) -> list[str]:
        value = None
        for key in ("cidr", "cidr_block", "cidr_blocks", "source"):
            if key in entry:
                value = entry[key]
                break
        if isinstance(value, list):
            return [
                item.strip() for item in map(_text, value)
                if item.strip()
            ]
        if value is None:
            return []
        return [_text(value).strip()]

    @staticmethod
    def _ingress_ports(entry: dict) -> list[int] | None:
        if "port" in entry:
            return IacMisconfigEvaluator._ports_from_value(entry["port"])
        if "ports" in entry:
            return IacMisconfigEvaluator._ports_from_value(entry["ports"])

        start = entry.get("from_port")
        end = entry.get("to_port", start)
        if start is None and end is None:
            return None
        start_ports = IacMisconfigEvaluator._ports_from_value(start)
        end_ports = IacMisconfigEvaluator._ports_from_value(end)
        if start_ports is None or end_ports is None:
            return None
        if len(start_ports) != 1 or len(end_ports) != 1:
            return start_ports or end_ports
        start_port, end_port = start_ports[0], end_ports[0]
        if start_port > end_port:
            start_port, end_port = end_port, start_port
        return [
            port for port in _ADMIN_PORTS
            if start_port <= port <= end_port
        ]

    @staticmethod
    def _ports_from_value(value: object) -> list[int] | None:
        if value is None:
            return None
        if isinstance(value, bool):
            return None
        if isinstance(value, int):
            return [value]
        if isinstance(value, str):
            text = value.strip()
            if not text:
                return None
            if "-" in text:
                start, _, end = text.partition("-")
                if start.strip().isdigit() and end.strip().isdigit():
                    first = int(start)
                    last = int(end)
                    if first > last:
                        first, last = last, first
                    return [
                        port for port in _ADMIN_PORTS
                        if first <= port <= last
                    ]
            try:
                return [int(text)]
            except ValueError:
                return None
        if isinstance(value, (list, tuple)):
            ports: list[int] = []
            for item in value:
                parsed = IacMisconfigEvaluator._ports_from_value(item)
                if parsed:
                    ports.extend(parsed)
            return ports or None
        return None

    @staticmethod
    def _parse_ingress_text(text: str) -> tuple[str, list[int] | None]:
        if ":" not in text:
            return text, None
        cidr, _, port_text = text.rpartition(":")
        return cidr.strip(), IacMisconfigEvaluator._ports_from_value(port_text)

    @staticmethod
    def _finding(node: ResourceNode, rule_id: str, severity: str,
                 evidence: tuple[tuple[str, str], ...]) -> Finding:
        return Finding(
            resource=node.address,
            rule_id=rule_id,
            severity=severity,
            evidence=tuple(sorted(evidence)),
        )

    def _apply_waivers(self, findings: tuple[Finding, ...],
                       now: datetime) -> tuple[tuple[Finding, ...], int]:
        active = [
            waiver for waiver in self._waivers.values()
            if self._parse_time(waiver.expires_at) > now
        ]
        remaining = []
        waived = 0
        for finding in findings:
            suppressed = any(
                waiver.rule_id == finding.rule_id
                and fnmatch.fnmatchcase(
                    finding.resource, waiver.resource_pattern
                )
                for waiver in active
            )
            if suppressed:
                waived += 1
            else:
                remaining.append(finding)
        remaining.sort(
            key=lambda finding: (finding.resource, finding.rule_id)
        )
        return tuple(remaining), waived

    @staticmethod
    def _parse_time(value: object) -> datetime:
        if value is None:
            return datetime.now(timezone.utc)
        if isinstance(value, datetime):
            parsed = value
        elif isinstance(value, str) and value.strip():
            text = value.strip()
            if text.endswith("Z"):
                text = text[:-1] + "+00:00"
            try:
                parsed = datetime.fromisoformat(text)
            except ValueError as exc:
                raise IacError("IAC_WAIVER_INVALID",
                               {"expires_at": value}) from exc
        else:
            raise IacError("IAC_WAIVER_INVALID",
                           {"expires_at": value})
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)

    @staticmethod
    def _normalize_policies(policy_set) -> tuple[str, ...]:
        if isinstance(policy_set, str):
            raw = [policy_set]
        else:
            try:
                raw = list(policy_set)
            except TypeError as exc:
                raise IacError("IAC_POLICY_EMPTY") from exc
        if not raw:
            raise IacError("IAC_POLICY_EMPTY")
        unknown = sorted({
            str(policy) for policy in raw
            if not isinstance(policy, str) or policy not in _RULES
        })
        if unknown:
            raise IacError("IAC_POLICY_UNKNOWN", {"rules": unknown})
        return tuple(sorted(set(raw)))

    @staticmethod
    def _policy_version(policies: tuple[str, ...]) -> str:
        return "|".join(sorted(set(policies)))

    def _sorted_nodes(self) -> list[ResourceNode]:
        return [self._resources[key] for key in sorted(self._resources)]

    @staticmethod
    def _copy_node(node: ResourceNode) -> ResourceNode:
        return ResourceNode(
            address=node.address,
            kind=node.kind,
            name=node.name,
            module_path=node.module_path,
            attributes=copy.deepcopy(node.attributes),
        )

    def _remove_module(self, module: _ModuleState) -> None:
        for node in module.resources:
            self._resources.pop(node.address, None)
            for cache_key in [
                key for key in self._cache if key[0] == node.address
            ]:
                self._cache.pop(cache_key, None)
        self._modules.pop(module.key, None)
        self._resources_by_module.pop(module.key, None)
        self._outputs_by_module.pop(module.module_name, None)
        if self._display_to_key.get(module.path) == module.key:
            self._display_to_key.pop(module.path, None)

    @staticmethod
    def _path_parts(path: object) -> tuple[str, str]:
        try:
            text = os.fspath(path)
        except TypeError as exc:
            raise IacError("IAC_LOAD_INVALID",
                           {"path": path}) from exc
        if isinstance(text, bytes):
            text = os.fsdecode(text)
        key = os.path.normcase(os.path.abspath(os.path.normpath(text)))
        return text, key

    @staticmethod
    def _node_dict(node: ResourceNode) -> dict:
        return {
            "address": node.address,
            "kind": node.kind,
            "name": node.name,
            "module_path": node.module_path,
            "attributes": copy.deepcopy(node.attributes),
        }

    @staticmethod
    def _waiver_dict(waiver: Waiver) -> dict:
        return {
            "waiver_id": waiver.waiver_id,
            "rule_id": waiver.rule_id,
            "resource_pattern": waiver.resource_pattern,
            "expires_at": waiver.expires_at,
            "reason": waiver.reason,
            "approver": waiver.approver,
        }

    @staticmethod
    def _finding_dict(finding: Finding) -> dict:
        return {
            "resource": finding.resource,
            "rule_id": finding.rule_id,
            "severity": finding.severity,
            "evidence": [list(pair) for pair in finding.evidence],
        }

    @staticmethod
    def _cache_key(address: str, version: str) -> str:
        return json.dumps(
            [address, version], ensure_ascii=False, separators=(",", ":")
        )

    def _parse_snapshot(self, state: object):
        if not isinstance(state, dict):
            raise IacError("IAC_SNAPSHOT_INVALID")
        required = {
            "version", "modules", "resources", "waivers", "cache", "stats",
        }
        if not required.issubset(state):
            raise IacError("IAC_SNAPSHOT_INVALID")
        if (type(state["version"]) is not int
                or state["version"] != 1):
            raise IacError("IAC_SNAPSHOT_INVALID")
        if (not isinstance(state["modules"], dict)
                or not isinstance(state["resources"], list)
                or not isinstance(state["waivers"], list)
                or not isinstance(state["cache"], dict)
                or not isinstance(state["stats"], dict)):
            raise IacError("IAC_SNAPSHOT_INVALID")

        stats = {}
        for key in _STAT_KEYS:
            value = state["stats"].get(key)
            if type(value) is not int or value < 0:
                raise IacError("IAC_SNAPSHOT_INVALID",
                               {"stats": key})
            stats[key] = value

        modules: dict[str, _ModuleState] = {}
        outputs_by_module: dict[str, dict] = {}
        display_to_key: dict[str, str] = {}
        module_names: set[str] = set()
        for key, raw_module in state["modules"].items():
            if not isinstance(key, str) or not isinstance(raw_module, dict):
                raise IacError("IAC_SNAPSHOT_INVALID",
                               {"modules": key})
            path = raw_module.get("path", key)
            module_name = raw_module.get("module_name")
            outputs = raw_module.get("outputs")
            if (not isinstance(path, str) or not isinstance(module_name, str)
                    or not module_name or not isinstance(outputs, dict)
                    or module_name in module_names):
                raise IacError("IAC_SNAPSHOT_INVALID",
                               {"modules": key})
            module_names.add(module_name)
            modules[key] = _ModuleState(
                key=key,
                path=path,
                module_name=module_name,
                outputs=copy.deepcopy(outputs),
                resources=(),
            )
            outputs_by_module[module_name] = copy.deepcopy(outputs)
            display_to_key[path] = key

        resources: dict[str, ResourceNode] = {}
        resources_by_module_lists: dict[str, list[ResourceNode]] = {
            key: [] for key in modules
        }
        for raw_node in state["resources"]:
            if isinstance(raw_node, ResourceNode):
                node = self._copy_node(raw_node)
            elif isinstance(raw_node, dict):
                try:
                    node = ResourceNode(
                        address=raw_node["address"],
                        kind=raw_node["kind"],
                        name=raw_node["name"],
                        module_path=raw_node["module_path"],
                        attributes=copy.deepcopy(raw_node["attributes"]),
                    )
                except (KeyError, TypeError) as exc:
                    raise IacError("IAC_SNAPSHOT_INVALID",
                                   {"resource": raw_node}) from exc
            else:
                raise IacError("IAC_SNAPSHOT_INVALID",
                               {"resource": raw_node})
            if (not all(isinstance(value, str) and value for value in (
                    node.address, node.kind, node.name, node.module_path))
                    or not isinstance(node.attributes, dict)
                    or node.address in resources):
                raise IacError("IAC_SNAPSHOT_INVALID",
                               {"resource": node.address})
            module_key = display_to_key.get(node.module_path)
            if module_key is None and node.module_path in modules:
                module_key = node.module_path
                display_to_key.setdefault(node.module_path, module_key)
            if module_key is None:
                raise IacError("IAC_SNAPSHOT_INVALID",
                               {"module_path": node.module_path})
            resources[node.address] = node
            resources_by_module_lists[module_key].append(node)

        if len(resources) > self.max_resources:
            raise IacError("IAC_CAPACITY_EXCEEDED",
                           {"limit": self.max_resources,
                            "attempted": len(resources)})

        resources_by_module: dict[str, tuple[ResourceNode, ...]] = {}
        for key, values in resources_by_module_lists.items():
            values.sort(key=lambda node: node.address)
            resources_by_module[key] = tuple(values)
            module = modules[key]
            modules[key] = _ModuleState(
                key=module.key,
                path=module.path,
                module_name=module.module_name,
                outputs=module.outputs,
                resources=resources_by_module[key],
            )

        waiver_map: dict[str, Waiver] = {}
        for raw_waiver in state["waivers"]:
            if isinstance(raw_waiver, Waiver):
                waiver = raw_waiver
            elif isinstance(raw_waiver, dict):
                try:
                    waiver = Waiver(
                        waiver_id=raw_waiver["waiver_id"],
                        rule_id=raw_waiver["rule_id"],
                        resource_pattern=raw_waiver["resource_pattern"],
                        expires_at=raw_waiver["expires_at"],
                        reason=raw_waiver["reason"],
                        approver=raw_waiver["approver"],
                    )
                except (KeyError, TypeError) as exc:
                    raise IacError("IAC_SNAPSHOT_INVALID",
                                   {"waiver": raw_waiver}) from exc
            else:
                raise IacError("IAC_SNAPSHOT_INVALID",
                               {"waiver": raw_waiver})
            if (not all(isinstance(value, str) and value.strip()
                        for value in (
                            waiver.waiver_id, waiver.rule_id,
                            waiver.resource_pattern, waiver.expires_at,
                            waiver.reason, waiver.approver))
                    or waiver.waiver_id in waiver_map):
                raise IacError("IAC_SNAPSHOT_INVALID",
                               {"waiver": waiver.waiver_id})
            self._parse_time(waiver.expires_at)
            waiver_map[waiver.waiver_id] = waiver

        cache: dict[tuple[str, str], _CacheEntry] = {}
        policy_sets: list[tuple[str, ...]] = []
        last_policy_sets: list[tuple[str, ...]] = []
        for raw_key, raw_entry in state["cache"].items():
            if not isinstance(raw_key, str) or not isinstance(raw_entry, dict):
                raise IacError("IAC_SNAPSHOT_INVALID", {"cache": raw_key})
            try:
                address = raw_entry["address"]
                version = raw_entry["policy_version"]
                policy_set = tuple(raw_entry["policy_set"])
                raw_findings = raw_entry["findings"]
            except (KeyError, TypeError) as exc:
                raise IacError("IAC_SNAPSHOT_INVALID",
                               {"cache": raw_key}) from exc
            if (not isinstance(address, str) or not isinstance(version, str)
                    or not all(isinstance(rule, str) for rule in policy_set)
                    or not isinstance(raw_findings, list)):
                raise IacError("IAC_SNAPSHOT_INVALID",
                               {"cache": raw_key})
            if raw_key != self._cache_key(address, version):
                raise IacError("IAC_SNAPSHOT_INVALID",
                               {"cache": raw_key})
            findings = []
            for raw_finding in raw_findings:
                if not isinstance(raw_finding, dict):
                    raise IacError("IAC_SNAPSHOT_INVALID",
                                   {"cache": raw_key})
                try:
                    evidence = tuple(
                        (pair[0], pair[1])
                        for pair in raw_finding["evidence"]
                    )
                    finding = Finding(
                        resource=raw_finding["resource"],
                        rule_id=raw_finding["rule_id"],
                        severity=raw_finding["severity"],
                        evidence=evidence,
                    )
                except (KeyError, TypeError, IndexError) as exc:
                    raise IacError("IAC_SNAPSHOT_INVALID",
                                   {"cache": raw_key}) from exc
                if (not all(isinstance(value, str) for value in (
                        finding.resource, finding.rule_id,
                        finding.severity))
                        or not all(
                            isinstance(pair, tuple) and len(pair) == 2
                            and all(isinstance(value, str) for value in pair)
                            for pair in finding.evidence
                        )):
                    raise IacError("IAC_SNAPSHOT_INVALID",
                                   {"cache": raw_key})
                findings.append(finding)
            cache[(address, version)] = _CacheEntry(
                policy_set, tuple(findings)
            )
            policy_sets.append(policy_set)
            if raw_entry.get("last_policy") is True:
                last_policy_sets.append(policy_set)

        last_policy_set = None
        last_policy_version = None
        candidates = last_policy_sets or policy_sets
        if candidates:
            counts: dict[tuple[str, ...], int] = {}
            for policy_set in candidates:
                counts[policy_set] = counts.get(policy_set, 0) + 1
            last_policy_set = max(
                counts, key=lambda item: (counts[item], item)
            )
            last_policy_version = self._policy_version(last_policy_set)

        return (
            modules,
            resources,
            resources_by_module,
            outputs_by_module,
            display_to_key,
            waiver_map,
            cache,
            stats,
            last_policy_set,
            last_policy_version,
        )
