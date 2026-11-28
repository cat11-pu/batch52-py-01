import ast
import copy
import threading

import pytest

import package_hook_auditor as pa


def write(tmp_path, name, text):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return str(path)


def auditor(**kwargs):
    return pa.PackageHookAuditor(**kwargs)


def test_audit_file_detects_process_execution(tmp_path):
    path = write(tmp_path, "setup.py",
                 "import subprocess\nsubprocess.check_call(['id'])\n")
    report = auditor().audit_file(path)
    assert isinstance(report, pa.AuditReport)
    assert report.path == path
    assert len(report.findings) == 1
    finding = report.findings[0]
    assert finding.rule == "process_exec"
    assert finding.weight == 40
    assert finding.reachability == 1.0
    assert finding.score == 40
    assert finding.lineno == 2
    assert finding.target == "subprocess.check_call"
    assert report.score == 40
    assert report.verdict == "MEDIUM"
    assert report.truncated is False


def test_audit_file_detects_dynamic_eval(tmp_path):
    path = write(tmp_path, "hook.py", "value = eval('1+1')\n")
    report = auditor().audit_file(path)
    assert [row.rule for row in report.findings] == ["dynamic_eval"]
    assert report.findings[0].weight == 25
    assert report.score == 25
    assert report.verdict == "LOW"


def test_audit_file_detects_network_fetch(tmp_path):
    path = write(
        tmp_path, "hook.py",
        "import urllib.request\nurllib.request.urlopen('http://x/i.sh')\n")
    report = auditor().audit_file(path)
    assert [row.rule for row in report.findings] == ["network_fetch"]
    assert report.score == 20
    assert report.verdict == "LOW"


def test_audit_file_detects_out_of_tree_write(tmp_path):
    path = write(tmp_path, "hook.py",
                 "open('/etc/cron.d/job', 'w').write('x')\n")
    report = auditor().audit_file(path)
    assert [row.rule for row in report.findings] == ["out_of_tree_write"]
    assert report.score == 30
    assert report.verdict == "LOW"


def test_audit_file_clean_source(tmp_path):
    hooks = auditor()
    assert hooks.verdict() == "UNKNOWN"
    report = hooks.audit_file(write(tmp_path, "hook.py",
                                    "value = 1\nprint(value)\n"))
    assert report.findings == ()
    assert report.score == 0
    assert report.verdict == "CLEAN"
    assert hooks.verdict() == "CLEAN"
    assert hooks.findings(path=None) == []
    assert hooks.stats()["clean"] == 1


def test_score_weights_and_cap():
    hooks = auditor()
    assert hooks.score([]) == 0
    assert hooks.score(["process_exec"]) == 40
    assert hooks.score(["process_exec", "process_exec", "process_exec"]) == 100
    assert hooks.score([{"rule": "network_fetch", "reachability": 0.5}]) == 10
    assert hooks.score([{"rule": "dynamic_eval"}, "out_of_tree_write"]) == 55


def test_score_rejects_unknown_rule_and_bad_chain():
    hooks = auditor()
    with pytest.raises(pa.HookAuditError) as exc:
        hooks.score(["unknown_rule"])
    assert exc.value.code == "HOOK_RULE_UNKNOWN"
    with pytest.raises(pa.HookAuditError) as chain:
        hooks.score("process_exec")
    assert chain.value.code == "HOOK_CHAIN_INVALID"
    with pytest.raises(pa.HookAuditError) as reach:
        hooks.score([{"rule": "process_exec", "reachability": 2.0}])
    assert reach.value.code == "HOOK_REACHABILITY_INVALID"


def test_audit_file_rejects_unparsable_sources(tmp_path):
    hooks = auditor()
    with pytest.raises(pa.HookAuditError) as syntax:
        hooks.audit_file(write(tmp_path, "broken.py", "def broken(:\n"))
    assert syntax.value.code == "HOOK_PARSE_ERROR"
    with pytest.raises(pa.HookAuditError) as missing:
        hooks.audit_file(str(tmp_path / "absent.py"))
    assert missing.value.code == "HOOK_FILE_ERROR"
    assert hooks.stats()["files_audited"] == 0


def test_audit_file_truncates_oversized_file(tmp_path):
    hooks = auditor(max_file_bytes=40)
    path = write(tmp_path, "big.py",
                 "# padding line that is quite long\nvalue = 1\n")
    report = hooks.audit_file(path)
    assert report.truncated is True
    assert report.reason == "file_too_large"
    assert report.verdict == "SUSPICIOUS"
    assert report.score == 100
    assert report.findings == ()
    assert hooks.stats()["truncated"] == 1


def test_audit_file_truncates_on_statement_limit(tmp_path):
    hooks = auditor(max_statements=3)
    path = write(tmp_path, "many.py", "a = 1\nb = 2\nc = 3\nd = 4\ne = 5\n")
    report = hooks.audit_file(path)
    assert report.truncated is True
    assert report.reason == "statement_limit"
    assert report.verdict == "SUSPICIOUS"
    assert report.score == 100
    assert hooks.stats()["truncated"] == 1


def test_audit_file_caches_by_content_hash(tmp_path):
    hooks = auditor()
    first_path = write(tmp_path, "one.py", "value = eval('2')\n")
    second_path = write(tmp_path, "two.py", "value = eval('2')\n")
    first = hooks.audit_file(first_path)
    second = hooks.audit_file(second_path)
    assert second.cached is True
    assert first.cached is False
    assert second.digest == first.digest
    assert len(first.digest) == 64
    int(first.digest, 16)
    assert second.score == first.score == 25
    assert hooks.stats()["files_audited"] == 1
    assert hooks.stats()["cache_hits"] == 1
    assert hooks.report(first_path).digest == first.digest


def test_walk_branches_lists_top_level_statements():
    hooks = auditor()
    module = ast.parse("x = 1\ny = 2\n")
    rows = hooks.walk_branches(module)
    assert [row.kind for row in rows] == ["assign", "assign"]
    assert [row.lineno for row in rows] == [1, 2]
    assert [row.reachability for row in rows] == [1.0, 1.0]
    with pytest.raises(pa.HookAuditError) as exc:
        hooks.walk_branches(None)
    assert exc.value.code == "HOOK_NODE_INVALID"


def test_snapshot_is_detached_and_restore_roundtrip(tmp_path):
    hooks = auditor()
    process_path = write(tmp_path, "a.py", "import os\nos.system('id')\n")
    eval_path = write(tmp_path, "b.py", "value = eval('3')\n")
    first = hooks.audit_file(process_path)
    hooks.audit_file(eval_path)
    state = hooks.snapshot()
    pristine = copy.deepcopy(state)
    assert set(pristine) == {"version", "reports", "counters"}

    state["reports"].clear()
    state["counters"]["files_audited"] = 99
    assert hooks.stats()["files_audited"] == 2
    assert hooks.stats()["findings"] == 2

    clone = auditor()
    clone.restore(pristine)
    assert clone.report(process_path).digest == first.digest
    assert clone.report(process_path).score == 40
    assert clone.stats()["files_audited"] == 2
    assert clone.stats()["findings"] == 2


def test_restore_rejects_malformed_state(tmp_path):
    hooks = auditor()
    hooks.audit_file(write(tmp_path, "a.py", "value = eval('3')\n"))
    bad_states = [
        None,
        {},
        {"version": 1, "reports": [], "counters": {}},
        {"version": 1, "reports": {}, "counters": []},
        {"version": 1, "reports": {}},
    ]
    for bad in bad_states:
        with pytest.raises(pa.HookAuditError) as exc:
            hooks.restore(bad)
        assert exc.value.code == "HOOK_SNAPSHOT_INVALID"
    assert hooks.stats()["files_audited"] == 1
    assert hooks.stats()["restores"] == 0


def test_concurrent_audits_share_cache_and_counters(tmp_path):
    hooks = auditor()
    errors = []
    barrier = threading.Barrier(6)

    def worker(index):
        try:
            source = ("import subprocess\n"
                      "subprocess.check_call(['id%d'])\n" % index)
            path = write(tmp_path, "worker%d.py" % index, source)
            barrier.wait(timeout=5)
            report = hooks.audit_file(path)
            if report.verdict != "MEDIUM":
                errors.append(report.verdict)
        except Exception as exc:  # pragma: no cover - surfaced through errors
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert hooks.stats()["files_audited"] == 6
    assert hooks.stats()["findings"] == 6
    assert hooks.stats()["medium"] == 6
