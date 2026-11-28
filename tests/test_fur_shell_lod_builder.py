import math

import pytest

import fur_shell_lod_builder as fur


def make(**kwargs):
    return fur.FurShellLodBuilder(**kwargs)


def test_build_lod0_returns_all_shells():
    build = make().build_shells(0)
    assert build.lod == 0
    assert build.shell_count == 16
    assert len(build.shells) == 16
    assert [layer.index for layer in build.shells] == list(range(16))
    assert build.spacing == pytest.approx(0.08 / 16)
    assert build.shell_length == pytest.approx(0.08)


def test_lod_halves_shell_count_with_floor():
    builder = make()
    assert [builder.shell_count_for_lod(lod) for lod in range(4)] == [16, 8, 4, 2]
    assert make(shell_count=8, min_shells=3).shell_count_for_lod(3) == 3


def test_layer_heights_span_configured_shell_length():
    build = make().build_shells(0)
    heights = [layer.height for layer in build.shells]
    assert heights[0] == pytest.approx(0.005)
    assert heights[-1] == pytest.approx(0.08)
    gaps = [round(heights[i + 1] - heights[i], 12) for i in range(15)]
    assert len(set(gaps)) == 1


def test_density_is_normalized_and_front_loaded():
    builder = make()
    total = sum(builder.density_for_layer(i, 8) for i in range(8))
    assert total == pytest.approx(1.0)
    assert builder.density_for_layer(0, 8) > builder.density_for_layer(7, 8)
    assert builder.density_for_layer(0, 8) > builder.density_for_layer(0, 16)


def test_alpha_starts_opaque_and_decreases():
    builder = make()
    alphas = [builder.alpha_for_layer(i, 8) for i in range(8)]
    assert alphas[0] == pytest.approx(1.0)
    assert all(alphas[i] > alphas[i + 1] for i in range(7))
    assert all(0.0 <= value <= 1.0 for value in alphas)


def test_should_discard_uses_alpha_threshold():
    builder = make(alpha_threshold=0.35)
    assert builder.should_discard(0.2) is True
    assert builder.should_discard(0.35) is False
    assert builder.should_discard(0.0) is True


def test_overdraw_budget_is_enforced():
    with pytest.raises(fur.FurShellError) as exc:
        make(overdraw_budget=2).build_shells(0)
    assert exc.value.code == "FUR_OVERDRAW_BUDGET"
    build = make(overdraw_budget=64).build_shells(0)
    assert build.overdraw <= 64


def test_zero_wind_produces_no_offset():
    builder = make()
    offsets = [builder.wind_offset(i, 4) for i in range(4)]
    assert offsets == [(0.0, 0.0)] * 4


def test_wind_scales_linearly_with_strength_and_direction():
    builder = make()
    builder.set_wind(1.0, (3.0, 4.0))
    first = [builder.wind_offset(i, 8, 0.0) for i in range(8)]
    builder.set_wind(2.0, (3.0, 4.0))
    second = [builder.wind_offset(i, 8, 0.0) for i in range(8)]
    for one, two in zip(first, second):
        assert two[0] == pytest.approx(2.0 * one[0], abs=1e-9)
        assert two[1] == pytest.approx(2.0 * one[1], abs=1e-9)
    assert all(math.hypot(x, y) <= 1.0 + 1e-9 for x, y in first)


def test_constructor_rejects_invalid_parameters():
    with pytest.raises(fur.FurShellError) as exc:
        make(shell_count=1, min_shells=2).shell_count_for_lod(0)
    assert exc.value.code == "FUR_INVALID_SHELLS"
    with pytest.raises(fur.FurShellError) as exc:
        make(shell_length=0.0).build_shells(0)
    assert exc.value.code == "FUR_INVALID_SHELLS"
    with pytest.raises(fur.FurShellError) as exc:
        make(alpha_threshold=1.5).build_shells(0)
    assert exc.value.code == "FUR_INVALID_SHELLS"
    with pytest.raises(fur.FurShellError) as exc:
        make(max_shadow_shells=0).build_shells(0)
    assert exc.value.code == "FUR_INVALID_SHELLS"
    with pytest.raises(fur.FurShellError) as exc:
        make(shadow_budget_ratio=0.0).build_shells(0)
    assert exc.value.code == "FUR_INVALID_SHELLS"
    with pytest.raises(fur.FurShellError) as exc:
        make(overdraw_budget=0).build_shells(0)
    assert exc.value.code == "FUR_INVALID_SHELLS"
    with pytest.raises(fur.FurShellError) as exc:
        make(wind_strength=-1.0).build_shells(0)
    assert exc.value.code == "FUR_INVALID_WIND"
    with pytest.raises(fur.FurShellError) as exc:
        make(wind_direction=(0.0, 0.0)).build_shells(0)
    assert exc.value.code == "FUR_INVALID_WIND"
    with pytest.raises(fur.FurShellError) as exc:
        make().build_shells(4)
    assert exc.value.code == "FUR_INVALID_LOD"


def test_set_lod_is_idempotent_and_counts_switches():
    builder = make()
    builder.set_lod(1)
    builder.set_lod(1)
    assert builder.stats()["lod"] == 1
    assert builder.stats()["lod_switches"] == 1
    builder.set_lod(3)
    assert builder.stats()["lod_switches"] == 2


def test_build_after_set_lod_uses_new_count_and_counts_builds():
    builder = make()
    builder.set_lod(2)
    build = builder.build_shells()
    assert build.lod == 2
    assert build.shell_count == 4
    assert len(build.shells) == 4
    builder.build_shells(0)
    assert builder.stats()["builds"] == 2


def test_set_lod_rejects_out_of_range():
    builder = make()
    for bad in (-1, 4, "2"):
        with pytest.raises(fur.FurShellError) as exc:
            builder.set_lod(bad)
        assert exc.value.code == "FUR_INVALID_LOD"
    assert builder.stats()["lod"] == 0


def test_snapshot_restore_roundtrip():
    builder = make()
    builder.set_lod(2)
    builder.set_wind(0.4, (0.0, 1.0))
    builder.build_shells()
    builder.build_shells()
    state = builder.snapshot()
    other = make(shell_count=8)
    other.restore(state)
    assert other.stats()["lod"] == 2
    assert other.stats()["lod_switches"] == 1
    assert other.stats()["builds"] == 2
    assert other.shell_count_for_lod(0) == 16
    assert other.build_shells(2).shell_count == 4


def test_invalid_snapshot_leaves_state_untouched():
    builder = make()
    builder.set_lod(1)
    state = builder.snapshot()
    state["lod"] = 9
    with pytest.raises(fur.FurShellError) as exc:
        builder.restore(state)
    assert exc.value.code == "FUR_SNAPSHOT_INVALID"
    assert builder.stats()["lod"] == 1
    with pytest.raises(fur.FurShellError) as exc:
        builder.restore({"lod": 1})
    assert exc.value.code == "FUR_SNAPSHOT_INVALID"
