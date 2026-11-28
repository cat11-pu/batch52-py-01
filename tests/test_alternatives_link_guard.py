import copy
import threading

import pytest

import alternatives_link_guard as ag

MASTER = "/usr/bin/editor"
SLAVES = {"editor.vi": "/usr/bin/vi",
          "editor.1": "/usr/share/man/man1/editor.1"}


def guard(**kwargs):
    return ag.AlternativesGuard(**kwargs)


def setup_group(instance, name="editor", master=MASTER, slaves=SLAVES):
    return instance.register_group(name, master_link=master, slaves=slaves)


def targets(tag):
    return {"editor.1": f"/usr/share/man/man1/{tag}.1",
            "editor.vi": f"/usr/bin/{tag}"}


def test_register_group_starts_in_auto_mode_with_empty_links():
    g = guard()
    state = setup_group(g)
    assert state == ag.GroupState(
        name="editor", master_link=MASTER,
        slaves=(("editor.1", "/usr/share/man/man1/editor.1"), ("editor.vi", "/usr/bin/vi")),
        mode="auto", selection=None, generation=0)
    assert g.links("editor") == ag.LinkState(
        group="editor", mode="auto", master_link=MASTER, master_target=None,
        slaves=(ag.LinkTarget("editor.1", "/usr/share/man/man1/editor.1", None),
                ag.LinkTarget("editor.vi", "/usr/bin/vi", None)),
        generation=0)
    assert g.selected("editor") is None
    assert g.stats() == {"groups": 1, "candidates": 0, "installs": 0, "replaced": 0,
                         "switches": 0, "recalculations": 0, "refused": 0}


def test_register_group_refuses_duplicates_and_invalid_links():
    g = guard()
    setup_group(g)

    with pytest.raises(ag.AlternativesError) as duplicate:
        setup_group(g)
    assert duplicate.value.code == "ALTERNATIVES_GROUP_EXISTS"

    bad_calls = [
        dict(name="", master_link="/usr/bin/other"),
        dict(name="bad/name", master_link="/usr/bin/other"),
        dict(name="other", master_link="usr/bin/other"),
        dict(name="other", master_link="/usr/bin/other",
             slaves={"bad/name": "/usr/bin/y"}),
        dict(name="other", master_link="/usr/bin/other",
             slaves={"ok": "usr/bin/y"}),
    ]
    for call in bad_calls:
        with pytest.raises(ag.AlternativesError) as refused:
            g.register_group(call.pop("name"), **call)
        assert refused.value.code == "ALTERNATIVES_INVALID_ARGUMENT"

    with pytest.raises(ag.AlternativesError) as unknown_group:
        g.links("other")
    assert unknown_group.value.code == "ALTERNATIVES_UNKNOWN_GROUP"


def test_install_candidate_orders_by_priority_then_registration():
    g = guard()
    setup_group(g)
    low = g.install_candidate("editor", "/usr/bin/vim.tiny", priority=10,
                              slaves=targets("vim.tiny"))
    high = g.install_candidate("editor", "/usr/bin/vim.basic", priority=40,
                               slaves=targets("vim.basic"))
    late = g.install_candidate("editor", "/usr/bin/vim.nox", priority=40,
                               slaves=targets("vim.nox"))

    assert (low.index, high.index, late.index) == (0, 1, 2)
    assert high == ag.Candidate(
        group="editor", path="/usr/bin/vim.basic", priority=40,
        slaves=(("editor.1", "/usr/share/man/man1/vim.basic.1"),
                ("editor.vi", "/usr/bin/vim.basic")),
        index=1)
    assert [item.path for item in g.candidates("editor")] == [
        "/usr/bin/vim.basic", "/usr/bin/vim.nox", "/usr/bin/vim.tiny"]
    assert g.stats()["installs"] == 3


def test_reinstalling_a_path_updates_priority_and_keeps_its_order():
    g = guard()
    setup_group(g)
    first = g.install_candidate("editor", "/usr/bin/vim.basic", priority=40,
                                slaves=targets("vim.basic"))
    g.install_candidate("editor", "/usr/bin/vim.tiny", priority=10,
                        slaves=targets("vim.tiny"))
    again = g.install_candidate("editor", "/usr/bin/vim.basic", priority=60,
                                slaves=targets("vim.basic"))

    assert again.index == first.index == 0
    assert again.priority == 60
    assert [item.path for item in g.candidates("editor")] == [
        "/usr/bin/vim.basic", "/usr/bin/vim.tiny"]
    assert g.stats()["installs"] == 2
    assert g.stats()["replaced"] == 1


def test_install_candidate_validates_group_slaves_priority_and_paths():
    g = guard()
    setup_group(g)

    with pytest.raises(ag.AlternativesError) as unknown_group:
        g.install_candidate("missing", "/usr/bin/x", priority=10, slaves=targets("x"))
    assert unknown_group.value.code == "ALTERNATIVES_UNKNOWN_GROUP"

    for bad_priority in (-1, 32768, "40"):
        with pytest.raises(ag.AlternativesError) as refused:
            g.install_candidate("editor", "/usr/bin/x", priority=bad_priority,
                                slaves=targets("x"))
        assert refused.value.code == "ALTERNATIVES_INVALID_ARGUMENT"

    with pytest.raises(ag.AlternativesError) as incomplete:
        g.install_candidate("editor", "/usr/bin/x", priority=10,
                            slaves={"editor.vi": "/usr/bin/x"})
    assert incomplete.value.code == "ALTERNATIVES_SLAVE_INCOMPLETE"

    with pytest.raises(ag.AlternativesError) as unknown_slave:
        g.install_candidate("editor", "/usr/bin/x", priority=10,
                            slaves=dict(targets("x"), extra="/usr/bin/x"))
    assert unknown_slave.value.code == "ALTERNATIVES_UNKNOWN_SLAVE"

    with pytest.raises(ag.AlternativesError) as relative_target:
        g.install_candidate("editor", "/usr/bin/x", priority=10,
                            slaves={"editor.1": "/usr/share/man/man1/x.1",
                                    "editor.vi": "usr/bin/x"})
    assert relative_target.value.code == "ALTERNATIVES_INVALID_ARGUMENT"

    with pytest.raises(ag.AlternativesError) as relative_path:
        g.install_candidate("editor", "usr/bin/x", priority=10, slaves=targets("x"))
    assert relative_path.value.code == "ALTERNATIVES_INVALID_ARGUMENT"
    assert g.candidates("editor") == ()


def test_capacity_limits_groups_and_candidates_per_group():
    g = guard(max_groups=1, max_candidates=2)
    setup_group(g)
    with pytest.raises(ag.AlternativesError) as full_groups:
        setup_group(g, name="other", master="/usr/bin/other", slaves={})
    assert full_groups.value.code == "ALTERNATIVES_CAPACITY_EXCEEDED"

    g.install_candidate("editor", "/usr/bin/a", priority=10, slaves=targets("a"))
    g.install_candidate("editor", "/usr/bin/b", priority=20, slaves=targets("b"))
    with pytest.raises(ag.AlternativesError) as full_candidates:
        g.install_candidate("editor", "/usr/bin/c", priority=30, slaves=targets("c"))
    assert full_candidates.value.code == "ALTERNATIVES_CAPACITY_EXCEEDED"
    assert [item.path for item in g.candidates("editor")] == ["/usr/bin/b", "/usr/bin/a"]


def test_recalculate_in_auto_mode_switches_master_and_slaves():
    g = guard()
    setup_group(g)
    g.install_candidate("editor", "/usr/bin/vim.tiny", priority=10,
                        slaves=targets("vim.tiny"))
    g.install_candidate("editor", "/usr/bin/vim.basic", priority=40,
                        slaves=targets("vim.basic"))

    result = g.recalculate("editor")
    assert result == ag.SwitchResult("editor", "switched", None,
                                     "/usr/bin/vim.basic", 1)
    state = g.links("editor")
    assert state.master_target == "/usr/bin/vim.basic"
    assert state.generation == 1
    assert state.slaves == (
        ag.LinkTarget("editor.1", "/usr/share/man/man1/editor.1",
                      "/usr/share/man/man1/vim.basic.1"),
        ag.LinkTarget("editor.vi", "/usr/bin/vi", "/usr/bin/vim.basic"))
    assert g.stats()["switches"] == 1
    assert g.stats()["recalculations"] == 1


def test_recalculate_reports_unchanged_when_the_best_is_already_selected():
    g = guard()
    setup_group(g)
    g.install_candidate("editor", "/usr/bin/vim.basic", priority=40,
                        slaves=targets("vim.basic"))
    g.recalculate("editor")
    again = g.recalculate("editor")
    assert again == ag.SwitchResult("editor", "unchanged", "/usr/bin/vim.basic",
                                     "/usr/bin/vim.basic", 1)
    assert g.links("editor").generation == 1
    assert g.stats()["switches"] == 1
    assert g.stats()["recalculations"] == 2


def test_switch_pins_the_chosen_candidate_and_flips_to_manual():
    g = guard()
    setup_group(g)
    g.install_candidate("editor", "/usr/bin/vim.basic", priority=40,
                        slaves=targets("vim.basic"))
    g.install_candidate("editor", "/usr/bin/vim.tiny", priority=10,
                        slaves=targets("vim.tiny"))
    g.recalculate("editor")

    result = g.switch("editor", "/usr/bin/vim.tiny")
    assert result == ag.SwitchResult("editor", "switched", "/usr/bin/vim.basic",
                                     "/usr/bin/vim.tiny", 2)
    state = g.links("editor")
    assert state.mode == "manual"
    assert state.master_target == "/usr/bin/vim.tiny"
    assert state.slaves[1] == ag.LinkTarget("editor.vi", "/usr/bin/vi",
                                            "/usr/bin/vim.tiny")

    same = g.switch("editor", "/usr/bin/vim.tiny")
    assert same.status == "unchanged"
    assert g.links("editor").generation == 2


def test_switch_refuses_unknown_candidates_and_unusable_targets():
    g = guard()
    setup_group(g)
    g.install_candidate("editor", "/usr/bin/vim.basic", priority=40,
                        slaves=targets("vim.basic"))

    with pytest.raises(ag.AlternativesError) as unknown_group:
        g.switch("missing", "/usr/bin/vim.basic")
    assert unknown_group.value.code == "ALTERNATIVES_UNKNOWN_GROUP"

    with pytest.raises(ag.AlternativesError) as unknown_candidate:
        g.switch("editor", "/usr/bin/nope")
    assert unknown_candidate.value.code == "ALTERNATIVES_UNKNOWN_CANDIDATE"

    g.set_target_state("/usr/bin/vim.basic", exists=False)
    with pytest.raises(ag.AlternativesError) as unusable:
        g.switch("editor", "/usr/bin/vim.basic")
    assert unusable.value.code == "ALTERNATIVES_TARGET_UNUSABLE"

    g.set_target_state("/usr/bin/vim.basic", executable=False)
    with pytest.raises(ag.AlternativesError) as not_executable:
        g.recalculate("editor")
    assert not_executable.value.code == "ALTERNATIVES_TARGET_UNUSABLE"


def test_set_mode_auto_recomputes_the_priority_winner():
    g = guard()
    setup_group(g)
    g.install_candidate("editor", "/usr/bin/vim.basic", priority=40,
                        slaves=targets("vim.basic"))
    g.install_candidate("editor", "/usr/bin/vim.tiny", priority=10,
                        slaves=targets("vim.tiny"))
    g.switch("editor", "/usr/bin/vim.tiny")
    assert g.links("editor").mode == "manual"

    state = g.set_mode("editor", "auto")
    assert state.mode == "auto"
    assert state.master_target == "/usr/bin/vim.basic"
    assert state.generation == 2

    with pytest.raises(ag.AlternativesError) as bad_mode:
        g.set_mode("editor", "sticky")
    assert bad_mode.value.code == "ALTERNATIVES_INVALID_MODE"


def test_remove_candidate_recomputes_in_auto_mode_and_reports_unknown_paths():
    g = guard()
    setup_group(g)
    g.install_candidate("editor", "/usr/bin/vim.basic", priority=40,
                        slaves=targets("vim.basic"))
    g.install_candidate("editor", "/usr/bin/vim.tiny", priority=10,
                        slaves=targets("vim.tiny"))
    g.recalculate("editor")

    removed = g.remove_candidate("editor", "/usr/bin/vim.basic")
    assert removed.path == "/usr/bin/vim.basic"
    assert [item.path for item in g.candidates("editor")] == ["/usr/bin/vim.tiny"]
    assert g.links("editor").master_target == "/usr/bin/vim.tiny"
    assert g.links("editor").generation == 2

    with pytest.raises(ag.AlternativesError) as gone:
        g.remove_candidate("editor", "/usr/bin/vim.basic")
    assert gone.value.code == "ALTERNATIVES_UNKNOWN_CANDIDATE"


def test_snapshot_is_detached_and_restore_roundtrips():
    g = guard()
    setup_group(g)
    g.install_candidate("editor", "/usr/bin/vim.basic", priority=40,
                        slaves=targets("vim.basic"))
    g.recalculate("editor")

    state = g.snapshot()
    pristine = copy.deepcopy(state)
    assert set(pristine) == {"version", "groups", "targets", "stats"}
    assert set(pristine["groups"]["editor"]) == {
        "master_link", "slaves", "mode", "selection", "generation",
        "candidates", "next_index"}

    state["groups"].clear()
    state["targets"].clear()
    assert [item.path for item in g.candidates("editor")] == ["/usr/bin/vim.basic"]
    assert g.links("editor").master_target == "/usr/bin/vim.basic"

    clone = guard()
    clone.restore(pristine)
    assert clone.candidates("editor") == g.candidates("editor")
    assert clone.links("editor") == g.links("editor")
    assert clone.stats()["installs"] == 1
    assert clone.stats()["switches"] == 1
    assert set(clone.stats()) == {"groups", "candidates", "installs", "replaced",
                                  "switches", "recalculations", "refused"}
    assert clone.install_candidate("editor", "/usr/bin/vim.tiny", priority=10,
                                   slaves=targets("vim.tiny")).index == 1
    clone.set_target_state("/usr/bin/vim.tiny", exists=False)
    with pytest.raises(ag.AlternativesError) as unusable:
        clone.switch("editor", "/usr/bin/vim.tiny")
    assert unusable.value.code == "ALTERNATIVES_TARGET_UNUSABLE"


def test_restore_rejects_malformed_state_without_touching_live_data():
    g = guard()
    setup_group(g)
    g.install_candidate("editor", "/usr/bin/vim.basic", priority=40,
                        slaves=targets("vim.basic"))
    g.recalculate("editor")
    good = g.snapshot()

    bad_states = [None]
    for key in ("version", "groups", "targets", "stats"):
        broken = copy.deepcopy(good)
        broken.pop(key)
        bad_states.append(broken)

    broken = copy.deepcopy(good)
    broken["version"] = 3
    bad_states.append(broken)

    broken = copy.deepcopy(good)
    broken["groups"]["editor"]["candidates"] = {}
    bad_states.append(broken)

    broken = copy.deepcopy(good)
    broken["groups"]["editor"].pop("next_index")
    bad_states.append(broken)

    broken = copy.deepcopy(good)
    broken["groups"]["editor"]["mode"] = "sticky"
    bad_states.append(broken)

    broken = copy.deepcopy(good)
    broken["groups"]["editor"]["selection"] = "/usr/bin/vanished"
    bad_states.append(broken)

    broken = copy.deepcopy(good)
    broken["stats"].pop("switches")
    bad_states.append(broken)

    for bad in bad_states:
        with pytest.raises(ag.AlternativesError) as refused:
            g.restore(bad)
        assert refused.value.code == "ALTERNATIVES_SNAPSHOT_INVALID"

    assert g.links("editor").master_target == "/usr/bin/vim.basic"
    assert g.links("editor").generation == 1
    assert g.stats()["installs"] == 1


def test_concurrent_installs_leave_a_consistent_ordering():
    g = guard()
    setup_group(g)
    errors = []
    barrier = threading.Barrier(8)

    def worker(priority):
        try:
            barrier.wait(timeout=5)
            g.install_candidate("editor", f"/usr/bin/vim.p{priority:02d}",
                                priority=priority, slaves=targets(f"p{priority:02d}"))
        except Exception as exc:  # pragma: no cover - reported through errors
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker, args=(priority,))
               for priority in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    entries = g.candidates("editor")
    assert len(entries) == 8
    assert [item.priority for item in entries] == [7, 6, 5, 4, 3, 2, 1, 0]
    assert sorted(item.index for item in entries) == list(range(8))
    assert g.recalculate("editor").target == "/usr/bin/vim.p07"
    assert g.stats()["installs"] == 8
    assert g.stats()["switches"] == 1
