import threading

import pytest

import lightmap_chart_packer as lcp

Packer = lcp.LightmapChartPacker


def test_add_chart_keeps_scaled_size_at_scale_one():
    packer = Packer(padding=2)
    spec = packer.add_chart("albedo", 100, 50)
    assert spec.chart_id == "albedo"
    assert spec.width == 100
    assert spec.height == 50
    assert spec.scale == 1.0
    assert spec.rotatable is False
    assert [chart.chart_id for chart in packer.charts()] == ["albedo"]


def test_add_chart_duplicate_id_is_rejected():
    packer = Packer()
    packer.add_chart("albedo", 10, 10)
    with pytest.raises(lcp.PackError) as exc:
        packer.add_chart("albedo", 20, 20)
    assert exc.value.code == "CHART_DUPLICATE"


def test_add_chart_rejects_invalid_arguments():
    packer = Packer()
    bad_calls = [
        ("", 10, 10, 1.0),
        ("zero-width", 0, 10, 1.0),
        ("negative-height", 10, -1, 1.0),
        ("zero-scale", 10, 10, 0.0),
    ]
    for chart_id, width, height, scale in bad_calls:
        with pytest.raises(lcp.PackError) as exc:
            packer.add_chart(chart_id, width, height, scale)
        assert exc.value.code == "CHART_INVALID"
    assert packer.charts() == []


def test_chart_capacity_cap():
    packer = Packer(max_charts=2)
    packer.add_chart("a", 10, 10)
    packer.add_chart("b", 10, 10)
    with pytest.raises(lcp.PackError) as exc:
        packer.add_chart("c", 10, 10)
    assert exc.value.code == "CHART_LIMIT"
    assert len(packer.charts()) == 2


def test_pack_rejects_invalid_atlas_size():
    packer = Packer()
    packer.add_chart("a", 10, 10)
    for size in (0, -8, (256, 0)):
        with pytest.raises(lcp.PackError) as exc:
            packer.pack(size)
        assert exc.value.code == "ATLAS_INVALID_SIZE"


def test_pack_places_every_registered_chart():
    packer = Packer()
    packer.add_chart("a", 100, 100)
    packer.add_chart("b", 50, 80)
    packer.add_chart("c", 64, 64)
    placed = packer.pack(512)
    assert set(placed) == {"a", "b", "c"}
    assert isinstance(placed["a"], lcp.ChartPlacement)
    assert placed["a"].width == 100
    assert placed["a"].height == 100
    assert placed["a"].rotated is False
    assert packer.assignments() == placed


def test_pack_is_deterministic_across_insertion_order():
    def run(order):
        packer = Packer()
        for chart_id, width, height in order:
            packer.add_chart(chart_id, width, height)
        return packer.pack(512)

    first = [("a", 120, 40), ("b", 60, 90), ("c", 80, 80)]
    second = [("c", 80, 80), ("a", 120, 40), ("b", 60, 90)]
    assert run(first) == run(second)


def test_pack_rejects_oversized_chart():
    packer = Packer()
    packer.add_chart("huge", 4096, 4096)
    with pytest.raises(lcp.PackError) as exc:
        packer.pack(1024)
    assert exc.value.code == "PACK_FAILED"
    assert exc.value.detail["chart_id"] == "huge"


def test_pack_rotates_wide_chart_to_fit():
    packer = Packer()
    packer.add_chart("banner", 400, 100, rotatable=True)
    placed = packer.pack((256, 512))
    assert placed["banner"].rotated is True
    assert placed["banner"].width == 100
    assert placed["banner"].height == 400


def test_occupancy_starts_at_zero_and_grows():
    packer = Packer()
    assert packer.occupancy() == 0.0
    packer.add_chart("a", 100, 100)
    packer.add_chart("b", 50, 50)
    packer.pack(512)
    occupancy = packer.occupancy()
    assert 0.0 < occupancy < 1.0


def test_remove_chart_drops_it_from_the_next_pack():
    packer = Packer()
    packer.add_chart("a", 10, 10)
    packer.add_chart("b", 12, 12)
    assert set(packer.pack(64)) == {"a", "b"}
    assert packer.remove_chart("a") is True
    assert packer.remove_chart("a") is False
    assert [chart.chart_id for chart in packer.charts()] == ["b"]
    assert set(packer.repack(64)) == {"b"}


def test_repack_covers_all_remaining_charts():
    packer = Packer()
    packer.add_chart("a", 100, 100)
    assert set(packer.pack(256)) == {"a"}
    packer.add_chart("b", 40, 40)
    assert set(packer.repack(256)) == {"a", "b"}
    stats = packer.stats()
    assert set(stats) == {"charts_added", "packs", "failures", "removed"}
    assert stats["charts_added"] == 2
    assert stats["packs"] == 2
    assert stats["failures"] == 0


def test_snapshot_restore_roundtrip():
    packer = Packer(padding=3)
    packer.add_chart("a", 100, 100)
    packer.add_chart("b", 60, 40)
    placed = packer.pack(256)
    state = packer.snapshot()
    clone = Packer()
    clone.restore(state)
    assert clone.assignments() == placed
    assert [chart.chart_id for chart in clone.charts()] == ["a", "b"]
    assert clone.padding == 3


def test_snapshot_is_detached():
    packer = Packer()
    packer.add_chart("a", 100, 100)
    packer.add_chart("b", 60, 40)
    packer.pack(256)
    state = packer.snapshot()
    assert set(state) == {"version", "padding", "max_charts", "charts",
                          "assignments", "atlas", "stats"}
    state["charts"].clear()
    state["assignments"].clear()
    assert len(packer.charts()) == 2
    assert set(packer.assignments()) == {"a", "b"}


def test_concurrent_chart_registration_then_pack():
    packer = Packer(max_charts=64)
    errors = []

    def worker(index):
        try:
            packer.add_chart(f"c{index:02d}", 16 + index, 16 + index)
        except Exception as exc:  # pragma: no cover - surfaced through errors
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker, args=(index,))
               for index in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert len(packer.charts()) == 8
    placed = packer.pack(512)
    assert set(placed) == {f"c{index:02d}" for index in range(8)}
