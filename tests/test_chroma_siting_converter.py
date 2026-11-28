import threading

import pytest

import chroma_siting_converter as cs


def converter():
    return cs.ChromaSitingConverter()


def full_frame(width=4, height=4, value=0):
    return [[value] * width for _ in range(height)]


def frame_444(width=4, height=4):
    return {"y": full_frame(width, height, 1),
            "u": [[row * width + col for col in range(width)] for row in range(height)],
            "v": full_frame(width, height, 9)}


def test_configure_rejects_unknown_pixel_format():
    inst = converter()
    inst.configure("4:4:4", "4:2:0", "left")
    bad = [("4:2:2:4", "4:4:4"), ("4:4:4", "4:1:1"), ("yuv420", "4:4:4"),
           ("4:4:4", "420"), (None, "4:4:4")]
    for src, dst in bad:
        with pytest.raises(cs.ChromaSitingError) as exc:
            inst.configure(src, dst, "left")
        assert exc.value.code == "CS_INVALID_CONFIG"
    assert inst.output_shape(8, 6) == {"y": (8, 6), "u": (4, 3), "v": (4, 3)}


def test_configure_rejects_unknown_chroma_siting():
    inst = converter()
    for siting in ("top", "Center", "", "left_top", None):
        with pytest.raises(cs.ChromaSitingError) as exc:
            inst.configure("4:4:4", "4:2:0", siting)
        assert exc.value.code == "CS_INVALID_CONFIG"


def test_configure_rejects_unsupported_bit_depth():
    inst = converter()
    for depth in (0, 7, 9, 16, True, 8.0):
        with pytest.raises(cs.ChromaSitingError) as exc:
            inst.configure("4:4:4", "4:2:0", "left", depth)
        assert exc.value.code == "CS_INVALID_CONFIG"
    inst.configure("4:4:4", "4:2:0", "left", 10)
    assert inst.value_limits() == (0, 1023)


def test_chroma_shape_follows_the_subsampling_factor():
    inst = converter()
    assert inst.chroma_shape(8, 6, "4:4:4") == (8, 6)
    assert inst.chroma_shape(8, 6, "4:2:2") == (4, 6)
    assert inst.chroma_shape(8, 6, "4:2:0") == (4, 3)


def test_phase_offsets_are_zero_for_co_sited_chroma():
    inst = converter()
    inst.configure("4:4:4", "4:2:0", "left")
    assert inst.phase_offsets() == (0.0, 0.0)
    inst.configure("4:4:4", "4:2:2", "left")
    assert inst.phase_offsets() == (0.0, 0.0)


def test_convert_444_to_420_decimates_co_sited_chroma():
    inst = converter()
    inst.configure("4:4:4", "4:2:0", "left")
    luma = [[10, 20, 30, 40],
            [50, 60, 70, 80],
            [11, 21, 31, 41],
            [51, 61, 71, 81]]
    chroma_u = [[1, 2, 3, 4],
                [5, 6, 7, 8],
                [9, 10, 11, 12],
                [13, 14, 15, 16]]
    out = inst.convert({"y": luma, "u": chroma_u, "v": full_frame()})
    assert out["y"] == luma
    assert out["u"] == [[1, 3], [9, 11]]
    assert inst.output_shape(4, 4) == {"y": (4, 4), "u": (2, 2), "v": (2, 2)}


def test_convert_444_to_422_decimates_horizontally_only():
    inst = converter()
    inst.configure("4:4:4", "4:2:2", "left")
    chroma_u = [[1, 2, 3, 4], [5, 6, 7, 8]]
    out = inst.convert({"y": full_frame(4, 2, 1), "u": chroma_u, "v": full_frame(4, 2, 9)})
    assert out["u"] == [[1, 3], [5, 7]]
    assert len(out["y"]) == 2
    assert len(out["y"][0]) == 4


def test_convert_422_to_444_replicates_horizontally():
    inst = converter()
    inst.configure("4:2:2", "4:4:4", "left")
    out = inst.convert({"y": full_frame(4, 2, 1),
                        "u": [[1, 2], [3, 4]],
                        "v": [[9, 8], [7, 6]]})
    assert out["u"] == [[1, 1, 2, 2], [3, 3, 4, 4]]
    assert out["v"] == [[9, 9, 8, 8], [7, 7, 6, 6]]


def test_convert_420_to_444_replicates_both_axes():
    inst = converter()
    inst.configure("4:2:0", "4:4:4", "left")
    out = inst.convert({"y": full_frame(4, 4, 1),
                        "u": [[1, 2], [3, 4]],
                        "v": [[5, 6], [7, 8]]})
    assert out["u"] == [[1, 1, 2, 2], [1, 1, 2, 2], [3, 3, 4, 4], [3, 3, 4, 4]]
    assert out["v"] == [[5, 5, 6, 6], [5, 5, 6, 6], [7, 7, 8, 8], [7, 7, 8, 8]]


def test_convert_rejects_out_of_range_samples():
    inst = converter()
    inst.configure("4:4:4", "4:2:0", "left")
    for plane, row, col, value in (("y", 0, 0, 256), ("u", 1, 1, -1), ("v", 2, 3, 3.5)):
        planes = frame_444()
        planes[plane][row][col] = value
        with pytest.raises(cs.ChromaSitingError) as exc:
            inst.convert(planes)
        assert exc.value.code == "CS_INVALID_PLANE"


def test_convert_rejects_missing_or_misshapen_planes():
    inst = converter()
    inst.configure("4:4:4", "4:2:0", "left")
    cases = [
        {"y": full_frame(), "u": full_frame()},
        {"y": full_frame(), "u": full_frame(4, 4), "v": full_frame(4, 3)},
        {"y": [[0, 0, 0, 0], [0, 0, 0]], "u": full_frame(), "v": full_frame()},
        {"y": full_frame(), "u": "flat", "v": full_frame()},
    ]
    for planes in cases:
        with pytest.raises(cs.ChromaSitingError) as exc:
            inst.convert(planes)
        assert exc.value.code == "CS_INVALID_PLANE"


def test_convert_returns_detached_planes():
    inst = converter()
    inst.configure("4:4:4", "4:2:0", "left")
    src = frame_444()
    out = inst.convert(src)
    assert out["y"] == src["y"]
    assert out["y"] is not src["y"]
    assert out["y"][0] is not src["y"][0]
    out["y"][0][0] = 200
    assert src["y"][0][0] == 1
    assert inst.convert(src)["y"][0][0] == 1


def test_stats_accumulate_frames_and_plane_samples():
    inst = converter()
    inst.configure("4:4:4", "4:2:0", "left")
    inst.convert(frame_444())
    assert inst.stats() == {"frames": 1, "input_samples": 48, "output_samples": 24}
    inst.reset()
    assert inst.stats() == {"frames": 0, "input_samples": 0, "output_samples": 0}
    assert inst.phase_offsets() == (0.0, 0.0)


def test_snapshot_roundtrip_restores_configuration():
    inst = converter()
    inst.configure("4:2:0", "4:4:4", "left", 10)
    inst.convert({"y": full_frame(4, 4, 1), "u": [[1, 2], [3, 4]],
                  "v": [[5, 6], [7, 8]]})
    state = inst.snapshot()

    clone = converter()
    clone.restore(state)
    assert clone.phase_offsets() == (0.0, 0.0)
    assert clone.value_limits() == (0, 1023)
    assert clone.stats() == inst.stats()
    out = clone.convert({"y": full_frame(4, 4, 1), "u": [[1, 2], [3, 4]],
                         "v": [[5, 6], [7, 8]]})
    assert out["u"] == [[1, 1, 2, 2], [1, 1, 2, 2], [3, 3, 4, 4], [3, 3, 4, 4]]

    state.pop("counters")
    assert inst.stats()["frames"] == 1


def test_concurrent_conversions_share_one_counter():
    inst = converter()
    inst.configure("4:4:4", "4:2:0", "left")
    src = frame_444()
    errors = []
    outputs = []

    def worker():
        try:
            for _ in range(20):
                outputs.append(inst.convert(src))
        except Exception as exc:  # pragma: no cover - surfaced through errors
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert inst.stats() == {"frames": 120, "input_samples": 120 * 48,
                            "output_samples": 120 * 24}
    assert all(item["u"] == [[0, 2], [8, 10]] for item in outputs)
