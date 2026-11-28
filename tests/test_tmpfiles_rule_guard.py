import copy

import pytest

import tmpfiles_rule_guard as tg


def guard(**kwargs):
    return tg.TmpfilesRuleGuard(**kwargs)


def changes(result):
    return [(change.path, change.action) for change in result]


def empty_stats(**overrides):
    counters = {"nodes": 0, "runs": 0, "removed": 0, "created": 0, "adjusted": 0,
                "skipped": 0, "restores": 0}
    counters.update(overrides)
    return counters


def node_dict(path, kind="file", owner=0, mode=0o644, age_seconds=0,
              mount_id=0, size=0):
    return {"path": path, "kind": kind, "owner": owner, "mode": mode,
            "age_seconds": age_seconds, "mount_id": mount_id, "size": size}


def test_parse_age_units():
    g = guard()
    assert g.parse_age("45") == 45
    assert g.parse_age("30m") == 1800
    assert g.parse_age("12h") == 43200
    assert g.parse_age("10d") == 864000
    assert g.parse_age("1w") == 604800
    assert g.parse_age("0s") == 0

    for bad in ("", "-1", "10x", "1.5d", "d", 30, None):
        with pytest.raises(tg.TmpfilesError) as refused:
            g.parse_age(bad)
        assert refused.value.code == "TMPFILES_RULE_INVALID"


def test_parse_rule_fields_and_invalid_lines():
    g = guard()
    rule = g.parse_rule("d /var/tmp/app 0755 0 0 -")
    assert rule == tg.Rule(type="d", path="/var/tmp/app", mode=0o755, owner=0,
                           group=0, age_seconds=None)

    cleanup = g.parse_rule("  x  /var//tmp/./  -  -  -  10d  ")
    assert (cleanup.type, cleanup.path, cleanup.mode, cleanup.owner,
            cleanup.age_seconds) == ("x", "/var/tmp", None, None, 864000)

    loose = g.parse_rule("r /var/tmp/loose - - - -")
    assert (loose.mode, loose.age_seconds) == (None, None)

    bad_lines = (
        "",
        "d /var/tmp/app 0755 0 0",
        "q /var/tmp - - - 1d",
        "d relative/path 0755 0 0 -",
        "x /var/tmp - - - -",
        "d /var/tmp 0999 0 0 -",
        "d /var/tmp 0755 -1 0 -",
    )
    for line in bad_lines:
        with pytest.raises(tg.TmpfilesError) as refused:
            g.parse_rule(line)
        assert refused.value.code in ("TMPFILES_RULE_INVALID", "TMPFILES_PATH_INVALID")


def test_normalize_path_collapses_segments():
    g = guard()
    assert g.normalize_path("/var//tmp/./app/") == "/var/tmp/app"
    assert g.normalize_path("/var/tmp/../log") == "/var/log"
    assert g.normalize_path("/") == "/"
    assert g.normalize_path("/a/b/../../..") == "/"

    for bad in ("", "var/tmp", "./x", None, 7):
        with pytest.raises(tg.TmpfilesError) as refused:
            g.normalize_path(bad)
        assert refused.value.code == "TMPFILES_PATH_INVALID"


def test_add_node_creates_ancestors_and_rejects_duplicates():
    g = guard()
    created = g.add_node("/var/tmp/app", kind="dir", mode=0o700, owner=1000,
                         mount_id=3)
    assert created == tg.TreeNode(path="/var/tmp/app", kind="dir", owner=1000,
                                  mode=0o700, age_seconds=0, mount_id=3, size=0)
    assert g.paths() == ("/", "/var", "/var/tmp", "/var/tmp/app")
    assert g.node("/var") == tg.TreeNode(path="/var", kind="dir", owner=0,
                                         mode=0o755, age_seconds=0, mount_id=0,
                                         size=0)

    with pytest.raises(tg.TmpfilesError) as duplicate:
        g.add_node("/var/tmp/app", kind="dir")
    assert duplicate.value.code == "TMPFILES_NODE_EXISTS"

    g.add_node("/var/tmp/app/file", kind="file")
    with pytest.raises(tg.TmpfilesError) as conflict:
        g.add_node("/var/tmp/app/file/child", kind="file")
    assert conflict.value.code == "TMPFILES_TYPE_CONFLICT"

    with pytest.raises(tg.TmpfilesError) as missing:
        g.node("/var/tmp/absent")
    assert missing.value.code == "TMPFILES_UNKNOWN_NODE"


def test_apply_orders_rules_by_path_and_last_rule_wins():
    g = guard()
    g.add_node("/var/tmp", kind="dir")
    rules = [
        g.parse_rule("d /var/tmp/zeta 0755 0 0 -"),
        g.parse_rule("f /var/tmp/alpha 0644 0 0 -"),
        g.parse_rule("d /var/tmp/zeta 0700 1000 0 -"),
    ]
    result = g.apply(rules)
    assert changes(result) == [("/var/tmp/alpha", "created_file"),
                               ("/var/tmp/zeta", "created_dir")]
    assert g.node("/var/tmp/zeta").mode == 0o700
    assert g.node("/var/tmp/zeta").owner == 1000
    assert g.node("/var/tmp/alpha").kind == "file"
    assert g.stats() == empty_stats(nodes=5, runs=1, created=2)


def test_d_type_keeps_children_while_D_type_clears():
    g = guard()
    g.add_node("/var/tmp/app", kind="dir")
    g.add_node("/var/tmp/app/a.log", kind="file", age_seconds=100)
    g.add_node("/var/tmp/app/sub", kind="dir")
    g.add_node("/var/tmp/app/sub/b.log", kind="file")

    assert g.apply([g.parse_rule("d /var/tmp/app 0755 0 0 -")]) == ()
    assert g.node("/var/tmp/app/a.log").kind == "file"
    assert g.node("/var/tmp/app/sub/b.log").kind == "file"

    result = g.apply([g.parse_rule("D /var/tmp/app 0755 0 0 -")])
    assert changes(result) == [("/var/tmp/app/a.log", "removed"),
                               ("/var/tmp/app/sub/b.log", "removed"),
                               ("/var/tmp/app/sub", "removed")]
    assert g.paths() == ("/", "/var", "/var/tmp", "/var/tmp/app")
    assert g.stats()["removed"] == 3


def test_f_type_truncates_existing_file_and_creates_missing():
    g = guard()
    g.add_node("/run/app/pid", kind="file", mode=0o600, size=1234)

    adjusted = g.apply([g.parse_rule("f /run/app/pid 0644 0 0 -")])
    assert changes(adjusted) == [("/run/app/pid", "adjusted")]
    assert g.node("/run/app/pid").size == 0
    assert g.node("/run/app/pid").mode == 0o644

    created = g.apply([g.parse_rule("f /run/app2/x 0600 0 0 -")])
    assert changes(created) == [("/run/app2", "created_dir"),
                                ("/run/app2/x", "created_file")]
    assert g.node("/run/app2/x").kind == "file"
    assert g.stats()["created"] == 2
    assert g.stats()["adjusted"] == 1


def test_e_type_adjusts_existing_node_only():
    g = guard()
    g.add_node("/etc/app.conf", kind="file", mode=0o666, owner=0)
    result = g.apply([g.parse_rule("e /etc/app.conf 0640 1000 1000 -")])
    assert changes(result) == [("/etc/app.conf", "adjusted")]
    assert g.node("/etc/app.conf").owner == 1000
    assert g.node("/etc/app.conf").mode == 0o640

    assert g.apply([g.parse_rule("e /etc/missing.conf 0640 1000 1000 -")]) == ()
    with pytest.raises(tg.TmpfilesError) as missing:
        g.node("/etc/missing.conf")
    assert missing.value.code == "TMPFILES_UNKNOWN_NODE"


def test_x_type_removes_only_aged_files():
    g = guard()
    g.add_node("/var/tmp/old.log", kind="file", age_seconds=20 * 86400)
    g.add_node("/var/tmp/new.log", kind="file", age_seconds=2 * 86400)
    g.add_node("/var/tmp/sub", kind="dir", age_seconds=30 * 86400)
    g.add_node("/var/tmp/sub/keep.txt", kind="file", age_seconds=86400)

    result = g.apply([g.parse_rule("x /var/tmp - - - 10d")])
    assert changes(result) == [("/var/tmp/old.log", "removed")]
    assert g.node("/var/tmp/new.log").kind == "file"
    assert g.node("/var/tmp/sub/keep.txt").kind == "file"
    with pytest.raises(tg.TmpfilesError) as gone:
        g.node("/var/tmp/old.log")
    assert gone.value.code == "TMPFILES_UNKNOWN_NODE"


def test_X_type_recurses_and_removes_emptied_directories():
    g = guard()
    g.add_node("/var/tmp/sub", kind="dir", age_seconds=30 * 86400)
    g.add_node("/var/tmp/sub/deep", kind="dir", age_seconds=30 * 86400)
    g.add_node("/var/tmp/sub/deep/aged.txt", kind="file", age_seconds=30 * 86400)
    g.add_node("/var/tmp/fresh.txt", kind="file", age_seconds=3600)

    result = g.apply([g.parse_rule("X /var/tmp - - - 10d")])
    assert changes(result) == [("/var/tmp/sub/deep/aged.txt", "removed"),
                               ("/var/tmp/sub/deep", "removed"),
                               ("/var/tmp/sub", "removed")]
    assert g.node("/var/tmp/fresh.txt").kind == "file"
    assert g.paths() == ("/", "/var", "/var/tmp", "/var/tmp/fresh.txt")


def test_r_type_refuses_non_empty_directory_atomically():
    g = guard()
    g.add_node("/var/tmp/keep", kind="dir")
    g.add_node("/var/tmp/keep/data.txt", kind="file")
    g.add_node("/var/tmp/loose.txt", kind="file")
    before = g.paths()

    with pytest.raises(tg.TmpfilesError) as refuse:
        g.apply([g.parse_rule("r /var/tmp/keep")])
    assert refuse.value.code == "TMPFILES_NOT_EMPTY"
    assert g.paths() == before
    assert g.stats()["runs"] == 0

    result = g.apply([g.parse_rule("r /var/tmp/loose.txt")])
    assert changes(result) == [("/var/tmp/loose.txt", "removed")]


def test_R_type_removes_tree():
    g = guard()
    g.add_node("/var/tmp/keep", kind="dir")
    g.add_node("/var/tmp/keep/data.txt", kind="file")
    g.add_node("/var/tmp/keep/sub", kind="dir")
    result = g.apply([g.parse_rule("R /var/tmp/keep")])
    assert changes(result) == [("/var/tmp/keep/data.txt", "removed"),
                               ("/var/tmp/keep/sub", "removed"),
                               ("/var/tmp/keep", "removed")]
    assert g.paths() == ("/", "/var", "/var/tmp")


def test_apply_is_idempotent_and_skips_excluded_file():
    g = guard()
    g.add_node("/var/tmp/aaa.log", kind="file", age_seconds=5 * 86400)
    g.add_node("/var/tmp/keep.log", kind="file", age_seconds=5 * 86400)
    rules = [g.parse_rule("x /var/tmp - - - 1d")]

    first = g.apply(rules, exclusions=["/var/tmp/keep.log"])
    assert changes(first) == [("/var/tmp/aaa.log", "removed"),
                              ("/var/tmp/keep.log", "skipped_excluded")]
    second = g.apply(rules, exclusions=["/var/tmp/keep.log"])
    assert changes(second) == [("/var/tmp/keep.log", "skipped_excluded")]

    assert g.node("/var/tmp/keep.log").kind == "file"
    assert g.stats()["removed"] == 1
    assert g.stats()["skipped"] == 2
    assert g.stats()["runs"] == 2


def test_snapshot_is_detached_and_restore_roundtrips():
    g = guard()
    g.add_node("/var/tmp/app", kind="dir", owner=1000, mode=0o750, mount_id=2)
    g.add_node("/var/tmp/app/data.bin", kind="file", size=42, age_seconds=60,
               mount_id=2)
    g.apply([g.parse_rule("d /var/tmp/app 0750 1000 0 -")])

    state = g.snapshot()
    pristine = copy.deepcopy(state)
    assert set(pristine) == {"version", "nodes", "stats"}
    state["nodes"].clear()
    state["stats"]["runs"] = 99
    assert len(g.paths()) == 5
    assert g.stats()["runs"] == 1

    clone = guard()
    clone.restore(pristine)
    assert clone.paths() == g.paths()
    assert clone.node("/var/tmp/app") == g.node("/var/tmp/app")
    assert clone.node("/var/tmp/app/data.bin").size == 42
    assert clone.stats() == empty_stats(nodes=5, runs=1, restores=1)


def test_restore_rejects_malformed_state():
    g = guard()
    g.add_node("/var/tmp/app", kind="dir")
    good = g.snapshot()
    good_stats = good["stats"]
    before = g.paths()

    bad_states = [
        None,
        {},
        {"version": 2, "nodes": good["nodes"], "stats": good_stats},
        {"version": 1, "nodes": [], "stats": good_stats},
        {"version": 1, "nodes": [node_dict("/"), node_dict("/x", kind="socket")],
         "stats": good_stats},
        {"version": 1, "nodes": [node_dict("/"), node_dict("/x", mode=-1)],
         "stats": good_stats},
        {"version": 1, "nodes": [node_dict("/"), node_dict("/x", owner=-1)],
         "stats": good_stats},
        {"version": 1, "nodes": [node_dict("/"), node_dict("x")],
         "stats": good_stats},
        {"version": 1, "nodes": [node_dict("/"), node_dict("/x"), node_dict("/x")],
         "stats": good_stats},
        {"version": 1, "nodes": [node_dict("/")], "stats": {"runs": 1}},
    ]
    for bad in bad_states:
        with pytest.raises(tg.TmpfilesError) as refused:
            g.restore(bad)
        assert refused.value.code == "TMPFILES_SNAPSHOT_INVALID"

    assert g.paths() == before
    assert g.stats()["restores"] == 0
