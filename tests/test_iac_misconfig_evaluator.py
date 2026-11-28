import copy
import json
import threading

import pytest

import iac_misconfig_evaluator as im

NOW = "2026-11-28T00:00:00Z"
FUTURE = "2030-01-01T00:00:00Z"


def evaluator(**kwargs):
    return im.IacMisconfigEvaluator(**kwargs)


def bucket(name, acl="private", **extra):
    attributes = {"acl": acl}
    attributes.update(extra)
    return {"kind": "aws_s3_bucket", "name": name, "attributes": attributes}


def security_group(name, ingress):
    return {"kind": "aws_security_group", "name": name,
            "attributes": {"ingress": list(ingress)}}


def write_module(tmp_path, name, resources, outputs=None):
    path = tmp_path / f"{name}.json"
    path.write_text(json.dumps({"module": name, "resources": resources,
                                "outputs": outputs or {}}), encoding="utf-8")
    return str(path)


def test_load_module_builds_sorted_graph_and_stats(tmp_path):
    ev = evaluator()
    path = write_module(
        tmp_path, "storage",
        [bucket("logs", acl="public-read"), bucket("media", acl="private")],
        {"bucket_acl": "aws_s3_bucket.logs.acl"},
    )
    load = ev.load_module(path)
    assert load.path == path
    assert load.module_name == "storage"
    assert load.outputs == {"bucket_acl": "aws_s3_bucket.logs.acl"}
    assert [node.address for node in load.resources] == ["aws_s3_bucket.logs",
                                                         "aws_s3_bucket.media"]
    first = load.resources[0]
    assert (first.kind, first.name) == ("aws_s3_bucket", "logs")
    assert first.attributes == {"acl": "public-read"}
    assert [node.address for node in ev.graph()] == ["aws_s3_bucket.logs",
                                                     "aws_s3_bucket.media"]
    assert ev.stats() == {"modules": 1, "resources": 2, "evaluations": 0,
                          "reuses": 0, "waived_findings": 0, "restores": 0}


def test_load_module_rejects_missing_invalid_and_duplicate(tmp_path):
    ev = evaluator()
    with pytest.raises(im.IacError) as missing:
        ev.load_module(str(tmp_path / "absent.json"))
    assert missing.value.code == "IAC_LOAD_MISSING"

    broken = tmp_path / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    with pytest.raises(im.IacError) as invalid:
        ev.load_module(str(broken))
    assert invalid.value.code == "IAC_LOAD_INVALID"

    nameless = tmp_path / "nameless.json"
    nameless.write_text(json.dumps({"resources": []}), encoding="utf-8")
    with pytest.raises(im.IacError) as unnamed:
        ev.load_module(str(nameless))
    assert unnamed.value.code == "IAC_LOAD_INVALID"

    first = write_module(tmp_path, "storage", [bucket("logs")])
    second = write_module(tmp_path, "storage_copy", [bucket("logs", acl="public-read")])
    ev.load_module(first)
    with pytest.raises(im.IacError) as duplicate:
        ev.load_module(second)
    assert duplicate.value.code == "IAC_DUPLICATE_RESOURCE"
    assert [node.address for node in ev.graph()] == ["aws_s3_bucket.logs"]
    assert ev.stats()["modules"] == 1


def test_load_module_same_path_replaces_previous_graph(tmp_path):
    ev = evaluator()
    path = write_module(tmp_path, "storage", [bucket("logs")])
    ev.load_module(path)
    write_module(tmp_path, "storage", [bucket("logs", acl="public-read"),
                                       bucket("media")])
    reloaded = ev.load_module(path)
    assert [node.address for node in reloaded.resources] == ["aws_s3_bucket.logs",
                                                             "aws_s3_bucket.media"]
    assert reloaded.resources[0].attributes == {"acl": "public-read"}
    assert [node.address for node in ev.graph()] == ["aws_s3_bucket.logs",
                                                     "aws_s3_bucket.media"]
    assert ev.stats()["modules"] == 1
    assert ev.stats()["resources"] == 2


def test_resolve_ref_follows_output_and_attribute_chain(tmp_path):
    ev = evaluator()
    ev.load_module(write_module(
        tmp_path, "storage", [bucket("logs", acl="public-read")],
        {"bucket_acl": "aws_s3_bucket.logs.acl"},
    ))
    via_output = ev.resolve_ref("module.storage.bucket_acl")
    assert via_output == im.RefValue(expr="module.storage.bucket_acl",
                                     status="resolved", value="public-read")
    direct = ev.resolve_ref("aws_s3_bucket.logs.acl")
    assert direct.status == "resolved"
    assert direct.value == "public-read"
    with pytest.raises(im.IacError) as bad:
        ev.resolve_ref("   ")
    assert bad.value.code == "IAC_REF_INVALID"


def test_evaluate_flags_public_buckets(tmp_path):
    ev = evaluator()
    ev.load_module(write_module(tmp_path, "storage", [
        bucket("logs", acl="public-read"),
        bucket("media", acl="public-read-write"),
        bucket("archive", acl="private"),
    ]))
    result = ev.evaluate(["s3_public_acl"])
    assert result.policy_version == "s3_public_acl"
    assert result.evaluated == 3
    assert result.waived == 0
    assert result.findings == (
        im.Finding("aws_s3_bucket.logs", "s3_public_acl", "critical",
                   (("acl", "public-read"),)),
        im.Finding("aws_s3_bucket.media", "s3_public_acl", "critical",
                   (("acl", "public-read-write"),)),
    )
    assert result.compliant == ("aws_s3_bucket.archive",)


def test_evaluate_encryption_and_logging_rules(tmp_path):
    ev = evaluator()
    ev.load_module(write_module(tmp_path, "storage", [
        {"kind": "aws_s3_bucket", "name": "keep",
         "attributes": {"acl": "private", "server_side_encryption": "AES256",
                        "access_logging": "enabled"}},
        {"kind": "aws_s3_bucket", "name": "temp",
         "attributes": {"acl": "private", "access_logging": "disabled"}},
    ]))
    result = ev.evaluate(["s3_logging", "s3_encryption"])
    assert result.findings == (
        im.Finding("aws_s3_bucket.temp", "s3_encryption", "high",
                   (("server_side_encryption", ""),)),
        im.Finding("aws_s3_bucket.temp", "s3_logging", "low",
                   (("access_logging", "disabled"),)),
    )
    assert result.compliant == ("aws_s3_bucket.keep",)
    assert result.policy_version == "s3_encryption|s3_logging"


def test_evaluate_security_group_admin_ports(tmp_path):
    ev = evaluator()
    ev.load_module(write_module(tmp_path, "network", [
        security_group("edge", ["0.0.0.0/0:443", "0.0.0.0/0:22",
                                "10.0.0.0/8:5432", "0.0.0.0/0:3389"]),
        security_group("web", ["0.0.0.0/0:443"]),
    ]))
    result = ev.evaluate(["sg_public_admin"])
    assert result.evaluated == 2
    assert result.findings == (
        im.Finding("aws_security_group.edge", "sg_public_admin", "high",
                   (("ingress", "0.0.0.0/0:22"), ("ingress", "0.0.0.0/0:3389"))),
    )
    assert result.compliant == ("aws_security_group.web",)


def test_evaluate_policy_selection_and_version(tmp_path):
    ev = evaluator()
    ev.load_module(write_module(tmp_path, "storage", [
        bucket("logs", acl="public-read", access_logging="enabled"),
    ]))
    result = ev.evaluate(["s3_public_acl", "s3_public_acl", "s3_logging"])
    assert result.policy_version == "s3_logging|s3_public_acl"
    assert [finding.rule_id for finding in result.findings] == ["s3_public_acl"]
    assert result.evaluated == 1


def test_evaluate_rejects_empty_and_unknown_policy_set(tmp_path):
    ev = evaluator()
    ev.load_module(write_module(tmp_path, "storage", [bucket("logs")]))
    with pytest.raises(im.IacError) as unknown:
        ev.evaluate(["s3_public_acl", "no_such_rule"])
    assert unknown.value.code == "IAC_POLICY_UNKNOWN"
    with pytest.raises(im.IacError) as empty:
        ev.evaluate([])
    assert empty.value.code == "IAC_POLICY_EMPTY"
    assert ev.stats()["evaluations"] == 0


def test_evaluate_ordering_and_unsupported_kinds(tmp_path):
    ev = evaluator()
    ev.load_module(write_module(tmp_path, "mixed", [
        bucket("zeta", acl="public-read"),
        bucket("alpha", acl="public-read"),
        {"kind": "aws_iam_role", "name": "runner", "attributes": {"acl": "public-read"}},
    ]))
    result = ev.evaluate(["s3_public_acl"])
    assert [finding.resource for finding in result.findings] == ["aws_s3_bucket.alpha",
                                                                 "aws_s3_bucket.zeta"]
    assert result.evaluated == 2
    assert result.compliant == ()
    assert ev.stats()["evaluations"] == 1


def test_waiver_suppresses_matching_finding(tmp_path):
    ev = evaluator()
    ev.load_module(write_module(tmp_path, "storage", [
        bucket("logs", acl="public-read"),
        bucket("media", acl="public-read"),
    ]))
    waiver = ev.add_waiver("W-9", rule_id="s3_public_acl",
                           resource_pattern="aws_s3_bucket.logs",
                           expires_at=FUTURE, reason="owner approved",
                           approver="alice")
    assert waiver == im.Waiver("W-9", "s3_public_acl", "aws_s3_bucket.logs",
                               FUTURE, "owner approved", "alice")
    result = ev.evaluate(["s3_public_acl"], now=NOW)
    assert [finding.resource for finding in result.findings] == ["aws_s3_bucket.media"]
    assert result.waived == 1
    assert ev.stats()["waived_findings"] == 1
    assert [item.waiver_id for item in ev.waivers()] == ["W-9"]


def test_waiver_validation_and_duplicate_id(tmp_path):
    ev = evaluator()
    ev.load_module(write_module(tmp_path, "storage", [bucket("logs")]))
    invalid_requests = [
        dict(rule_id="s3_public_acl", resource_pattern="*", expires_at=FUTURE,
             reason="", approver="alice"),
        dict(rule_id="", resource_pattern="*", expires_at=FUTURE,
             reason="ok", approver="alice"),
        dict(rule_id="s3_public_acl", resource_pattern="", expires_at=FUTURE,
             reason="ok", approver="alice"),
        dict(rule_id="s3_public_acl", resource_pattern="*", expires_at="",
             reason="ok", approver="alice"),
        dict(rule_id="s3_public_acl", resource_pattern="*", expires_at=FUTURE,
             reason="ok", approver=""),
    ]
    for request in invalid_requests:
        with pytest.raises(im.IacError) as refused:
            ev.add_waiver("W-1", **request)
        assert refused.value.code == "IAC_WAIVER_INVALID"
    ev.add_waiver("W-1", rule_id="s3_public_acl", resource_pattern="*",
                  expires_at=FUTURE, reason="ok", approver="alice")
    with pytest.raises(im.IacError) as duplicate:
        ev.add_waiver("W-1", rule_id="s3_public_acl", resource_pattern="*",
                      expires_at=FUTURE, reason="ok", approver="alice")
    assert duplicate.value.code == "IAC_WAIVER_EXISTS"
    assert len(ev.waivers()) == 1


def test_reevaluate_only_recomputes_changed_modules(tmp_path):
    ev = evaluator()
    storage = write_module(tmp_path, "storage", [bucket("logs", acl="public-read")])
    network = write_module(tmp_path, "network", [security_group("web", ["0.0.0.0/0:22"])])
    ev.load_module(storage)
    ev.load_module(network)
    ev.evaluate(["s3_public_acl", "sg_public_admin"])

    write_module(tmp_path, "storage", [bucket("logs", acl="private")])
    ev.load_module(storage)
    report = ev.reevaluate([storage])
    assert report.reevaluated == ("aws_s3_bucket.logs",)
    assert report.reused == ("aws_security_group.web",)
    assert report.findings == (
        im.Finding("aws_security_group.web", "sg_public_admin", "high",
                   (("ingress", "0.0.0.0/0:22"),)),
    )
    assert ev.stats()["reuses"] == 1
    assert ev.stats()["evaluations"] == 1


def test_concurrent_evaluations_are_consistent(tmp_path):
    ev = evaluator()
    ev.load_module(write_module(tmp_path, "storage", [
        bucket(f"b{index:02d}", acl="public-read" if index % 2 else "private")
        for index in range(8)
    ]))
    results = []
    errors = []
    barrier = threading.Barrier(6)

    def worker():
        try:
            barrier.wait(timeout=5)
            results.append(ev.evaluate(["s3_public_acl", "s3_encryption"]))
        except Exception as exc:  # pragma: no cover - reported through errors
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert len(results) == 6
    baseline = results[0]
    for other in results[1:]:
        assert other.findings == baseline.findings
        assert other.evaluated == baseline.evaluated
    assert ev.stats()["evaluations"] == 6


def test_snapshot_restore_and_invalid_state(tmp_path):
    ev = evaluator()
    path = write_module(tmp_path, "storage", [bucket("logs", acl="public-read")])
    ev.load_module(path)
    ev.add_waiver("W-1", rule_id="s3_public_acl", resource_pattern="*",
                  expires_at=FUTURE, reason="ok", approver="alice")
    ev.evaluate(["s3_public_acl"], now=NOW)

    state = ev.snapshot()
    pristine = copy.deepcopy(state)
    assert set(state) == {"version", "modules", "resources", "waivers", "cache", "stats"}
    state["resources"].clear()
    state["stats"]["evaluations"] = 99
    assert ev.stats()["evaluations"] == 1
    assert [node.address for node in ev.graph()] == ["aws_s3_bucket.logs"]
    assert ev.evaluate(["s3_public_acl"], now=NOW).waived == 1

    clone = evaluator()
    clone.restore(pristine)
    assert [node.address for node in clone.graph()] == ["aws_s3_bucket.logs"]
    assert [item.waiver_id for item in clone.waivers()] == ["W-1"]
    assert clone.stats()["evaluations"] == 1
    assert clone.stats()["restores"] == 1
    assert clone.evaluate(["s3_public_acl"], now=NOW).waived == 1

    bad_states = [
        {},
        {"version": 2, "modules": {}, "resources": [], "waivers": [], "cache": {},
         "stats": {}},
        {"version": 1, "modules": {}, "resources": [], "waivers": [], "cache": {},
         "stats": {"evaluations": 0}},
    ]
    for bad in bad_states:
        with pytest.raises(im.IacError) as refused:
            clone.restore(bad)
        assert refused.value.code == "IAC_SNAPSHOT_INVALID"
    assert clone.stats()["restores"] == 1
