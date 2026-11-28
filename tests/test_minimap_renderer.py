import threading

import pytest

import minimap_renderer as ms


def renderer(**kwargs):
    return ms.MinimapRenderer(**kwargs)


def test_default_view_and_centre_projection():
    mini = renderer()
    assert mini.view() == {"center": (0.0, 0.0), "zoom": 1.0,
                           "rotation_mode": "north", "rotation_deg": 0.0,
                           "radius": 100.0, "shape": "circle"}
    point = mini.project((0.0, 0.0))
    assert (point.x, point.y, point.angle_deg, point.clamped) == (0.0, 0.0, 0.0, False)
    assert mini.stats() == {"markers": 0, "added": 0, "removed": 0, "moved": 0,
                            "refreshes": 0, "rejected": 0}


def test_project_applies_zoom_and_center_delta():
    mini = renderer()
    mini.set_view((100.0, -50.0), 2.0)
    point = mini.project((110.0, -60.0))
    assert (point.x, point.y) == (20.0, -20.0)
    assert point.clamped is False


def test_project_reports_direction_angle():
    mini = renderer()
    assert mini.project((10.0, 10.0)).angle_deg == 45.0
    assert mini.project((0.0, 10.0)).angle_deg == 90.0
    assert mini.project((-10.0, 0.0)).angle_deg == 180.0
    assert mini.project((0.0, -10.0)).angle_deg == 270.0


def test_camera_mode_rotates_projection():
    mini = renderer()
    mini.set_view((0.0, 0.0), 1.0, rotation_mode="camera", rotation_deg=90.0)
    point = mini.project((10.0, 0.0))
    assert point.x == pytest.approx(0.0, abs=1e-9)
    assert point.y == pytest.approx(-10.0, abs=1e-9)
    assert point.angle_deg == pytest.approx(270.0, abs=1e-9)
    mini.set_view((0.0, 0.0), 1.0, rotation_mode="north")
    plain = mini.project((10.0, 0.0))
    assert (plain.x, plain.y) == (10.0, 0.0)


def test_markers_respect_layer_visibility():
    mini = renderer()
    mini.add_marker("b", (10.0, 0.0))
    mini.add_marker("a", (0.0, 10.0))
    mini.add_marker("c", (0.0, 0.0), kind="quest", layer=1)
    assert mini.visible_layers() == (0,)
    views = mini.markers()
    assert [view.marker_id for view in views] == ["a", "b"]
    assert [view.kind for view in views] == ["unit", "unit"]
    assert all(view.count == 1 for view in views)
    mini.set_layer_visible(1, True)
    assert mini.visible_layers() == (0, 1)
    assert [view.marker_id for view in mini.markers()] == ["a", "b", "c"]
    mini.set_layer_visible(0, False)
    assert [view.marker_id for view in mini.markers()] == ["c"]
    assert mini.stats()["added"] == 3


def test_duplicate_marker_is_refused():
    mini = renderer()
    mini.add_marker("unit-1", (1.0, 2.0))
    with pytest.raises(ms.MinimapError) as exc:
        mini.add_marker("unit-1", (3.0, 4.0))
    assert exc.value.code == "MINIMAP_DUPLICATE_MARKER"
    assert mini.stats()["markers"] == 1
    assert mini.stats()["rejected"] == 1


def test_remove_and_move_require_known_marker():
    mini = renderer()
    mini.add_marker("a", (0.0, 0.0))
    assert mini.move_marker("a", (5.0, 0.0)).pos == (5.0, 0.0)
    with pytest.raises(ms.MinimapError) as exc:
        mini.move_marker("ghost", (0.0, 0.0))
    assert exc.value.code == "MINIMAP_UNKNOWN_MARKER"
    with pytest.raises(ms.MinimapError) as exc:
        mini.remove_marker("ghost")
    assert exc.value.code == "MINIMAP_UNKNOWN_MARKER"
    assert mini.remove_marker("a") == 1
    assert mini.stats()["removed"] == 1
    assert mini.stats()["rejected"] == 2
    assert mini.markers() == ()


def test_marker_capacity_is_enforced():
    mini = renderer(max_markers=2)
    mini.add_marker("a", (0.0, 0.0))
    mini.add_marker("b", (1.0, 0.0))
    with pytest.raises(ms.MinimapError) as exc:
        mini.add_marker("c", (2.0, 0.0))
    assert exc.value.code == "MINIMAP_CAPACITY_EXCEEDED"
    assert [view.marker_id for view in mini.markers()] == ["a", "b"]


def test_markers_cluster_within_threshold():
    mini = renderer(cluster_px=6.0, cluster_zoom=2.0)
    mini.add_marker("b", (4.0, 0.0))
    mini.add_marker("a", (0.0, 0.0))
    mini.add_marker("z", (50.0, 0.0))
    views = mini.markers()
    assert [(view.marker_id, view.count) for view in views] == [("a", 2), ("z", 1)]
    assert views[0].x == 0.0
    assert views[1].x == 50.0


def test_cluster_threshold_uses_screen_distance():
    mini = renderer(cluster_px=6.0, cluster_zoom=3.0)
    mini.add_marker("a", (0.0, 0.0))
    mini.add_marker("b", (4.0, 0.0))
    assert [view.count for view in mini.markers()] == [2]
    mini.set_view((0.0, 0.0), 2.0)
    assert [(view.marker_id, view.count) for view in mini.markers()] == [("a", 1), ("b", 1)]


def test_cluster_representative_is_smallest_id():
    mini = renderer(cluster_px=6.0, cluster_zoom=2.0)
    mini.add_marker("b", (0.0, 0.0))
    mini.add_marker("a", (3.0, 0.0))
    views = mini.markers()
    assert len(views) == 1
    assert views[0].marker_id == "a"
    assert views[0].x == 3.0
    assert views[0].count == 2


def test_invalid_view_and_marker_arguments_are_refused():
    mini = renderer()
    bad_views = [
        ((0.0, 0.0), 0.0, "north", 0.0),
        ((0.0, 0.0), -1.0, "north", 0.0),
        ((0.0,), 1.0, "north", 0.0),
        ((0.0, 0.0), 1.0, "tilted", 0.0),
        ((0.0, 0.0), 1.0, "camera", "90"),
    ]
    for center, zoom, mode, angle in bad_views:
        with pytest.raises(ms.MinimapError) as exc:
            mini.set_view(center, zoom, rotation_mode=mode, rotation_deg=angle)
        assert exc.value.code == "MINIMAP_INVALID_REQUEST"
    bad_markers = [
        ("", (0.0, 0.0), "unit", 0),
        ("a", (0.0,), "unit", 0),
        ("a", (0.0, 0.0), "", 0),
        ("a", (0.0, 0.0), "unit", -1),
    ]
    for marker_id, pos, kind, layer in bad_markers:
        with pytest.raises(ms.MinimapError) as exc:
            mini.add_marker(marker_id, pos, kind, layer)
        assert exc.value.code == "MINIMAP_INVALID_REQUEST"
    assert mini.view()["zoom"] == 1.0
    assert mini.markers() == ()
    assert mini.stats()["rejected"] == 9


def test_refresh_moves_markers_after_interval():
    mini = renderer(refresh_hz=2.0)
    mini.add_marker("a", (0.0, 0.0))
    assert mini.refresh([("a", (10.0, 0.0))], now=0.0) == 1
    assert mini.markers()[0].x == 10.0
    assert mini.refresh([("a", (30.0, 0.0))], now=2.0) == 1
    assert mini.markers()[0].x == 30.0
    assert mini.stats()["refreshes"] == 2


def test_snapshot_restore_roundtrip_and_malformed_state():
    mini = renderer(cluster_px=5.0, cluster_zoom=1.5)
    mini.set_view((10.0, 20.0), 0.75, rotation_mode="camera", rotation_deg=45.0)
    mini.add_marker("a", (30.0, 40.0), kind="quest", layer=2)
    mini.add_marker("b", (31.0, 40.0))
    mini.set_layer_visible(2, True)
    state = mini.snapshot()
    assert set(state) == {"version", "view", "markers", "layers", "counters"}
    assert state["version"] == ms.SNAPSHOT_VERSION
    assert tuple(state["view"]["center"]) == (10.0, 20.0)
    assert list(state["layers"]) == [0, 2]

    clone = renderer(cluster_px=5.0, cluster_zoom=1.5)
    clone.restore(state)
    assert clone.view()["zoom"] == 0.75
    assert [(view.marker_id, view.count) for view in clone.markers()] == [("a", 2)]
    assert clone.stats() == mini.stats()

    bad_states = [
        None,
        {},
        dict(state, version=2),
        dict(state, view={"center": [0.0, 0.0]}),
        dict(state, markers={}),
        dict(state, layers="0"),
        dict(state, counters={}),
    ]
    for bad in bad_states:
        with pytest.raises(ms.MinimapError) as exc:
            mini.restore(bad)
        assert exc.value.code == "MINIMAP_SNAPSHOT_INVALID"
    assert mini.view()["zoom"] == 0.75
    assert len(mini.markers()) == 1


def test_concurrent_marker_registration_and_projection():
    mini = renderer(max_markers=200)
    errors = []
    barrier = threading.Barrier(8)

    def worker(base):
        try:
            barrier.wait(timeout=5)
            for index in range(4):
                mini.add_marker("m%d-%d" % (base, index), (float(base), float(index)))
                mini.project((float(base), float(index)))
        except Exception as exc:  # pragma: no cover - reported through errors
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker, args=(base,)) for base in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert len(mini.markers()) == 32
    assert mini.stats()["added"] == 32
    assert mini.stats()["markers"] == 32
