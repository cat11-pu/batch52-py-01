import copy

import pytest

import particle_batch_renderer as pr

COUNTERS = {"submitted": 0, "removed": 0, "rejected": 0}


def renderer(**kwargs):
    return pr.ParticleBatchRenderer(**kwargs)


def submit(r, particle_id, *, material="mat", blend="opaque", texture="tex",
           position=(0.0, 0.0, 1.0), size=1.0, depth_write=None):
    return r.submit(particle_id, material=material, blend=blend, texture=texture,
                    position=position, size=size, depth_write=depth_write)


def test_submit_derives_depth_write_from_blend():
    r = renderer()
    solid = submit(r, "p-solid", blend="opaque", position=(1, 2, 3), size=2.5)
    assert solid == pr.Particle("p-solid", "mat", "opaque", "tex",
                                (1.0, 2.0, 3.0), 2.5, True)
    glow = submit(r, "p-glow", blend="additive", position=(0.0, 0.0, 4.0))
    assert glow.depth_write is False
    assert glow.transparent is True
    assert solid.transparent is False
    assert r.particle("p-solid") == solid
    assert r.stats()["submitted"] == 2


def test_invalid_submission_is_rejected():
    r = renderer()
    bad_calls = [
        dict(particle_id="", material="mat", blend="opaque", texture="tex",
             position=(0.0, 0.0, 0.0)),
        dict(particle_id="p1", material="", blend="opaque", texture="tex",
             position=(0.0, 0.0, 0.0)),
        dict(particle_id="p1", material="mat", blend="soft", texture="tex",
             position=(0.0, 0.0, 0.0)),
        dict(particle_id="p1", material="mat", blend="opaque", texture="",
             position=(0.0, 0.0, 0.0)),
        dict(particle_id="p1", material="mat", blend="opaque", texture="tex",
             position=(0.0, 0.0, 0.0), size=0.0),
        dict(particle_id="p1", material="mat", blend="opaque", texture="tex",
             position=(0.0, "far", 0.0)),
    ]
    for kwargs in bad_calls:
        with pytest.raises(pr.ParticleError) as exc:
            r.submit(**kwargs)
        assert exc.value.code == "PARTICLE_INVALID"
    assert r.stats()["rejected"] == len(bad_calls)
    assert r.stats()["particles"] == 0


def test_duplicate_particle_id_is_rejected():
    r = renderer()
    first = submit(r, "p1")
    with pytest.raises(pr.ParticleError) as exc:
        submit(r, "p1", position=(0.0, 0.0, 9.0))
    assert exc.value.code == "PARTICLE_DUPLICATE"
    assert r.particle("p1") == first
    assert r.stats() == {"submitted": 1, "removed": 0, "rejected": 1,
                         "particles": 1, "batches": 1,
                         "opaque_batches": 1, "transparent_batches": 0}


def test_transparent_particle_cannot_control_depth_write():
    r = renderer()
    for blend in ("alpha", "additive", "multiply"):
        for flag in (True, False):
            with pytest.raises(pr.ParticleError) as exc:
                submit(r, f"p-{blend}-{flag}", blend=blend, depth_write=flag)
            assert exc.value.code == "PARTICLE_DEPTH_CONFLICT"
    solid = submit(r, "p-solid", blend="opaque", depth_write=False)
    assert solid.depth_write is False
    assert [(batch.layer, batch.depth_write) for batch in r.build_batches()] == [
        ("opaque", False)]


def test_batches_split_by_texture():
    r = renderer()
    submit(r, "p-a", material="smoke", blend="alpha", texture="smoke-a.tex")
    submit(r, "p-b", material="smoke", blend="alpha", texture="smoke-b.tex")
    submit(r, "p-c", material="smoke", blend="alpha", texture="smoke-a.tex")
    batches = r.build_batches()
    assert [batch.texture for batch in batches] == ["smoke-a.tex", "smoke-b.tex"]
    assert [batch.particle_ids for batch in batches] == [("p-a", "p-c"), ("p-b",)]
    assert [batch.batch_id for batch in batches] == [1, 2]
    assert all(batch.layer == "transparent" for batch in batches)
    assert r.stats()["batches"] == 2
    assert r.stats()["transparent_batches"] == 2
    assert r.stats()["opaque_batches"] == 0


def test_batch_capacity_limit_is_enforced():
    r = renderer(max_particles_per_batch=2)
    submit(r, "p1", material="spark", blend="additive", texture="spark.tex")
    submit(r, "p2", material="spark", blend="additive", texture="spark.tex")
    with pytest.raises(pr.ParticleError) as exc:
        submit(r, "p3", material="spark", blend="additive", texture="spark.tex")
    assert exc.value.code == "BATCH_CAPACITY_EXCEEDED"
    assert r.stats()["particles"] == 2
    submit(r, "p3", material="spark", blend="additive", texture="sparkb.tex")
    assert r.stats()["particles"] == 3
    assert [batch.particle_ids for batch in r.build_batches()] == [
        ("p1", "p2"), ("p3",)]


def test_batch_ids_follow_key_order():
    r = renderer()
    submit(r, "p3", material="m3", blend="opaque", texture="t3")
    submit(r, "p1", material="m1", blend="additive", texture="t1")
    submit(r, "p2", material="m2", blend="alpha", texture="t2")
    assert [(batch.batch_id, batch.material, batch.blend)
            for batch in r.build_batches()] == [
        (1, "m1", "additive"), (2, "m2", "alpha"), (3, "m3", "opaque")]
    again = r.build_batches()
    assert [(batch.batch_id, batch.material, batch.blend)
            for batch in again] == [
        (1, "m1", "additive"), (2, "m2", "alpha"), (3, "m3", "opaque")]


def test_opaque_batch_orders_particles_by_id():
    r = renderer()
    for particle_id in ("p-c", "p-a", "p-b"):
        submit(r, particle_id, material="rock", blend="opaque",
               texture="rock.tex", position=(0.0, 0.0, 5.0))
    batch = r.build_batches()[0]
    assert batch.particle_ids == ("p-a", "p-b", "p-c")
    plan = r.draw_plan()
    assert len(plan) == 1
    assert plan[0].order == 0
    assert plan[0].batch_id == batch.batch_id
    assert plan[0].layer == "opaque"
    assert plan[0].particle_ids == ("p-a", "p-b", "p-c")


def test_transparent_batch_orders_particles_by_distance():
    r = renderer()
    submit(r, "p-near", material="smoke", blend="alpha",
           texture="smoke.tex", position=(0.0, 0.0, 2.0))
    submit(r, "p-far", material="smoke", blend="alpha",
           texture="smoke.tex", position=(0.0, 0.0, 8.0))
    submit(r, "p-mid", material="smoke", blend="alpha",
           texture="smoke.tex", position=(0.0, 0.0, 5.0))
    assert r.build_batches()[0].particle_ids == ("p-far", "p-mid", "p-near")
    call = r.draw_plan()[0]
    assert call.particle_ids == ("p-far", "p-mid", "p-near")
    assert call.layer == "transparent"


def test_depth_state_per_layer():
    r = renderer()
    submit(r, "p-solid", material="m-solid", blend="opaque", texture="t1")
    submit(r, "p-glow", material="m-glow", blend="multiply", texture="t2")
    batches = {batch.layer: batch for batch in r.build_batches()}
    opaque_id = batches["opaque"].batch_id
    transparent_id = batches["transparent"].batch_id
    assert r.depth_state(opaque_id) == {
        "batch_id": opaque_id, "layer": "opaque",
        "depth_test": True, "depth_write": True}
    assert r.depth_state(transparent_id) == {
        "batch_id": transparent_id, "layer": "transparent",
        "depth_test": True, "depth_write": False}
    with pytest.raises(pr.ParticleError) as exc:
        r.depth_state(99)
    assert exc.value.code == "PARTICLE_UNKNOWN"


def test_remove_and_clear_keep_counters():
    r = renderer()
    submit(r, "p1", material="m1", blend="opaque", texture="t1")
    submit(r, "p2", material="m2", blend="alpha", texture="t2",
           position=(0.0, 0.0, 3.0))
    assert r.remove("p1") is True
    assert r.remove("p1") is False
    assert r.remove("ghost") is False
    with pytest.raises(pr.ParticleError) as exc:
        r.particle("p1")
    assert exc.value.code == "PARTICLE_UNKNOWN"
    assert r.stats()["removed"] == 1
    assert r.stats()["submitted"] == 2
    assert [batch.particle_ids for batch in r.build_batches()] == [("p2",)]
    r.clear()
    assert r.build_batches() == ()
    assert r.stats() == {"submitted": 2, "removed": 1, "rejected": 0,
                         "particles": 0, "batches": 0,
                         "opaque_batches": 0, "transparent_batches": 0}


def test_stats_track_each_operation():
    r = renderer()
    submit(r, "p1", material="m1", blend="opaque", texture="t1")
    submit(r, "p2", material="m2", blend="alpha", texture="t2")
    with pytest.raises(pr.ParticleError) as exc:
        submit(r, "", material="m1", blend="opaque", texture="t1")
    assert exc.value.code == "PARTICLE_INVALID"
    r.remove("p2")
    assert r.stats() == {"submitted": 2, "removed": 1, "rejected": 1,
                         "particles": 1, "batches": 1,
                         "opaque_batches": 1, "transparent_batches": 0}


def test_camera_move_reverses_transparent_order():
    r = renderer(camera_position=(0.0, 0.0, 0.0))
    assert r.camera_position() == (0.0, 0.0, 0.0)
    for particle_id, z in (("p2", 2.0), ("p5", 5.0), ("p8", 8.0)):
        submit(r, particle_id, material="smoke", blend="alpha",
               texture="smoke.tex", position=(0.0, 0.0, z))
    assert r.draw_plan()[0].particle_ids == ("p8", "p5", "p2")
    r.set_camera_position((0.0, 0.0, 10.0))
    assert r.camera_position() == (0.0, 0.0, 10.0)
    assert r.draw_plan()[0].particle_ids == ("p2", "p5", "p8")
    with pytest.raises(pr.ParticleError) as exc:
        r.set_camera_position((0.0, "near", 0.0))
    assert exc.value.code == "CAMERA_INVALID"
    assert r.camera_position() == (0.0, 0.0, 10.0)


def test_snapshot_is_detached_and_restore_roundtrips():
    r = renderer(camera_position=(0.0, 0.0, 1.0))
    submit(r, "p1", material="smoke", blend="alpha",
           texture="smoke.tex", position=(0.0, 0.0, 7.0))
    submit(r, "p2", material="rock", blend="opaque",
           texture="rock.tex", position=(0.0, 0.0, 3.0))
    state = r.snapshot()
    pristine = copy.deepcopy(state)
    assert set(state) == {"version", "particles", "camera", "counters"}
    state["particles"].clear()
    state["counters"]["submitted"] = 99
    assert r.stats()["submitted"] == 2
    assert r.stats()["particles"] == 2

    clone = renderer()
    clone.restore(pristine)
    assert clone.camera_position() == (0.0, 0.0, 1.0)
    assert clone.stats()["submitted"] == 2
    assert clone.particle("p1").texture == "smoke.tex"
    assert [(batch.material, batch.layer) for batch in clone.build_batches()] == [
        ("rock", "opaque"), ("smoke", "transparent")]


def test_restore_rejects_malformed_state():
    r = renderer()
    submit(r, "p1", material="smoke", blend="alpha", texture="smoke.tex")
    bad_states = [
        None,
        {},
        {"version": 2, "particles": [], "camera": [0.0, 0.0, 0.0],
         "counters": dict(COUNTERS)},
        {"version": 1, "particles": "nope", "camera": [0.0, 0.0, 0.0],
         "counters": dict(COUNTERS)},
        {"version": 1, "particles": [], "camera": [0.0, 0.0],
         "counters": dict(COUNTERS)},
        {"version": 1, "particles": [], "camera": [0.0, 0.0, 0.0],
         "counters": {"submitted": 0}},
        {"version": 1, "particles": [{"particle_id": "x"}],
         "camera": [0.0, 0.0, 0.0], "counters": dict(COUNTERS)},
    ]
    for bad in bad_states:
        with pytest.raises(pr.ParticleError) as exc:
            r.restore(bad)
        assert exc.value.code == "SNAPSHOT_INVALID"
    assert r.stats()["particles"] == 1
    assert r.particle("p1").material == "smoke"
    assert [batch.particle_ids for batch in r.build_batches()] == [("p1",)]
