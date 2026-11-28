import threading

import pytest

import voxel_greedy_mesher as vgm

Mesher = vgm.VoxelGreedyMesher
Quad = vgm.Quad


def test_single_voxel_emits_six_quads():
    mesher = Mesher()
    mesher.set_voxel(0, 0, 0, 5)
    result = mesher.build((0, 0, 0))
    quads = result["quads"]
    assert len(quads) == 6
    assert all(isinstance(quad, Quad) for quad in quads)
    assert [quad.area() for quad in quads] == [1, 1, 1, 1, 1, 1]
    assert result["vertices"] == 24
    assert result["completed"] is True
    assert result["remaining"] == 0


def test_face_planes_and_signs():
    mesher = Mesher()
    mesher.set_voxel(0, 0, 0, 1)
    quads = mesher.build((0, 0, 0))["quads"]
    assert [(quad.axis, quad.sign, quad.plane) for quad in quads] == [
        ("x", -1, 0),
        ("x", 1, 1),
        ("y", -1, 0),
        ("y", 1, 1),
        ("z", -1, 0),
        ("z", 1, 1),
    ]


def test_empty_chunk_emits_nothing():
    mesher = Mesher()
    result = mesher.build((2, 0, 0))
    assert result["quads"] == []
    assert result["vertices"] == 0
    assert result["completed"] is True


def test_get_set_clear_voxel():
    mesher = Mesher()
    assert mesher.get_voxel(3, 4, 5) == 0
    mesher.set_voxel(3, 4, 5, 7)
    assert mesher.get_voxel(3, 4, 5) == 7
    mesher.clear_voxel(3, 4, 5)
    assert mesher.get_voxel(3, 4, 5) == 0


def test_out_of_range_coordinates_rejected():
    mesher = Mesher()
    bad_coords = [(16, 0, 0), (0, -1, 0), (0, 0, 99)]
    for x, y, z in bad_coords:
        with pytest.raises(vgm.MeshError) as exc:
            mesher.set_voxel(x, y, z, 1)
        assert exc.value.code == "VOXEL_OUT_OF_RANGE"
        with pytest.raises(vgm.MeshError) as exc:
            mesher.get_voxel(x, y, z)
        assert exc.value.code == "VOXEL_OUT_OF_RANGE"


def test_invalid_material_and_ao_rejected():
    mesher = Mesher()
    with pytest.raises(vgm.MeshError) as exc:
        mesher.set_voxel(0, 0, 0, -1)
    assert exc.value.code == "VOXEL_INVALID_MATERIAL"
    with pytest.raises(vgm.MeshError) as exc:
        mesher.set_voxel(0, 0, 0, 1, ao=-1)
    assert exc.value.code == "VOXEL_INVALID_AO"


def test_two_voxels_cull_internal_face():
    mesher = Mesher()
    mesher.set_voxel(0, 0, 0, 1)
    mesher.set_voxel(1, 0, 0, 1)
    quads = mesher.build((0, 0, 0))["quads"]
    assert len(quads) == 6
    assert ("x", 1, 1) not in [(quad.axis, quad.sign, quad.plane)
                               for quad in quads]


def test_greedy_merge_covers_area():
    mesher = Mesher()
    mesher.set_voxel(0, 0, 0, 1)
    mesher.set_voxel(1, 0, 0, 1)
    quads = mesher.build((0, 0, 0))["quads"]
    tops = [quad for quad in quads if quad.axis == "y" and quad.sign == 1]
    assert len(tops) == 1
    assert (tops[0].u0, tops[0].u1) == (0, 2)
    assert (tops[0].v0, tops[0].v1) == (0, 1)
    assert tops[0].area() == 2


def test_merged_quads_keep_material():
    mesher = Mesher()
    mesher.set_voxel(0, 0, 0, 3)
    mesher.set_voxel(1, 0, 0, 3)
    quads = mesher.build((0, 0, 0))["quads"]
    assert [quad.material for quad in quads] == [3, 3, 3, 3, 3, 3]


def test_build_is_deterministic():
    def run():
        mesher = Mesher()
        for x in range(2):
            for y in range(2):
                mesher.set_voxel(x, y, 0, 4)
        return mesher.build((0, 0, 0))["quads"]

    assert run() == run()


def test_neighbor_provider_queried_at_boundary():
    mesher = Mesher()
    calls = []

    def provider(chunk_pos, x, y, z):
        calls.append((chunk_pos, x, y, z))
        return 0

    mesher.neighbor_chunk((1, 0, 0), provider)
    mesher.neighbor_chunk((-1, 0, 0), provider)
    mesher.set_voxel(0, 0, 0, 1)
    result = mesher.build((3, 4, 5))
    assert ((4, 4, 5), 0, 0, 0) in calls
    assert ((2, 4, 5), 15, 0, 0) in calls
    assert len(result["quads"]) == 6


def test_dirty_queue_dedupes_and_build_removes():
    mesher = Mesher()
    mesher.mark_dirty((1, 0, 0))
    mesher.mark_dirty((0, 0, 0))
    mesher.mark_dirty((1, 0, 0))
    assert mesher.dirty() == [(0, 0, 0), (1, 0, 0)]
    mesher.build((0, 0, 0))
    assert mesher.dirty() == [(1, 0, 0)]


def test_quad_budget_validation():
    mesher = Mesher()
    with pytest.raises(vgm.MeshError) as exc:
        mesher.set_quad_budget(0)
    assert exc.value.code == "BUDGET_INVALID"
    mesher.set_quad_budget(8)
    assert mesher.stats()["quad_budget"] == 8


def test_snapshot_restore_and_detached():
    mesher = Mesher()
    mesher.set_voxel(0, 0, 0, 2)
    mesher.set_voxel(1, 0, 0, 2)
    state = mesher.snapshot()
    assert set(state) == {"version", "chunk_size", "quad_budget",
                          "voxels", "dirty"}
    mesher.clear_voxel(0, 0, 0)
    mesher.restore(state)
    assert mesher.get_voxel(0, 0, 0) == 2
    state["voxels"].clear()
    assert mesher.get_voxel(1, 0, 0) == 2
    assert len(mesher.build((0, 0, 0))["quads"]) == 6


def test_concurrent_set_voxel_records_all():
    mesher = Mesher()
    errors = []

    def worker(index):
        try:
            mesher.set_voxel(index, 0, 0, 1)
        except Exception as exc:  # pragma: no cover - surfaced through errors
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker, args=(index,))
               for index in range(16)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert sum(mesher.get_voxel(x, 0, 0) for x in range(16)) == 16
