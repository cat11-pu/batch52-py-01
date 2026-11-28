import math

import pytest

import planar_reflection_pass as refl


def pass_(**kwargs):
    return refl.PlanarReflectionPass(**kwargs)


def above_camera():
    return refl.Camera((0.0, 2.0, 0.0), (0.0, -1.0, 0.0))


def test_default_plane_and_mask_id():
    p = pass_()
    plane = p.plane()
    assert plane.point == (0.0, 0.0, 0.0)
    assert plane.normal == (0.0, 1.0, 0.0)
    assert p.mask_id() == 1


def test_signed_distance_uses_plane_normal():
    p = pass_()
    assert p.signed_distance((0.0, 2.0, 0.0)) == pytest.approx(2.0)
    assert p.signed_distance((3.0, -0.5, 1.0)) == pytest.approx(-0.5)
    assert p.signed_distance((9.0, 0.0, -4.0)) == pytest.approx(0.0)


def test_should_render_above_and_skip_below_or_away():
    p = pass_()
    below = refl.Camera((0.0, -1.0, 0.0), (0.0, 1.0, 0.0))
    away = refl.Camera((0.0, 2.0, 0.0), (0.0, 1.0, 0.0))
    assert p.should_render(above_camera()) is True
    assert p.should_render(below) is False
    assert p.should_render(away) is False


def test_mirror_camera_reflects_position_and_forward():
    p = pass_()
    mirrored = p.mirror_camera(refl.Camera((0.0, 2.0, 3.0), (0.0, -1.0, 0.0)))
    assert mirrored.position == (0.0, -2.0, 3.0)
    assert mirrored.forward[0] == pytest.approx(0.0)
    assert mirrored.forward[1] == pytest.approx(1.0)
    assert mirrored.forward[2] == pytest.approx(0.0)
    assert mirrored.distance == pytest.approx(2.0)


def test_oblique_projection_has_matrix_and_clip_plane():
    p = pass_()
    projection = p.build_oblique_projection(above_camera())
    assert len(projection.matrix) == 16
    assert all(math.isfinite(value) for value in projection.matrix)
    assert len(projection.clip_plane) == 4
    assert projection.near >= 0.02


def test_oblique_projection_rejects_invalid_camera():
    p = pass_()
    with pytest.raises(refl.PlanarReflectionError) as exc:
        p.build_oblique_projection(refl.Camera((0.0, 2.0, 0.0), (0.0, 0.0, 0.0)))
    assert exc.value.code == "REFLECTION_INVALID_CAMERA"
    with pytest.raises(refl.PlanarReflectionError) as exc:
        p.build_oblique_projection(refl.Camera((0.0, 2.0, 0.0), (0.0, -1.0, 0.0), (0.0, 0.0, 0.0)))
    assert exc.value.code == "REFLECTION_INVALID_CAMERA"


def test_objects_above_filters_with_epsilon_margin():
    p = pass_()
    objects = [
        (1, (0.0, 1.0, 0.0)),
        (2, (0.0, 0.0, 0.0)),
        (3, (0.0, -1.0, 0.0)),
        (4, (0.0, 0.01, 0.0)),
    ]
    assert p.objects_above(objects) == [1]


def test_reflection_size_follows_quality():
    p = pass_()
    assert p.reflection_size() == (1920, 1080)
    p.set_quality("medium")
    assert p.reflection_size() == (1440, 810)
    p.set_quality("low")
    assert p.reflection_size() == (960, 540)


def test_reflection_size_is_capped_by_max_target():
    p = pass_(native_size=(3840, 2160), max_width=1920, max_height=1080)
    assert p.reflection_size() == (1920, 1080)
    with pytest.raises(refl.PlanarReflectionError) as exc:
        pass_(epsilon=0.0).should_render(above_camera())
    assert exc.value.code == "REFLECTION_INVALID_ARGUMENT"
    with pytest.raises(refl.PlanarReflectionError) as exc:
        pass_(max_width=0).reflection_size()
    assert exc.value.code == "REFLECTION_INVALID_ARGUMENT"


def test_set_quality_validates_name():
    p = pass_()
    with pytest.raises(refl.PlanarReflectionError) as exc:
        p.set_quality("ultra")
    assert exc.value.code == "REFLECTION_INVALID_QUALITY"
    p.set_quality("low")
    assert p.reflection_size() == (960, 540)


def test_blur_passes_follow_roughness():
    p = pass_()
    assert p.blur_passes_for(0.0) == 0
    assert p.blur_passes_for(0.25) == 1
    assert p.blur_passes_for(1.0) == 4
    for bad in (-0.1, 1.5):
        with pytest.raises(refl.PlanarReflectionError) as exc:
            p.blur_passes_for(bad)
        assert exc.value.code == "REFLECTION_INVALID_ARGUMENT"


def test_set_plane_normalizes_and_rejects_zero_normal():
    p = pass_()
    p.set_plane((0.0, 1.0, 0.0), (0.0, 0.0, 2.0))
    plane = p.plane()
    assert plane.point == (0.0, 1.0, 0.0)
    assert plane.normal == (0.0, 0.0, 1.0)
    with pytest.raises(refl.PlanarReflectionError) as exc:
        p.set_plane((0.0, 0.0, 0.0), (0.0, 0.0, 0.0))
    assert exc.value.code == "REFLECTION_INVALID_PLANE"


def test_stats_count_frames_rendered_and_skipped():
    p = pass_()
    p.should_render(above_camera())
    p.should_render(above_camera())
    p.should_render(refl.Camera((0.0, -1.0, 0.0), (0.0, 1.0, 0.0)))
    stats = p.stats()
    assert stats["frames"] == 3
    assert stats["rendered"] == 2
    assert stats["skipped"] == 1


def test_snapshot_restore_roundtrip():
    p = pass_()
    p.set_plane((0.0, 2.0, 0.0), (0.0, 1.0, 0.0))
    p.set_quality("low")
    p.should_render(above_camera())
    state = p.snapshot()
    other = pass_()
    other.restore(state)
    assert other.plane().point == (0.0, 2.0, 0.0)
    assert other.reflection_size() == (960, 540)
    assert other.stats() == p.stats()


def test_invalid_snapshot_leaves_state_untouched():
    p = pass_()
    state = p.snapshot()
    state["quality"] = "ultra"
    with pytest.raises(refl.PlanarReflectionError) as exc:
        p.restore(state)
    assert exc.value.code == "REFLECTION_SNAPSHOT_INVALID"
    assert p.reflection_size() == (1920, 1080)
    with pytest.raises(refl.PlanarReflectionError) as exc:
        p.restore({"quality": "high"})
    assert exc.value.code == "REFLECTION_SNAPSHOT_INVALID"
