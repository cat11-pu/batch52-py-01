import copy
import threading

import pytest

import abr_switch_guard as abr


def guard(**kwargs):
    options = dict(buffer_floor_ms=1200.0, bandwidth_safety=0.5,
                   keyframe_retention=128)
    options.update(kwargs)
    return abr.AbrSwitchGuard(**options)


def ladder_guard(**kwargs):
    instance = guard(**kwargs)
    instance.register_rendition("ld", bitrate_kbps=800, width=640, height=360)
    instance.register_rendition("sd", bitrate_kbps=1600, width=960, height=540)
    instance.register_rendition("md", bitrate_kbps=2400, width=1280, height=720)
    instance.register_rendition("hd", bitrate_kbps=4000, width=1920,
                                height=1080, fps=60.0, time_base=90000)
    instance.set_active("ld")
    return instance


def test_register_rendition_sorts_ladder_and_fields():
    g = guard()
    hd = g.register_rendition("hd", bitrate_kbps=4000, width=1920, height=1080,
                              fps=60.0, time_base=90000)
    sd = g.register_rendition("sd", bitrate_kbps=1600, width=960, height=540)
    ld = g.register_rendition("ld", bitrate_kbps=800, width=640, height=360,
                              fps=25.0)
    bd = g.register_rendition("bd", bitrate_kbps=1600, width=1280, height=720)

    assert hd == abr.Rendition(rendition_id="hd", bitrate_kbps=4000,
                               width=1920, height=1080, fps=60.0,
                               time_base=90000)
    assert sd.fps == 30.0
    assert sd.time_base == 0
    assert g.renditions() == [ld, bd, sd, hd]
    assert g.active() is None
    assert g.set_active("sd") == sd
    assert g.active() == "sd"


def test_register_rendition_rejects_bad_entries():
    g = guard()
    g.register_rendition("ld", bitrate_kbps=800, width=640, height=360)
    with pytest.raises(abr.AbrError) as exc:
        g.register_rendition("ld", bitrate_kbps=1600, width=1280, height=720)
    assert exc.value.code == "ABR_DUPLICATE_RENDITION"

    bad_calls = [
        dict(rendition_id="", bitrate_kbps=800, width=640, height=360),
        dict(rendition_id="   ", bitrate_kbps=800, width=640, height=360),
        dict(rendition_id="x", bitrate_kbps=0, width=640, height=360),
        dict(rendition_id="x", bitrate_kbps=-800, width=640, height=360),
        dict(rendition_id="x", bitrate_kbps=800.5, width=640, height=360),
        dict(rendition_id="x", bitrate_kbps=800, width=0, height=360),
        dict(rendition_id="x", bitrate_kbps=800, width=640, height=-1),
        dict(rendition_id="x", bitrate_kbps=800, width=640, height=360, fps=0.0),
        dict(rendition_id="x", bitrate_kbps=800, width=640, height=360,
             time_base=-1),
    ]
    for kwargs in bad_calls:
        with pytest.raises(abr.AbrError) as exc:
            g.register_rendition(**kwargs)
        assert exc.value.code == "ABR_INVALID_RENDITION"
    assert g.renditions() == [abr.Rendition("ld", 800, 640, 360, 30.0, 0)]


def test_plan_switch_upgrades_under_budget_and_holds():
    g = ladder_guard()
    plan = g.plan_switch(4800, buffer_ms=8000.0)
    assert plan.target == "md"
    assert plan.reason == "upgrade"
    assert plan.upgrade is True
    assert plan.budget_kbps == 2400
    assert plan.buffer_ms == 8000.0
    assert g.active() == "ld"

    g.set_active("md")
    hold = g.plan_switch(4800, buffer_ms=8000.0)
    assert hold.target == "md"
    assert hold.reason == "hold"
    assert hold.upgrade is False
    assert g.stats()["plans"] == 2


def test_plan_switch_downgrades_and_floors():
    g = ladder_guard()
    g.set_active("md")
    down = g.plan_switch(2000, buffer_ms=6000.0)
    assert down.target == "ld"
    assert down.reason == "downgrade"
    assert down.upgrade is False
    assert down.budget_kbps == 1000

    floor = g.plan_switch(100, buffer_ms=6000.0)
    assert floor.target == "ld"
    assert floor.reason == "floor"
    assert floor.upgrade is False
    assert floor.budget_kbps == 50
    assert g.active() == "md"


def test_plan_switch_rejects_bad_input_and_empty_ladder():
    g = ladder_guard()
    for bad_bandwidth in (0, -1, float("nan"), float("inf"), "4800", None, True):
        with pytest.raises(abr.AbrError) as exc:
            g.plan_switch(bad_bandwidth, buffer_ms=6000.0)
        assert exc.value.code == "ABR_INVALID_PLAN"
    for bad_buffer in (-1.0, float("nan"), float("inf"), "6000"):
        with pytest.raises(abr.AbrError) as exc:
            g.plan_switch(4800, buffer_ms=bad_buffer)
        assert exc.value.code == "ABR_INVALID_PLAN"
    assert g.stats()["plans"] == 0

    empty = guard()
    with pytest.raises(abr.AbrError) as exc:
        empty.plan_switch(4800, buffer_ms=6000.0)
    assert exc.value.code == "ABR_EMPTY_LADDER"


def test_plan_switch_uses_tracked_buffer():
    g = ladder_guard()
    for pts in (0, 1000, 2000):
        g.on_frame("ld", pts=pts, duration_ms=1000.0)
    assert g.buffered_ms() == 3000.0

    plan = g.plan_switch(4800)
    assert plan.buffer_ms == 3000.0
    assert plan.budget_kbps == 2400
    assert plan.target == "md"
    assert plan.reason == "upgrade"


def test_observe_keyframe_sorted_dedup_and_capped():
    g = guard(keyframe_retention=8)
    g.register_rendition("ld", bitrate_kbps=800, width=640, height=360)
    assert g.observe_keyframe("ld", pts=5000) == [5000]
    assert g.observe_keyframe("ld", pts=1000) == [1000, 5000]
    assert g.observe_keyframe("ld", pts=5000) == [1000, 5000]
    for pts in (2000, 3000, 4000, 6000, 7000, 8000):
        g.observe_keyframe("ld", pts=pts)
    assert g.keyframe_index("ld") == [1000, 2000, 3000, 4000, 5000, 6000,
                                      7000, 8000]
    g.observe_keyframe("ld", pts=9000)
    assert g.keyframe_index("ld") == [2000, 3000, 4000, 5000, 6000, 7000,
                                      8000, 9000]
    assert g.stats()["keyframes"] == 10

    with pytest.raises(abr.AbrError) as exc:
        g.observe_keyframe("nope", pts=100)
    assert exc.value.code == "ABR_UNKNOWN_RENDITION"
    for bad_pts in (-1, 1.5, "100", None):
        with pytest.raises(abr.AbrError) as exc:
            g.observe_keyframe("ld", pts=bad_pts)
        assert exc.value.code == "ABR_INVALID_FRAME"


def test_request_switch_resolves_keyframe_and_dedupes():
    g = ladder_guard()
    for pts in (1000, 5000, 9000):
        g.observe_keyframe("sd", pts=pts)

    current = g.request_switch("ld", at_pts=5000)
    assert current["status"] == "current"
    assert current["active"] == "ld"

    pending = g.request_switch("sd", at_pts=5000)
    assert pending["status"] == "pending"
    assert pending["target"] == "sd"
    assert pending["switch_pts"] == 5000
    assert pending["active"] == "ld"
    assert g.pending_switch() == {"target": "sd", "at_pts": 5000,
                                  "switch_pts": 5000}

    again = g.request_switch("sd", at_pts=5000)
    assert again["status"] == "pending"
    assert again["switch_pts"] == 5000
    assert g.stats()["requests"] == 1

    with pytest.raises(abr.AbrError) as exc:
        g.request_switch("md", at_pts=5000)
    assert exc.value.code == "ABR_SWITCH_IN_PROGRESS"
    assert g.pending_switch()["target"] == "sd"


def test_request_switch_rejects_missing_keyframe_and_bad_pts():
    g = ladder_guard()
    g.observe_keyframe("sd", pts=5000)
    with pytest.raises(abr.AbrError) as exc:
        g.request_switch("sd", at_pts=4000)
    assert exc.value.code == "ABR_NO_KEYFRAME"
    with pytest.raises(abr.AbrError) as exc:
        g.request_switch("nope", at_pts=5000)
    assert exc.value.code == "ABR_UNKNOWN_RENDITION"
    for bad_pts in (-1, 1.5, "5000", None):
        with pytest.raises(abr.AbrError) as exc:
            g.request_switch("sd", at_pts=bad_pts)
        assert exc.value.code == "ABR_INVALID_FRAME"
    assert g.pending_switch() is None
    assert g.stats()["requests"] == 0


def test_on_frame_rejects_bad_and_inactive_frames():
    g = ladder_guard()
    with pytest.raises(abr.AbrError) as exc:
        g.on_frame("nope", pts=0)
    assert exc.value.code == "ABR_UNKNOWN_RENDITION"
    with pytest.raises(abr.AbrError) as exc:
        g.on_frame("sd", pts=0)
    assert exc.value.code == "ABR_NOT_ACTIVE"

    bad_calls = [dict(pts=-1), dict(pts=1.0), dict(pts="0"),
                 dict(pts=0, duration_ms=0.0), dict(pts=0, duration_ms=-40.0)]
    for kwargs in bad_calls:
        with pytest.raises(abr.AbrError) as exc:
            g.on_frame("ld", **kwargs)
        assert exc.value.code == "ABR_INVALID_FRAME"

    frame = g.on_frame("ld", pts=100, duration_ms=40.0)
    assert frame["accepted"] is True
    assert frame["out_pts"] == 100
    with pytest.raises(abr.AbrError) as exc:
        g.on_frame("ld", pts=100, duration_ms=40.0)
    assert exc.value.code == "ABR_INVALID_FRAME"
    with pytest.raises(abr.AbrError) as exc:
        g.on_frame("ld", pts=60, duration_ms=40.0)
    assert exc.value.code == "ABR_INVALID_FRAME"
    assert g.stats()["frames"] == 1


def test_on_frame_advances_timeline_and_buffer():
    g = ladder_guard()
    g.set_active("hd")
    first = g.on_frame("hd", pts=90000, duration_ms=40.0)
    second = g.on_frame("hd", pts=90040, duration_ms=40.0)
    third = g.on_frame("hd", pts=90080, duration_ms=60.0, keyframe=True)
    assert [first["out_pts"], second["out_pts"], third["out_pts"]] == [0, 40, 80]
    assert all(row["accepted"] is True for row in (first, second, third))
    assert all(row["switched"] is False for row in (first, second, third))
    assert g.buffered_ms() == 140.0

    assert g.on_render(100.0) == 40.0
    assert g.buffered_ms() == 40.0
    assert g.on_render(100.0) == 0.0
    with pytest.raises(abr.AbrError) as exc:
        g.on_render(0.0)
    assert exc.value.code == "ABR_INVALID_FRAME"
    assert g.stats()["frames"] == 3


def test_switch_completes_on_keyframe_and_clears_pending():
    g = ladder_guard()
    for pts in (1000, 2000, 3000):
        g.observe_keyframe("sd", pts=pts)
    assert g.request_switch("sd", at_pts=2000)["switch_pts"] == 2000

    old = g.on_frame("ld", pts=500, duration_ms=40.0)
    assert old["accepted"] is True
    assert g.pending_switch()["target"] == "sd"

    done = g.on_frame("sd", pts=2000, duration_ms=40.0, keyframe=True)
    assert done["accepted"] is True
    assert done["switched"] is True
    assert g.active() == "sd"
    assert g.pending_switch() is None
    assert g.stats()["switches"] == 1

    after = g.on_frame("sd", pts=2040, duration_ms=40.0)
    assert after["accepted"] is True
    assert after["switched"] is False
    assert g.stats()["frames"] == 3


def test_cancel_switch_keeps_old_rendition():
    g = ladder_guard()
    g.set_active("sd")
    g.observe_keyframe("hd", pts=10000)
    g.request_switch("hd", at_pts=10000)

    out = g.cancel_switch(reason="keyframe_retry_exhausted")
    assert out["status"] == "cancelled"
    assert out["target"] == "hd"
    assert out["reason"] == "keyframe_retry_exhausted"
    assert out["active"] == "sd"
    assert g.pending_switch() is None
    assert g.active() == "sd"
    assert g.stats()["cancels"] == 1

    frame = g.on_frame("sd", pts=0, duration_ms=40.0)
    assert frame["accepted"] is True
    with pytest.raises(abr.AbrError) as exc:
        g.cancel_switch()
    assert exc.value.code == "ABR_NO_PENDING_SWITCH"
    assert g.stats()["cancels"] == 1


def test_snapshot_roundtrip_and_malformed_restore():
    g = ladder_guard()
    g.observe_keyframe("sd", pts=1000)
    g.observe_keyframe("sd", pts=2000)
    g.on_frame("ld", pts=0, duration_ms=40.0)
    g.on_frame("ld", pts=40, duration_ms=40.0)
    g.request_switch("sd", at_pts=1000)
    state = g.snapshot()
    assert set(state) == {"version", "renditions", "active", "pending",
                          "keyframes", "buffer_ms", "timeline", "last_raw",
                          "counters"}
    assert state["version"] == 1
    assert state["active"] == "ld"
    assert state["pending"] == {"target": "sd", "at_pts": 1000,
                                "switch_pts": 1000}
    assert state["keyframes"]["sd"] == [1000, 2000]
    assert state["buffer_ms"] == 80.0
    assert state["counters"] == g.stats()

    state["keyframes"]["sd"].append(9999)
    state["counters"]["frames"] = 99
    state["renditions"].clear()
    assert g.keyframe_index("sd") == [1000, 2000]
    assert g.stats()["frames"] == 2
    assert len(g.renditions()) == 4

    clean = g.snapshot()
    clone = ladder_guard()
    clone.restore(clean)
    assert clone.active() == "ld"
    assert clone.pending_switch() == {"target": "sd", "at_pts": 1000,
                                      "switch_pts": 1000}
    assert clone.keyframe_index("sd") == [1000, 2000]
    assert clone.buffered_ms() == 80.0
    assert clone.stats()["frames"] == 2
    assert clone.stats()["requests"] == 1
    assert clone.stats()["restores"] == 1

    done = clone.on_frame("sd", pts=1000, duration_ms=40.0, keyframe=True)
    assert done["switched"] is True
    assert clone.active() == "sd"
    assert clone.stats()["switches"] == 1
    assert clone.buffered_ms() == 120.0

    def broken(**patch):
        candidate = copy.deepcopy(clean)
        candidate.update(patch)
        return candidate

    bad_states = [
        None,
        {},
        broken(version=2),
        broken(renditions="nope"),
        broken(active="missing"),
        broken(counters={}),
        broken(pending={"target": "missing", "at_pts": 1, "switch_pts": 1}),
        broken(keyframes={"sd": "nope"}),
        broken(buffer_ms=-1.0),
    ]
    for bad in bad_states:
        with pytest.raises(abr.AbrError) as exc:
            clone.restore(bad)
        assert exc.value.code == "ABR_SNAPSHOT_INVALID"
    assert clone.active() == "sd"
    assert clone.keyframe_index("sd") == [1000, 2000]
    assert clone.stats()["restores"] == 1


def test_concurrent_plans_keep_counters_exact():
    g = ladder_guard()
    errors = []
    targets = []
    barrier = threading.Barrier(8)

    def planner():
        try:
            barrier.wait(timeout=5)
            for _ in range(25):
                plan = g.plan_switch(4800, buffer_ms=9000.0)
                targets.append(plan.target)
        except Exception as exc:  # pragma: no cover - reported below
            errors.append(repr(exc))

    def observer(index):
        try:
            barrier.wait(timeout=5)
            for step in range(25):
                g.observe_keyframe("sd", pts=index * 1000 + step * 40)
                g.keyframe_index("sd")
        except Exception as exc:  # pragma: no cover - reported below
            errors.append(repr(exc))

    threads = [threading.Thread(target=planner) for _ in range(4)]
    threads += [threading.Thread(target=observer, args=(index,))
                for index in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert g.stats()["plans"] == 100
    assert g.stats()["keyframes"] == 100
    assert g.stats()["frames"] == 0
    assert set(targets) == {"md"}
    index = g.keyframe_index("sd")
    assert len(index) == 100
    assert index == sorted(set(index))
