import copy
import threading

import pytest

import dmarc_alignment_evaluator as dm


def evaluator(**kwargs):
    return dm.DmarcAlignmentEvaluator(**kwargs)


def publish(ev, domain, spf=None, dmarc=None):
    return ev.publish(domain, spf=spf, dmarc=dmarc)


def message(**overrides):
    payload = {"from": "alice@example.com", "mail_from": "bounce@example.com",
               "ip": "198.51.100.7", "dkim_domains": [], "report_id": "R-1"}
    payload.update(overrides)
    return payload


def test_parse_spf_lists_mechanisms_qualifier_and_redirect():
    ev = evaluator()
    record = ev.parse_spf("v=spf1 ip4:198.51.100.7 include:_spf.example.net -all")
    assert record == dm.SpfRecord(mechanisms=("ip4:198.51.100.7",
                                              "include:_spf.example.net"),
                                  all_qualifier="-", redirect=None)
    redirected = ev.parse_spf("v=spf1 redirect=_spf.example.net")
    assert redirected.mechanisms == ()
    assert redirected.all_qualifier == "+"
    assert redirected.redirect == "_spf.example.net"
    empty = ev.parse_spf("v=spf1")
    assert (empty.mechanisms, empty.all_qualifier, empty.redirect) == ((), "+", None)


def test_parse_spf_rejects_malformed_records():
    ev = evaluator()
    for bad in ("", "spf1 -all", "v=spf2 ip4:198.51.100.7", "v=spf1 include:"):
        with pytest.raises(dm.DmarcError) as refused:
            ev.parse_spf(bad)
        assert refused.value.code == "DMARC_PARSE_ERROR"


def test_expand_spf_matches_ip4_and_falls_through_to_all():
    ev = evaluator()
    publish(ev, "example.com", spf="v=spf1 ip4:198.51.100.7 -all")
    hit = ev.expand_spf("example.com", "198.51.100.7")
    assert hit == dm.SpfResult("example.com", "198.51.100.7", "pass",
                               "ip4:198.51.100.7", "")
    miss = ev.expand_spf("example.com", "203.0.113.9")
    assert (miss.verdict, miss.matched, miss.reason) == ("fail", None, "")


def test_expand_spf_qualifier_controls_final_verdict():
    ev = evaluator()
    publish(ev, "soft.example", spf="v=spf1 ip4:198.51.100.7 ~all")
    publish(ev, "neutral.example", spf="v=spf1 ip4:198.51.100.7 ?all")
    publish(ev, "strict.example", spf="v=spf1 ip4:198.51.100.7 -all")
    assert ev.expand_spf("soft.example", "203.0.113.9").verdict == "softfail"
    assert ev.expand_spf("neutral.example", "203.0.113.9").verdict == "neutral"
    assert ev.expand_spf("strict.example", "203.0.113.9").verdict == "fail"


def test_expand_spf_follows_include_chain():
    ev = evaluator()
    publish(ev, "example.com", spf="v=spf1 include:_spf.example.net -all")
    publish(ev, "_spf.example.net", spf="v=spf1 include:_spf2.example.net -all")
    publish(ev, "_spf2.example.net", spf="v=spf1 ip4:203.0.113.5 -all")
    hit = ev.expand_spf("example.com", "203.0.113.5")
    assert (hit.verdict, hit.matched, hit.reason) == (
        "pass", "include:_spf.example.net", "")
    miss = ev.expand_spf("example.com", "198.51.100.1")
    assert (miss.verdict, miss.matched) == ("fail", None)


def test_expand_spf_follows_redirect():
    ev = evaluator()
    publish(ev, "example.com", spf="v=spf1 redirect=_spf.example.net")
    publish(ev, "_spf.example.net", spf="v=spf1 ip4:203.0.113.5 -all")
    hit = ev.expand_spf("example.com", "203.0.113.5")
    assert (hit.verdict, hit.matched, hit.reason) == (
        "pass", "redirect:_spf.example.net", "")
    miss = ev.expand_spf("example.com", "198.51.100.1")
    assert miss.verdict == "fail"


def test_expand_spf_missing_targets_are_permanent_errors():
    ev = evaluator()
    publish(ev, "example.com", spf="v=spf1 include:missing.example.net -all")
    broken = ev.expand_spf("example.com", "198.51.100.7")
    assert (broken.verdict, broken.matched, broken.reason) == (
        "permerror", None, "SPF_INCLUDE_ERROR")
    absent = ev.expand_spf("absent.example", "198.51.100.7")
    assert (absent.verdict, absent.matched, absent.reason) == (
        "permerror", None, "SPF_MISSING")


def test_expand_spf_malformed_record_is_permanent_error():
    ev = evaluator()
    publish(ev, "broken.example", spf="not-an-spf-record")
    out = ev.expand_spf("broken.example", "198.51.100.7")
    assert (out.verdict, out.reason) == ("permerror", "SPF_SYNTAX")


def test_check_alignment_normalizes_and_rejects_unknown_mode():
    ev = evaluator()
    assert ev.check_alignment("Example.COM", "example.com.", "relaxed") == \
        dm.AlignmentResult("example.com", "example.com", "relaxed", "pass", "")
    assert ev.check_alignment("example.com", "example.com", "strict").verdict == "pass"
    mismatch = ev.check_alignment("example.com", "example.net", "strict")
    assert (mismatch.verdict, mismatch.reason) == ("fail", "ALIGNMENT_MISMATCH")
    assert mismatch.mode == "strict"
    with pytest.raises(dm.DmarcError) as refused:
        ev.check_alignment("example.com", "example.com", "loose")
    assert refused.value.code == "DMARC_MODE_INVALID"


def test_evaluate_passes_when_spf_is_aligned():
    ev = evaluator()
    publish(ev, "example.com", spf="v=spf1 ip4:198.51.100.7 -all",
            dmarc="v=DMARC1; p=none; rua=mailto:dmarc@example.com")
    out = ev.evaluate(message())
    assert out.from_domain == "example.com"
    assert (out.verdict, out.reason) == ("pass", "")
    assert (out.policy, out.disposition) == ("none", "none")
    assert out.spf == dm.SpfResult("example.com", "198.51.100.7", "pass",
                                   "ip4:198.51.100.7", "")
    assert out.dkim is None
    assert out.report_key == "R-1"
    assert ev.stats()["dmarc_pass"] == 1


def test_evaluate_uses_dkim_alignment_when_spf_fails():
    ev = evaluator()
    publish(ev, "example.net", spf="v=spf1 ip4:198.51.100.7 -all",
            dmarc="v=DMARC1; p=quarantine")
    out = ev.evaluate(message(**{"from": "carol@example.net",
                                 "mail_from": "bounce@example.net",
                                 "ip": "203.0.113.9",
                                 "dkim_domains": ["example.net"],
                                 "report_id": "R-2"}))
    assert out.spf.verdict == "fail"
    assert out.dkim == dm.AlignmentResult("example.net", "example.net",
                                         "relaxed", "pass", "")
    assert (out.verdict, out.disposition) == ("pass", "none")
    assert out.report_key == "R-2"

    base = {"from": "carol@example.net", "mail_from": "bounce@example.net",
            "ip": "203.0.113.9", "dkim_domains": []}
    key = ev.report_key(base)
    assert len(key) == 16
    assert key == ev.report_key(dict(base, dkim_domains=["other.example"]))
    assert key != ev.report_key(dict(base, ip="198.51.100.9"))


def test_evaluate_failure_applies_policy_and_parses_record():
    ev = evaluator()
    publish(ev, "example.org", spf="v=spf1 ip4:198.51.100.7 -all",
            dmarc="v=DMARC1; p=reject; sp=quarantine; pct=50; "
                  "rua=mailto:agg@example.org")
    assert ev.record_for("example.org") == dm.DmarcRecord(
        "reject", "quarantine", 50, ("mailto:agg@example.org",))
    out = ev.evaluate(message(**{"from": "bob@example.org",
                                 "mail_from": "bounce@example.org",
                                 "ip": "203.0.113.9",
                                 "dkim_domains": [],
                                 "report_id": "R-3"}))
    assert out.spf.verdict == "fail"
    assert (out.verdict, out.reason) == ("fail", "DMARC_FAIL")
    assert (out.policy, out.disposition) == ("reject", "reject")


def test_evaluate_without_dmarc_record_reports_none():
    ev = evaluator()
    publish(ev, "other.example", spf="v=spf1 -all")
    assert ev.record_for("nodmarc.example") is None
    out = ev.evaluate(message(**{"from": "dave@nodmarc.example",
                                 "mail_from": "bounce@nodmarc.example",
                                 "report_id": "R-4"}))
    assert (out.verdict, out.reason) == ("none", "DMARC_MISSING")
    assert (out.policy, out.disposition) == ("none", "none")
    assert (out.spf.verdict, out.spf.reason) == ("permerror", "SPF_MISSING")
    assert ev.pending_reports() == ("R-4",)
    assert ev.stats()["dmarc_none"] == 1


def test_concurrent_evaluations_keep_each_report():
    ev = evaluator()
    publish(ev, "example.com", spf="v=spf1 ip4:198.51.100.7 -all",
            dmarc="v=DMARC1; p=none")
    results = []
    errors = []
    barrier = threading.Barrier(8)

    def worker(index):
        try:
            barrier.wait(timeout=5)
            results.append(ev.evaluate({
                "from": f"user{index}@example.com",
                "mail_from": f"bounce{index}@example.com",
                "ip": "198.51.100.7",
                "dkim_domains": [],
                "report_id": f"R-{index}",
            }))
        except Exception as exc:  # pragma: no cover - reported through errors
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker, args=(index,)) for index in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert len(results) == 8
    assert {item.verdict for item in results} == {"pass"}
    assert ev.stats()["evaluations"] == 8
    assert len(ev.pending_reports()) == 8
    assert list(ev.pending_reports()) == sorted(ev.pending_reports())


def test_snapshot_restore_and_invalid_state():
    ev = evaluator()
    publish(ev, "example.com", spf="v=spf1 ip4:198.51.100.7 -all",
            dmarc="v=DMARC1; p=none")
    ev.evaluate(message())

    state = ev.snapshot()
    pristine = copy.deepcopy(state)
    assert set(state) == {"version", "zones", "cache", "pending", "stats"}
    state["zones"].clear()
    state["stats"]["evaluations"] = 99
    assert ev.stats()["evaluations"] == 1
    assert ev.expand_spf("example.com", "198.51.100.7").verdict == "pass"

    clone = evaluator()
    clone.restore(pristine)
    assert clone.stats()["evaluations"] == 1
    assert clone.stats()["restores"] == 1
    assert clone.expand_spf("example.com", "198.51.100.7").verdict == "pass"
    assert clone.record_for("example.com").policy == "none"
    assert clone.pending_reports() == ("R-1",)

    bad_states = [
        {},
        {"version": 2, "zones": {}, "cache": {}, "pending": [], "stats": {}},
        {"version": 1, "zones": {}, "cache": {}, "pending": [],
         "stats": {"evaluations": 0}},
    ]
    for bad in bad_states:
        with pytest.raises(dm.DmarcError) as refused:
            clone.restore(bad)
        assert refused.value.code == "DMARC_SNAPSHOT_INVALID"
    assert clone.stats()["restores"] == 1
