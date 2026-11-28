import copy

import pytest

import spline_mesh_builder as sm


SQUARE = [(-1.0, -1.0), (1.0, -1.0), (1.0, 1.0), (-1.0, 1.0)]


def builder(spline=None, profile=None, **kwargs):
    b = sm.SplineMeshBuilder(**kwargs)
    if spline is not None:
        b.set_spline(spline)
    if profile is not None:
        b.set_profile(profile)
    return b


def approx(values):
    return pytest.approx(list(values), abs=1e-9)


def test_set_spline_drops_zero_length_spans():
    b = builder()
    kept = b.set_spline([(0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (2.0, 0.0, 0.0)])
    assert kept == 2
    assert b.control_count() == 2
    assert b.segment_count() == 1
    assert b.arc_lengths() == approx((0.0, 2.0))


def test_set_spline_rejects_bad_points():
    b = builder()
    with pytest.raises(sm.SplineError) as exc:
        b.set_spline([(0.0, 0.0, 0.0)])
    assert exc.value.code == "SE_INVALID_SPLINE"
    with pytest.raises(sm.SplineError) as exc:
        b.set_spline([(0.0, 0.0, 0.0), (float("nan"), 0.0, 0.0)])
    assert exc.value.code == "SE_INVALID_SPLINE"
    assert b.control_count() == 0


def test_closed_spline_drops_duplicate_closing_point():
    b = builder()
    kept = b.set_spline(
        [(0.0, 0.0, 0.0), (4.0, 0.0, 0.0), (4.0, 0.0, 4.0), (0.0, 0.0, 4.0),
         (0.0, 0.0, 0.0)],
        closed=True,
    )
    assert kept == 4
    assert b.segment_count() == 4
    assert len(b.arc_lengths()) == 5
    assert b.arc_lengths()[-1] == pytest.approx(16.0)


def test_set_profile_requires_three_points():
    b = builder()
    with pytest.raises(sm.SplineError) as exc:
        b.set_profile([(0.0, 0.0), (1.0, 0.0)])
    assert exc.value.code == "SE_INVALID_PROFILE"
    assert b.profile_count() == 0


def test_arc_lengths_follow_control_point_chords():
    b = builder()
    b.set_spline([(0.0, 0.0, 0.0), (3.0, 0.0, 0.0), (3.0, 4.0, 0.0)])
    assert b.arc_lengths() == approx((0.0, 3.0, 8.0))


def test_ring_frames_are_orthonormal_on_straight_spline():
    b = builder(spline=[(0.0, 0.0, 0.0), (10.0, 0.0, 0.0)])
    rings = b.ring_frames(2)
    assert len(rings) == 3
    assert rings[0].origin == pytest.approx((0.0, 0.0, 0.0))
    assert rings[-1].origin == pytest.approx((10.0, 0.0, 0.0))
    for earlier, later in zip(rings, rings[1:]):
        assert later.origin[0] > earlier.origin[0]
    for ring in rings:
        assert ring.tangent == pytest.approx((1.0, 0.0, 0.0))
        assert ring.normal == pytest.approx(rings[0].normal)
        assert ring.binormal == pytest.approx(rings[0].binormal)
        assert abs(ring.normal[0] ** 2 + ring.normal[1] ** 2 + ring.normal[2] ** 2 - 1.0) < 1e-9
        assert abs(sum(a * c for a, c in zip(ring.normal, ring.tangent))) < 1e-9
        assert abs(sum(a * c for a, c in zip(ring.binormal, ring.tangent))) < 1e-9


def test_ring_frames_stay_continuous_across_a_bend():
    b = builder(spline=[(0.0, 0.0, 0.0), (10.0, 0.0, 0.0), (10.0, 0.0, 10.0)])
    rings = b.ring_frames(8)
    assert len(rings) == 17
    previous = rings[0]
    for ring in rings:
        assert all(math_value == math_value for math_value in ring.normal)
        assert abs(sum(a * c for a, c in zip(ring.normal, ring.tangent))) < 1e-9
        assert abs(sum(a * c for a, c in zip(ring.binormal, ring.tangent))) < 1e-9
        if ring is not previous:
            dot = sum(a * c for a, c in zip(previous.normal, ring.normal))
            assert dot > 0.9
            previous = ring


def test_build_open_surface_has_expected_counts():
    b = builder(spline=[(0.0, 0.0, 0.0), (10.0, 0.0, 0.0)], profile=SQUARE)
    mesh = b.build(2)
    assert mesh["rings"] == 3
    assert mesh["profile"] == 4
    assert len(mesh["positions"]) == 12
    assert len(mesh["normals"]) == 12
    assert len(mesh["uvs"]) == 12
    assert len(mesh["indices"]) == 48


def test_build_indices_reference_existing_vertices():
    b = builder(spline=[(0.0, 0.0, 0.0), (10.0, 0.0, 0.0)], profile=SQUARE)
    mesh = b.build(3)
    assert len(mesh["indices"]) % 3 == 0
    assert min(mesh["indices"]) == 0
    assert max(mesh["indices"]) == len(mesh["positions"]) - 1
    assert set(mesh["indices"]) == set(range(len(mesh["positions"])))


def test_build_uv_u_follows_profile_order():
    b = builder(spline=[(0.0, 0.0, 0.0), (10.0, 0.0, 0.0)], profile=SQUARE)
    mesh = b.build(1)
    first_ring = [uv[0] for uv in mesh["uvs"][:4]]
    assert first_ring == pytest.approx([0.0, 0.25, 0.5, 0.75])
    assert all(0.0 <= uv[0] <= 1.0 for uv in mesh["uvs"])
    assert all(uv[1] >= 0.0 for uv in mesh["uvs"])


def test_build_bounds_match_profile_extent():
    b = builder(spline=[(0.0, 0.0, 0.0), (10.0, 0.0, 0.0)], profile=SQUARE)
    low, high = b.bounds(b.build(2))
    assert high[0] - low[0] == pytest.approx(10.0)
    assert high[1] - low[1] == pytest.approx(2.0)
    assert high[2] - low[2] == pytest.approx(2.0)


def test_build_is_deterministic():
    first = builder(spline=[(0.0, 0.0, 0.0), (5.0, 0.0, 2.0)], profile=SQUARE)
    second = builder(spline=[(0.0, 0.0, 0.0), (5.0, 0.0, 2.0)], profile=SQUARE)
    left = first.build(4, uv_scale=8.0)
    right = second.build(4, uv_scale=8.0)
    assert left == right


def test_build_requires_ready_state_and_positive_segments():
    b = builder(profile=SQUARE)
    with pytest.raises(sm.SplineError) as exc:
        b.build(2)
    assert exc.value.code == "SE_NOT_READY"
    b.set_spline([(0.0, 0.0, 0.0), (10.0, 0.0, 0.0)])
    with pytest.raises(sm.SplineError) as exc:
        b.build(0)
    assert exc.value.code == "SE_INVALID_SEGMENTS"
    with pytest.raises(sm.SplineError) as exc:
        b.build(2, uv_scale=0.0)
    assert exc.value.code == "SE_INVALID_UV_SCALE"


def test_snapshot_is_detached_and_restore_roundtrips():
    b = builder(spline=[(0.0, 0.0, 0.0), (3.0, 0.0, 0.0), (3.0, 4.0, 0.0)],
                profile=SQUARE)
    state = b.snapshot()
    pristine = copy.deepcopy(state)
    state["points"].append((99.0, 99.0, 99.0))
    assert b.control_count() == 3

    clone = sm.SplineMeshBuilder()
    clone.restore(pristine)
    assert clone.control_count() == 3
    assert clone.segment_count() == 2
    assert clone.arc_lengths() == pytest.approx((0.0, 3.0, 8.0))
    assert clone.build(2) == b.build(2)


def test_restore_rejects_malformed_state():
    b = builder(spline=[(0.0, 0.0, 0.0), (3.0, 0.0, 0.0)], profile=SQUARE)
    bad_states = [
        None,
        {},
        {"version": 1, "points": [], "closed": False, "profile": SQUARE,
         "up": (0.0, 1.0, 0.0)},
        {"version": 1, "points": [(0.0, 0.0, 0.0)], "closed": False,
         "profile": SQUARE, "up": (0.0, 1.0, 0.0)},
    ]
    for bad in bad_states:
        with pytest.raises(sm.SplineError) as exc:
            b.restore(bad)
        assert exc.value.code == "SE_SNAPSHOT_INVALID"
    assert b.control_count() == 2
    assert b.profile_count() == 4
