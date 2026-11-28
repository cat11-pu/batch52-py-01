import threading

import pytest

import mesh_weld_deduper as mwd

Deduper = mwd.MeshWeldDeduper


def vertex(x, y, z, **extra):
    payload = {"pos": (x, y, z)}
    payload.update(extra)
    return payload


QUAD_VERTICES = [
    vertex(0.0, 0.0, 0.0),
    vertex(1.0, 0.0, 0.0),
    vertex(0.0, 1.0, 0.0),
    vertex(0.0, 0.0, 0.0),
]
QUAD_INDICES = [0, 1, 2, 1, 2, 3]


def test_weld_merges_identical_positions():
    deduper = Deduper()
    result = deduper.weld(QUAD_VERTICES, QUAD_INDICES, 0.001)
    assert len(result["vertices"]) == 3
    assert result["welded"] == 1
    assert [item["pos"] for item in result["vertices"]] == [
        (0.0, 0.0, 0.0),
        (1.0, 0.0, 0.0),
        (0.0, 1.0, 0.0),
    ]


def test_weld_keeps_distant_vertices_separate():
    deduper = Deduper()
    vertices = [vertex(0.0, 0.0, 0.0), vertex(2.0, 0.0, 0.0),
                vertex(0.0, 2.0, 0.0)]
    result = deduper.weld(vertices, [0, 1, 2], 0.001)
    assert len(result["vertices"]) == 3
    assert result["welded"] == 0


def test_weld_preserves_first_occurrence_order():
    deduper = Deduper()
    vertices = [
        vertex(5.0, 0.0, 0.0),
        vertex(0.0, 0.0, 0.0),
        vertex(0.0, 1.0, 0.0),
        vertex(5.0, 0.0, 0.0),
        vertex(1.0, 0.0, 0.0),
        vertex(1.0, 1.0, 0.0),
    ]
    result = deduper.weld(vertices, [0, 1, 2, 3, 4, 5], 0.001)
    assert [item["pos"] for item in result["vertices"]] == [
        (5.0, 0.0, 0.0),
        (0.0, 0.0, 0.0),
        (0.0, 1.0, 0.0),
        (1.0, 0.0, 0.0),
        (1.0, 1.0, 0.0),
    ]


def test_weld_remaps_triangle_indices():
    deduper = Deduper()
    vertices = [
        vertex(5.0, 0.0, 0.0),
        vertex(0.0, 0.0, 0.0),
        vertex(0.0, 1.0, 0.0),
        vertex(5.0, 0.0, 0.0),
        vertex(1.0, 0.0, 0.0),
        vertex(1.0, 1.0, 0.0),
    ]
    result = deduper.weld(vertices, [0, 1, 2, 3, 4, 5], 0.001)
    assert result["indices"] == [0, 1, 2, 0, 3, 4]


def test_weld_is_idempotent():
    deduper = Deduper()
    first = deduper.weld(QUAD_VERTICES, QUAD_INDICES, 0.001)
    second = deduper.weld(first["vertices"], first["indices"], 0.001)
    assert second["vertices"] == first["vertices"]
    assert second["indices"] == first["indices"]
    assert second["welded"] == 0


def test_weld_counts_merged_vertices():
    deduper = Deduper()
    vertices = [
        vertex(0.0, 0.0, 0.0),
        vertex(1.0, 0.0, 0.0),
        vertex(0.0, 1.0, 0.0),
        vertex(0.0, 0.0, 0.0),
        vertex(1.0, 0.0, 0.0),
        vertex(0.0, 0.0, 1.0),
    ]
    result = deduper.weld(vertices, [0, 1, 2, 3, 4, 5], 0.001)
    assert len(result["vertices"]) == 4
    assert result["welded"] == 2


def test_weld_keeps_valid_triangles():
    deduper = Deduper()
    result = deduper.weld(QUAD_VERTICES, QUAD_INDICES, 0.001)
    assert result["removed_triangles"] == 0
    assert len(result["indices"]) == 6
    assert len(result["indices"]) % 3 == 0


def test_weld_rejects_nonpositive_epsilon():
    deduper = Deduper()
    for epsilon in (0.0, -0.001):
        with pytest.raises(mwd.WeldError) as exc:
            deduper.weld(QUAD_VERTICES, QUAD_INDICES, epsilon)
        assert exc.value.code == "WELD_INVALID_EPSILON"


def test_weld_rejects_index_out_of_range():
    deduper = Deduper()
    vertices = [vertex(0.0, 0.0, 0.0), vertex(1.0, 0.0, 0.0),
                vertex(0.0, 1.0, 0.0)]
    for indices in ([0, 1, 9], [0, -1, 2]):
        with pytest.raises(mwd.WeldError) as exc:
            deduper.weld(vertices, indices, 0.001)
        assert exc.value.code == "WELD_INVALID_INDEX"


def test_weld_rejects_malformed_vertices():
    deduper = Deduper()
    with pytest.raises(mwd.WeldError) as exc:
        deduper.weld([{"pos": (0.0, 0.0)}], [0, 0, 0], 0.001)
    assert exc.value.code == "WELD_INVALID_MESH"

    good = [vertex(0.0, 0.0, 0.0), vertex(1.0, 0.0, 0.0),
            vertex(0.0, 1.0, 0.0)]
    with pytest.raises(mwd.WeldError) as exc:
        deduper.weld(good, [0, 1, 2, 0], 0.001)
    assert exc.value.code == "WELD_INVALID_INDEX_MESH"


def test_bounds_of_welded_result():
    deduper = Deduper()
    vertices = [
        vertex(0.0, 0.0, 0.0),
        vertex(2.0, 0.0, 0.0),
        vertex(0.0, 3.0, 0.0),
        vertex(0.0, 3.0, 0.0),
    ]
    result = deduper.weld(vertices, [0, 1, 2, 1, 3, 0], 0.001)
    assert deduper.bounds(result["vertices"]) == ((0.0, 0.0, 0.0),
                                                  (2.0, 3.0, 0.0))


def test_normalize_weights_truncates_and_normalizes():
    deduper = Deduper(max_influences=4)
    weights = [("a", 0.5), ("b", 0.3), ("c", 0.2), ("d", 0.1), ("e", 0.05)]
    normalized = deduper.normalize_weights(weights)
    assert [bone for bone, _ in normalized] == ["a", "b", "c", "d"]
    assert sum(weight for _, weight in normalized) == pytest.approx(1.0)


def test_normalize_weights_drops_nonpositive():
    deduper = Deduper()
    normalized = deduper.normalize_weights(
        [("a", 0.5), ("b", 0.0), ("c", -0.2), ("d", 0.5)])
    assert normalized == [("a", 0.5), ("d", 0.5)]

    with pytest.raises(mwd.WeldError) as exc:
        deduper.normalize_weights([("a", 0.0), ("b", -1.0)])
    assert exc.value.code == "WELD_INVALID_WEIGHTS"


def test_snapshot_restore_and_detached():
    deduper = Deduper(max_influences=4)
    deduper.set_max_influences(2)
    state = deduper.snapshot()
    assert set(state) == {"version", "max_influences", "uv_threshold",
                          "normal_threshold", "stats"}
    deduper.set_max_influences(6)
    deduper.restore(state)
    assert deduper.config()["max_influences"] == 2
    state["max_influences"] = 99
    assert deduper.config()["max_influences"] == 2


def test_concurrent_welds_are_consistent():
    deduper = Deduper()
    results = []
    errors = []

    def worker():
        try:
            results.append(deduper.weld(QUAD_VERTICES, QUAD_INDICES, 0.001))
        except Exception as exc:  # pragma: no cover - surfaced through errors
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert len(results) == 8
    assert all(result == results[0] for result in results)
