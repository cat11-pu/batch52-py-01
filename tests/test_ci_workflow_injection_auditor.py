import copy
import json
import threading

import pytest

import ci_workflow_injection_auditor as ca

DIRECT_RUN = 'echo "${{ github.event.pull_request.title }}"'


def auditor(**kwargs):
    return ca.CiWorkflowAuditor(**kwargs)


def workflow_doc(steps, *, name="ci", on="push", permissions=None):
    doc = {"name": name, "on": on, "jobs": {"build": {"steps": steps}}}
    if permissions is not None:
        doc["permissions"] = permissions
    return doc


def test_parse_document_normalizes_triggers_and_permissions():
    aud = auditor()
    wf = aud.parse_document({
        "name": "ci",
        "on": ["push", "pull_request"],
        "permissions": {"contents": "read", "issues": "write"},
        "jobs": {"build": {"steps": [
            {"run": "echo ok"},
            {"uses": "actions/checkout@v4", "with": {"ref": "main"}},
        ]}},
    })
    assert isinstance(wf, ca.Workflow)
    assert wf.name == "ci"
    assert wf.triggers == ("pull_request", "push")
    assert wf.permissions == {"contents": "read", "issues": "write"}
    assert list(wf.jobs) == ["build"]
    assert len(wf.jobs["build"]) == 2
    assert len(wf.digest) == 64
    assert aud.stats()["parsed"] == 1


def test_parse_document_rejects_malformed_documents():
    aud = auditor()
    bad = [
        None,
        [],
        {},
        {"name": "", "on": "push", "jobs": {"build": {"steps": []}}},
        {"name": "x", "on": "push", "jobs": {}},
        {"name": "x", "on": 5, "jobs": {"build": {"steps": []}}},
        {"name": "x", "on": "push", "jobs": {"build": {"steps": "nope"}}},
        {"name": "x", "on": "push", "jobs": {"build": {"steps": [{"run": 5}]}}},
        {"name": "x", "on": "push", "jobs": {"build": {"steps": [{"uses": 5}]}}},
        {"name": "x", "on": "push", "permissions": {"contents": "admin"},
         "jobs": {"build": {"steps": []}}},
    ]
    for doc in bad:
        with pytest.raises(ca.CiAuditError) as exc:
            aud.parse_document(doc)
        assert exc.value.code == "CI_WORKFLOW_INVALID"
    assert aud.stats()["parsed"] == 0


def test_parse_workflow_reads_file_and_reports_io_errors(tmp_path):
    aud = auditor()
    payload = workflow_doc([{"run": "echo ok"}])
    good = tmp_path / "workflow.json"
    good.write_text(json.dumps(payload), encoding="utf-8")
    wf = aud.parse_workflow(str(good))
    assert wf.name == "ci"
    assert wf.triggers == ("push",)

    with pytest.raises(ca.CiAuditError) as missing:
        aud.parse_workflow(str(tmp_path / "absent.json"))
    assert missing.value.code == "CI_WORKFLOW_UNREADABLE"

    broken = tmp_path / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    with pytest.raises(ca.CiAuditError) as invalid:
        aud.parse_workflow(str(broken))
    assert invalid.value.code == "CI_WORKFLOW_INVALID"
    assert aud.stats()["parsed"] == 1


def test_step_limit_is_enforced():
    aud = auditor(max_steps_per_job=2)
    steps = [{"run": "echo 1"}, {"run": "echo 2"}, {"run": "echo 3"}]
    with pytest.raises(ca.CiAuditError) as exc:
        aud.parse_document(workflow_doc(steps))
    assert exc.value.code == "CI_STEP_LIMIT"
    assert aud.stats()["parsed"] == 0


def test_classify_sink_distinguishes_direct_and_clean():
    aud = auditor()
    assert aud.classify_sink({"run": DIRECT_RUN}) == "direct"
    assert aud.classify_sink({"run": "echo hello"}) == "clean"
    assert aud.classify_sink({"uses": "actions/checkout@v4"}) == "clean"
    for node in (None, "run", {}):
        with pytest.raises(ca.CiAuditError) as exc:
            aud.classify_sink(node)
        assert exc.value.code == "CI_NODE_INVALID"


def test_untrusted_contexts_covers_pull_request_fields():
    aud = auditor()
    contexts = aud.untrusted_contexts()
    assert isinstance(contexts, tuple)
    assert len(contexts) >= 6
    assert list(contexts) == sorted(contexts)
    assert "github.event.pull_request.title" in contexts
    assert "github.event.issue.body" in contexts
    assert all(item.startswith("github.") for item in contexts)


def test_find_sinks_reports_direct_run_expression():
    aud = auditor()
    wf = aud.parse_document(workflow_doc([
        {"run": "echo safe"},
        {"run": DIRECT_RUN},
    ]))
    findings = aud.find_sinks(wf)
    assert len(findings) == 1
    finding = findings[0]
    assert finding.rule == "injection/direct"
    assert finding.job == "build"
    assert finding.step == 1
    assert finding.sink == "run"
    assert finding.expressions == ("github.event.pull_request.title",)


def test_find_sinks_ignores_trusted_contexts():
    aud = auditor()
    wf = aud.parse_document(workflow_doc([
        {"run": 'echo "${{ secrets.REGISTRY_TOKEN }}"'},
        {"run": 'echo "${{ github.event.pull_request.number }}"'},
    ]))
    assert aud.find_sinks(wf) == ()


def test_find_sinks_dedupes_repeated_expression():
    aud = auditor()
    wf = aud.parse_document(workflow_doc([
        {"run": DIRECT_RUN + " && " + DIRECT_RUN},
    ]))
    findings = aud.find_sinks(wf)
    assert len(findings) == 1
    assert findings[0].expressions == ("github.event.pull_request.title",)


def test_audit_verdict_high_for_direct_and_none_for_clean():
    aud = auditor()
    risky = aud.parse_document(workflow_doc([{"run": DIRECT_RUN}]))
    report = aud.audit(risky)
    assert isinstance(report, ca.AuditReport)
    assert report.workflow == "ci"
    assert report.digest == risky.digest
    assert report.verdict == "high"
    assert report.cached is False
    assert len(report.findings) == 1
    assert aud.verdict() == "high"

    clean = aud.parse_document(workflow_doc([{"run": "echo safe"}], name="clean"))
    clean_report = aud.audit(clean)
    assert clean_report.verdict == "none"
    assert clean_report.findings == ()
    assert aud.verdict() == "none"


def test_audit_is_cached_by_digest():
    aud = auditor()
    doc = workflow_doc([{"run": DIRECT_RUN}])
    first = aud.audit(aud.parse_document(doc))
    second = aud.audit(aud.parse_document(doc))
    assert first.cached is False
    assert second.cached is True
    assert second.findings == first.findings
    assert second.verdict == first.verdict
    assert aud.stats()["audits"] == 2
    assert aud.stats()["cache_hits"] == 1
    assert aud.stats()["findings"] == 1


def test_stats_shape_after_audits():
    aud = auditor()
    assert aud.stats() == {"audits": 0, "parsed": 0, "findings": 0,
                           "cache_hits": 0}
    aud.audit(aud.parse_document(workflow_doc([{"run": DIRECT_RUN}])))
    assert aud.stats() == {"audits": 1, "parsed": 1, "findings": 1,
                           "cache_hits": 0}


def test_snapshot_is_detached_and_restore_roundtrips():
    aud = auditor()
    wf = aud.parse_document(workflow_doc([{"run": DIRECT_RUN}]))
    aud.audit(wf)
    state = aud.snapshot()
    pristine = copy.deepcopy(state)
    assert set(pristine) == {"version", "cache", "stats"}

    state["cache"].clear()
    state["stats"]["audits"] = 99
    assert aud.stats()["audits"] == 1
    assert aud.audit(wf).cached is True

    clone = auditor()
    clone.restore(pristine)
    assert clone.stats() == {"audits": 1, "parsed": 1, "findings": 1,
                             "cache_hits": 0}
    cached = clone.audit(wf)
    assert cached.cached is True
    assert cached.verdict == "high"


def test_restore_rejects_malformed_state_and_keeps_live_data():
    aud = auditor()
    wf = aud.parse_document(workflow_doc([{"run": DIRECT_RUN}]))
    aud.audit(wf)
    bad_states = [
        None,
        {},
        {"version": 2, "cache": {}, "stats": {}},
        {"version": 1, "cache": [], "stats": {}},
        {"version": 1, "cache": {}, "stats": {"audits": 1}},
    ]
    for bad in bad_states:
        with pytest.raises(ca.CiAuditError) as exc:
            aud.restore(bad)
        assert exc.value.code == "CI_SNAPSHOT_INVALID"
    assert aud.stats()["audits"] == 1
    assert aud.audit(wf).cached is True


def test_concurrent_audits_share_rules_and_cache():
    aud = auditor()
    workflows = [
        aud.parse_document(workflow_doc([{"run": DIRECT_RUN}], name=f"ci-{index}"))
        for index in range(8)
    ]
    errors = []
    barrier = threading.Barrier(len(workflows))

    def worker(workflow):
        try:
            barrier.wait(timeout=5)
            report = aud.audit(workflow)
            assert report.verdict == "high"
            assert len(report.findings) == 1
        except Exception as exc:  # pragma: no cover - surfaced through errors
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker, args=(wf,)) for wf in workflows]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert aud.stats()["parsed"] == 8
    assert aud.stats()["audits"] == 8
    assert aud.stats()["findings"] == 8
    assert aud.stats()["cache_hits"] == 0
