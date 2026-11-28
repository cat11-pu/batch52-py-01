import copy

import pytest

import vertex_ao_baker as ao


TETRA = [(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)]
FACES = (0, 1, 2, 0, 1, 3, 0, 2, 3, 1, 2, 3)


def baker(mesh=True, occluders=(), **kwargs):
    kwargs.setdefault("samples", 16)
    worker = ao.VertexAoBaker(**kwargs)
    if mesh:
        worker.set_mesh(ao.Mesh(positions=tuple(TETRA), indices=FACES))
    if occluders:
        worker.set_occluders(list(occluders))
    return worker


def test_set_mesh_rejects_malformed_input():
    worker = baker(mesh=False)
    bad = [
        ao.Mesh(positions=((0.0, 0.0, 0.0),), indices=(0, 1, 0)),
        ao.Mesh(positions=((0.0, 0.0, 0.0),), indices=(0, 0, 1)),
        ao.Mesh(positions=(), indices=()),
        "not-a-mesh",
    ]
    for mesh in bad:
        with pytest.raises(ao.AoError) as exc:
            worker.set_mesh(mesh)
        assert exc.value.code == "AO_INVALID_MESH"
    assert worker.baked_count() == 0
    assert worker.pending() == 0


def test_occluded_hits_sphere_within_distance():
    worker = baker(mesh=False, occluders=[((0.0, 0.0, 5.0), 1.0)])
    assert worker.occluded((0.0, 0.0, 0.0), (0.0, 0.0, 1.0), 10.0) is True
    assert worker.occluded((0.0, 0.0, 0.0), (0.0, 0.0, -1.0), 10.0) is False
    assert worker.occluded((0.0, 0.0, 0.0), (0.0, 0.0, 1.0), 3.0) is False


def test_occluded_rejects_zero_direction():
    worker = baker(mesh=False)
    with pytest.raises(ao.AoError) as exc:
        worker.occluded((0.0, 0.0, 0.0), (0.0, 0.0, 0.0), 1.0)
    assert exc.value.code == "AO_INVALID_DIRECTION"


def test_build_bakes_every_queued_vertex():
    worker = baker()
    assert worker.pending() == 4
    assert worker.build() == 4
    assert worker.pending() == 0
    assert worker.baked_count() == 4
    assert worker.stats() == {"vertices": 4, "baked": 4, "pending": 0,
                              "samples": 16, "bakes": 4, "dirty": 0}


def test_ao_values_are_normalized_and_open_sky_is_one():
    worker = baker()
    worker.build()
    for vertex_id in range(4):
        value = worker.ao_for(vertex_id)
        assert isinstance(value, float)
        assert 0.0 <= value <= 1.0
        assert value == 1.0


def test_vertex_inside_occluder_is_fully_shadowed():
    worker = baker(occluders=[((0.0, 0.0, 0.0), 5.0)])
    worker.build()
    assert worker.ao_for(0) == 0.0


def test_build_is_deterministic_across_instances():
    first = baker(occluders=[((0.0, 0.0, 0.4), 0.3)])
    second = baker(occluders=[((0.0, 0.0, 0.4), 0.3)])
    first.build()
    second.build()
    assert first.results() == second.results()


def test_budget_bakes_partially_and_resumes():
    worker = baker()
    assert worker.build(budget=2) == 2
    assert worker.pending() == 2
    assert worker.baked_count() == 2
    assert worker.build() == 2
    assert worker.pending() == 0
    assert worker.baked_count() == 4


def test_ao_for_unbaked_vertex_raises():
    worker = baker()
    with pytest.raises(ao.AoError) as exc:
        worker.ao_for(1)
    assert exc.value.code == "AO_NOT_BAKED"


def test_dirty_rejects_unknown_vertex():
    worker = baker()
    with pytest.raises(ao.AoError) as exc:
        worker.dirty([0, 9])
    assert exc.value.code == "AO_INVALID_VERTEX"
    assert worker.pending() == 4


def test_dirty_rebakes_only_marked_vertices():
    worker = baker()
    worker.build()
    assert worker.stats()["bakes"] == 4
    assert worker.dirty([0]) == 1
    assert worker.dirty([0]) == 0
    assert worker.pending() == 1
    assert worker.build() == 1
    assert worker.stats()["bakes"] == 5
    assert worker.baked_count() == 4


def test_nearby_occluder_darkens_baked_vertex():
    clear = baker()
    clear.build()
    assert clear.ao_for(0) == 1.0
    blocked = baker(occluders=[((0.0, 0.0, 0.5), 0.2)])
    blocked.build()
    assert blocked.ao_for(0) < 1.0


def test_sample_directions_are_unit_hemisphere_vectors():
    worker = baker(mesh=False, samples=8)
    directions = worker.sample_directions((0.0, 0.0, 1.0))
    assert len(directions) == 8
    for direction in directions:
        assert len(direction) == 3
        norm = sum(component * component for component in direction) ** 0.5
        assert abs(norm - 1.0) < 1e-9
        assert direction[2] >= -1e-9
    assert directions == worker.sample_directions((0.0, 0.0, 1.0))


def test_snapshot_is_detached_and_restore_roundtrips():
    worker = baker(occluders=[((0.0, 0.0, 0.4), 0.3)])
    worker.build()
    worker.dirty([2])
    state = worker.snapshot()
    pristine = copy.deepcopy(state)
    state["results"][0] = 0.0
    assert worker.ao_for(0) > 0.0

    clone = ao.VertexAoBaker(samples=16)
    clone.restore(pristine)
    assert clone.baked_count() == 4
    assert clone.pending() == 1
    assert clone.ao_for(0) == pytest.approx(worker.ao_for(0))
    assert clone.build() == 1


def test_restore_rejects_malformed_state():
    worker = baker()
    worker.build()
    bad_states = [
        None,
        {},
        {"version": 1, "positions": TETRA, "indices": FACES, "results": {},
         "queue": [], "occluders": [], "samples": 16, "radius": 1.0,
         "bakes": 0, "dirty": 0},
        {"version": 1, "positions": TETRA, "indices": FACES,
         "results": {0: 1.5}, "queue": [], "occluders": [], "samples": 16,
         "radius": 1.0, "bakes": 0, "dirty": 0},
    ]
    for bad in bad_states:
        with pytest.raises(ao.AoError) as exc:
            worker.restore(bad)
        assert exc.value.code == "AO_SNAPSHOT_INVALID"
    assert worker.baked_count() == 4
    assert worker.ao_for(0) == 1.0
