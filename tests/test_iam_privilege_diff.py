import copy
import threading

import pytest

import iam_privilege_diff as iv

ACTIONS = ("ec2:DescribeInstances", "s3:DeleteObject", "s3:GetObject",
           "s3:PutObject")
RESOURCES = ("arn:aws:s3:::b/a", "arn:aws:s3:::b/c", "arn:aws:s3:::other/x")


def engine(**kwargs):
    kwargs.setdefault("action_universe", ACTIONS)
    kwargs.setdefault("resource_universe", RESOURCES)
    return iv.IamPrivilegeDiff(**kwargs)


def allow(actions, resources, **extra):
    statement = {"Effect": "Allow", "Action": list(actions),
                 "Resource": list(resources)}
    statement.update(extra)
    return statement


def deny(actions, resources):
    return {"Effect": "Deny", "Action": list(actions),
            "Resource": list(resources)}


def policy(*statements, version="2012-10-17"):
    return {"Version": version, "Statement": list(statements)}


def test_parse_policy_normalizes_and_hashes():
    aud = engine()
    doc = policy(allow(["s3:GetObject"], ["arn:aws:s3:::b/*"]),
                 deny(["s3:DeleteObject"], ["*"]))
    version = aud.parse_policy(doc)
    assert isinstance(version, iv.PolicyVersion)
    assert version.version == "2012-10-17"
    assert len(version.statements) == 2
    assert version.statements[0]["Effect"] == "Allow"
    assert version.statements[1]["Effect"] == "Deny"
    assert len(version.digest) == 64
    assert version.digest == aud.parse_policy(copy.deepcopy(doc)).digest
    other = aud.parse_policy(policy(allow(["s3:GetObject"],
                                          ["arn:aws:s3:::b/a"])))
    assert other.digest != version.digest
    assert aud.stats()["policies"] == 3


def test_parse_policy_rejects_malformed_documents():
    aud = engine()
    bad = [
        None,
        {},
        {"Version": "2012-10-17"},
        {"Version": "", "Statement": [allow(["s3:GetObject"], ["*"])]},
        {"Version": "2012-10-17", "Statement": []},
        {"Version": "2012-10-17", "Statement": {}},
        {"Version": "2012-10-17", "Statement": [
            {"Effect": "Maybe", "Action": ["s3:GetObject"], "Resource": "*"}]},
        {"Version": "2012-10-17", "Statement": [
            {"Effect": "Allow", "Action": [], "Resource": "*"}]},
        {"Version": "2012-10-17", "Statement": [
            {"Effect": "Allow", "Action": ["s3:GetObject"]}]},
    ]
    for doc in bad:
        with pytest.raises(iv.IamDiffError) as exc:
            aud.parse_policy(doc)
        assert exc.value.code == "IAM_POLICY_INVALID"
    assert aud.stats()["policies"] == 0


def test_statement_limit_is_enforced():
    aud = engine(max_statements=2)
    doc = policy(allow(["s3:GetObject"], ["*"]),
                 allow(["s3:PutObject"], ["*"]),
                 allow(["s3:DeleteObject"], ["*"]))
    with pytest.raises(iv.IamDiffError) as exc:
        aud.parse_policy(doc)
    assert exc.value.code == "IAM_POLICY_LIMIT"
    assert aud.stats()["policies"] == 0


def test_expand_matches_prefix_wildcards():
    aud = engine()
    assert aud.expand("s3:GetObject", ACTIONS) == ("s3:GetObject",)
    assert aud.expand("s3:Get*", ACTIONS) == ("s3:GetObject",)
    assert aud.expand("s3:*", ACTIONS) == ("s3:DeleteObject", "s3:GetObject",
                                           "s3:PutObject")
    assert aud.expand("*", ACTIONS) == tuple(sorted(ACTIONS))
    assert aud.expand_actions("ec2:*") == ("ec2:DescribeInstances",)
    assert aud.expand_actions("s3:Put*") == ("s3:PutObject",)


def test_expand_rejects_bad_patterns_and_universes():
    aud = engine()
    for pattern in ("", None, 5):
        with pytest.raises(iv.IamDiffError) as exc:
            aud.expand(pattern, ACTIONS)
        assert exc.value.code == "IAM_PATTERN_INVALID"
    with pytest.raises(iv.IamDiffError) as exc:
        aud.expand("*", ["s3:GetObject", 5])
    assert exc.value.code == "IAM_UNIVERSE_INVALID"


def test_expand_resources_over_resource_universe():
    aud = engine()
    assert aud.expand_resources("arn:aws:s3:::b/*") == ("arn:aws:s3:::b/a",
                                                        "arn:aws:s3:::b/c")
    assert aud.expand_resources("arn:aws:s3:::other/*") == (
        "arn:aws:s3:::other/x",
    )
    assert aud.expand_resources("arn:aws:s3:::b/a") == ("arn:aws:s3:::b/a",)


def test_effective_returns_sorted_action_resource_pairs():
    aud = engine()
    version = aud.parse_policy(policy(allow(["s3:GetObject"],
                                             ["arn:aws:s3:::b/*"])))
    assert aud.effective(version) == (
        ("s3:GetObject", "arn:aws:s3:::b/a"),
        ("s3:GetObject", "arn:aws:s3:::b/c"),
    )


def test_effective_unions_statements_without_duplicates():
    aud = engine()
    version = aud.parse_policy(policy(
        allow(["s3:GetObject"], ["arn:aws:s3:::b/*"]),
        allow(["s3:Get*"], ["arn:aws:s3:::b/a"]),
    ))
    assert aud.effective(version) == (
        ("s3:GetObject", "arn:aws:s3:::b/a"),
        ("s3:GetObject", "arn:aws:s3:::b/c"),
    )


def test_diff_reports_added_privileges():
    aud = engine()
    old = aud.parse_policy(policy(allow(["s3:GetObject"],
                                        ["arn:aws:s3:::b/*"])))
    new = aud.parse_policy(policy(allow(["s3:GetObject", "s3:PutObject"],
                                        ["arn:aws:s3:::b/*"])))
    out = aud.diff(old, new)
    assert isinstance(out, iv.PrivilegeDiff)
    assert out.added == (("s3:PutObject", "arn:aws:s3:::b/a"),
                         ("s3:PutObject", "arn:aws:s3:::b/c"))
    assert out.removed == ()
    assert out.verdict == "expanded"
    assert out.cached is False
    assert (out.old_digest, out.new_digest) == (old.digest, new.digest)
    assert aud.verdict() == "expanded"


def test_diff_reports_unchanged_and_narrowed():
    aud = engine()
    base_doc = policy(allow(["s3:GetObject", "s3:PutObject"],
                            ["arn:aws:s3:::b/*"]))
    base = aud.parse_policy(base_doc)
    unchanged = aud.diff(base, aud.parse_policy(copy.deepcopy(base_doc)))
    assert unchanged.added == ()
    assert unchanged.removed == ()
    assert unchanged.verdict == "unchanged"

    narrow = aud.parse_policy(policy(allow(["s3:GetObject"],
                                           ["arn:aws:s3:::b/*"])))
    narrowed = aud.diff(base, narrow)
    assert narrowed.added == ()
    assert narrowed.removed == (("s3:PutObject", "arn:aws:s3:::b/a"),
                                ("s3:PutObject", "arn:aws:s3:::b/c"))
    assert narrowed.verdict == "narrowed"
    assert aud.verdict() == "narrowed"


def test_diff_reports_mixed_changes():
    aud = engine()
    old = aud.parse_policy(policy(allow(["s3:GetObject"],
                                        ["arn:aws:s3:::b/*"])))
    new = aud.parse_policy(policy(allow(["s3:PutObject"],
                                        ["arn:aws:s3:::b/*"])))
    out = aud.diff(old, new)
    assert out.added == (("s3:PutObject", "arn:aws:s3:::b/a"),
                         ("s3:PutObject", "arn:aws:s3:::b/c"))
    assert out.removed == (("s3:GetObject", "arn:aws:s3:::b/a"),
                           ("s3:GetObject", "arn:aws:s3:::b/c"))
    assert out.verdict == "mixed"


def test_diff_is_cached_by_version_pair():
    aud = engine()
    old = aud.parse_policy(policy(allow(["s3:GetObject"],
                                        ["arn:aws:s3:::b/*"])))
    new = aud.parse_policy(policy(allow(["s3:PutObject"],
                                        ["arn:aws:s3:::b/*"])))
    first = aud.diff(old, new)
    second = aud.diff(old, new)
    assert first.cached is False
    assert second.cached is True
    assert second.added == first.added
    assert second.removed == first.removed
    assert second.verdict == first.verdict
    assert aud.stats() == {"policies": 2, "diffs": 2, "cache_hits": 1}


def test_snapshot_is_detached_and_restore_roundtrips():
    aud = engine()
    old = aud.parse_policy(policy(allow(["s3:GetObject"],
                                        ["arn:aws:s3:::b/*"])))
    new = aud.parse_policy(policy(allow(["s3:PutObject"],
                                        ["arn:aws:s3:::b/*"])))
    aud.diff(old, new)
    state = aud.snapshot()
    pristine = copy.deepcopy(state)
    assert set(pristine) == {"version", "cache", "stats"}

    state["cache"].clear()
    state["stats"]["diffs"] = 99
    assert aud.stats()["diffs"] == 1
    assert aud.diff(old, new).cached is True

    clone = engine()
    clone.restore(pristine)
    assert clone.stats() == {"policies": 2, "diffs": 1, "cache_hits": 0}
    assert clone.diff(old, new).cached is True
    assert clone.verdict() == "expanded"


def test_restore_rejects_malformed_state_and_keeps_live_data():
    aud = engine()
    old = aud.parse_policy(policy(allow(["s3:GetObject"],
                                        ["arn:aws:s3:::b/*"])))
    new = aud.parse_policy(policy(allow(["s3:PutObject"],
                                        ["arn:aws:s3:::b/*"])))
    aud.diff(old, new)
    bad_states = [
        None,
        {},
        {"version": 2, "cache": {}, "stats": {}},
        {"version": 1, "cache": [], "stats": {}},
        {"version": 1, "cache": {}, "stats": {"diffs": 1}},
    ]
    for bad in bad_states:
        with pytest.raises(iv.IamDiffError) as exc:
            aud.restore(bad)
        assert exc.value.code == "IAM_SNAPSHOT_INVALID"
    assert aud.stats()["diffs"] == 1
    assert aud.diff(old, new).cached is True


def test_concurrent_diffs_do_not_lose_counts():
    aud = engine()
    total = 8
    pairs = []
    for index in range(total):
        old_doc = policy(allow(["s3:GetObject"], ["arn:aws:s3:::b/*"],
                               Sid=f"old-{index}"))
        new_doc = policy(allow(["s3:GetObject", "s3:PutObject"],
                               ["arn:aws:s3:::b/*"], Sid=f"new-{index}"))
        pairs.append((aud.parse_policy(old_doc), aud.parse_policy(new_doc)))

    errors = []
    barrier = threading.Barrier(total)

    def worker(pair):
        try:
            barrier.wait(timeout=5)
            out = aud.diff(pair[0], pair[1])
            assert out.verdict == "expanded"
            assert len(out.added) == 2
        except Exception as exc:  # pragma: no cover - surfaced through errors
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker, args=(pair,)) for pair in pairs]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert aud.stats()["policies"] == total * 2
    assert aud.stats()["diffs"] == total
    assert aud.stats()["cache_hits"] == 0
