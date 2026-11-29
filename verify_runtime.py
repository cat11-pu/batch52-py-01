"""Self-check: concurrent accumulation/camera switching and restart restore.

Run: python3 verify_runtime.py
"""

import json
import threading

import path_tracer_sample_budget as pt


def check_concurrent_accumulate():
    tracer = pt.PathTracerBudget()
    threads = [
        threading.Thread(target=lambda: [tracer.accumulate(3, 4, 1.0) for _ in range(500)])
        for _ in range(8)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    state = tracer.pixel(3, 4)
    assert state.samples == 4000, state
    assert state.value == 1.0, state
    assert tracer.stats()["samples"] == 4000
    print("concurrent accumulate: 8 threads x 500 -> samples=4000 OK")


def check_monotonic_reads_during_switch():
    tracer = pt.PathTracerBudget()
    stop = threading.Event()
    regressions = []

    def writer():
        while not stop.is_set():
            tracer.accumulate(0, 0, 2.0)

    def reader():
        last = 0
        while not stop.is_set():
            seen = tracer.pixel(0, 0).samples
            cam = tracer.current_camera()
            if cam == 1 and seen < last:
                regressions.append((last, seen))
            last = seen if cam == 1 else 0

    def switcher():
        for _ in range(200):
            tracer.set_camera(2)
            tracer.set_camera(1)
        stop.set()

    threads = ([threading.Thread(target=writer) for _ in range(4)]
               + [threading.Thread(target=reader) for _ in range(2)]
               + [threading.Thread(target=switcher)])
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not regressions, regressions
    stats = tracer.stats()
    buffer_total = sum(
        entry["samples"] for entry in tracer.snapshot()["buffer"])
    assert stats["samples"] == buffer_total, (stats, buffer_total)
    assert stats["resets"] >= 1
    print(f"camera switch race: no sample regression, "
          f"buffer consistent (resets={stats['resets']}) OK")


def check_restart_restore():
    tracer = pt.PathTracerBudget()
    tracer.allocate(64, 64)
    tracer.set_camera(5)
    tracer.set_scene(9)
    tracer.accumulate(0, 0, 7.0)
    tracer.accumulate(0, 0, 10.0)
    tracer.accumulate(1, 1, 4.0, weight=2)
    tracer.accumulate(2, 2, 200.0)  # firefly, clamped only on readout
    payload = json.dumps(tracer.snapshot())  # survives process restart

    revived = pt.PathTracerBudget()
    revived.restore(json.loads(payload))
    assert revived.current_camera() == 5
    assert revived.current_scene() == 9
    assert revived.stats() == tracer.stats()
    for xy in ((0, 0), (1, 1), (2, 2), (3, 3)):
        assert revived.pixel(*xy) == tracer.pixel(*xy), xy
    assert revived.pixel(2, 2).value == 50.0  # clamped at readout
    raw = revived.snapshot()["buffer"]
    stored = {e["x"] * 1000 + e["y"]: e["value"] for e in raw}
    assert stored[2 * 1000 + 2] == 200.0  # buffer energy not re-clamped
    print("restart restore: json snapshot -> pixels/camera/scene/stats OK")


if __name__ == "__main__":
    check_concurrent_accumulate()
    check_monotonic_reads_during_switch()
    check_restart_restore()
    print("all runtime checks passed")
