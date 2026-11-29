"""Runtime verification: concurrent build/switch consistency and snapshot
restart recovery for FurShellLodBuilder. Run: python3 scripts/verify_runtime.py
"""

import json
import os
import sys
import threading

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from fur_shell_lod_builder import FurShellLodBuilder

EXPECTED_COUNTS = {0: 16, 1: 8, 2: 4, 3: 2}


def check_concurrent_build_and_switch():
    builder = FurShellLodBuilder()
    errors = []
    stop = threading.Event()

    def switcher():
        lod = 0
        while not stop.is_set():
            builder.set_lod(lod)
            lod = (lod + 1) % 4

    def reader():
        while not stop.is_set():
            build = builder.build_shells()
            stats = builder.stats()
            # A build must be a coherent snapshot of one LOD: shell count,
            # spacing and outer height must all belong to the same level.
            if build.shell_count != EXPECTED_COUNTS[build.lod]:
                errors.append(("count/lod mismatch", build.lod,
                               build.shell_count))
            if abs(build.spacing * build.shell_count
                   - build.shell_length) > 1e-12:
                errors.append(("spacing mismatch", build.lod, build.spacing))
            if abs(build.shells[-1].height - build.shell_length) > 1e-12:
                errors.append(("height mismatch", build.lod))
            if len(build.shells) != build.shell_count:
                errors.append(("shell tuple mismatch", build.lod))
            if stats["shell_count"] != EXPECTED_COUNTS[stats["lod"]]:
                errors.append(("stats mismatch", stats["lod"],
                               stats["shell_count"]))
            shadow = builder.shadow_shells(build.lod)
            if not 1 <= shadow <= min(4, build.shell_count):
                errors.append(("shadow mismatch", build.lod, shadow))

    threads = ([threading.Thread(target=switcher) for _ in range(2)]
               + [threading.Thread(target=reader) for _ in range(4)])
    for thread in threads:
        thread.start()
    for thread in threads[2:]:
        thread.join(timeout=5)
    stop.set()
    for thread in threads:
        thread.join()
    assert not errors, errors[:5]
    print("concurrent build/switch: OK "
          f"({builder.stats()['builds']} builds, "
          f"{builder.stats()['lod_switches']} switches, no mixed state)")


def check_restart_restore():
    builder = FurShellLodBuilder(shell_count=16, alpha_threshold=0.3)
    builder.set_lod(2)
    builder.set_wind(0.7, (3.0, 4.0))
    before = [builder.build_shells(wind_phase=phase) for phase in (0.0, 0.5)]
    state = builder.snapshot()
    expected_stats = builder.stats()

    # Simulate process restart: serialize through JSON, build a fresh instance.
    revived = FurShellLodBuilder(shell_count=8)
    revived.restore(json.loads(json.dumps(state)))

    assert revived.stats() == expected_stats, (revived.stats(),
                                               expected_stats)
    after = [revived.build_shells(wind_phase=phase) for phase in (0.0, 0.5)]
    assert revived.wind_strength == builder.wind_strength
    assert revived.wind_direction == builder.wind_direction
    assert revived.alpha_threshold == builder.alpha_threshold
    for old, new in zip(before, after):
        assert old == new, (old, new)
    print("restart restore: OK (shell sequence, wind and counters "
          "field-identical after JSON round-trip)")

    # Corrupt snapshot must not touch live state.
    bad = dict(state, lod=9)
    try:
        revived.restore(bad)
    except Exception as exc:
        assert getattr(exc, "code", None) == "FUR_SNAPSHOT_INVALID", exc
    assert revived.stats()["lod"] == 2
    print("invalid snapshot: OK (FUR_SNAPSHOT_INVALID, state untouched)")


def check_overdraw_hard_cap():
    builder = FurShellLodBuilder(overdraw_budget=32)
    try:
        builder.build_shells(0)
    except Exception as exc:
        assert getattr(exc, "code", None) == "FUR_OVERDRAW_BUDGET", exc
    else:
        raise AssertionError("expected FUR_OVERDRAW_BUDGET")
    assert builder.stats()["builds"] == 0
    ok = builder.build_shells(1)
    assert ok.overdraw == 32 <= 32
    print("overdraw budget: OK (lod0 refused, lod1 within budget, "
          "no truncation)")


if __name__ == "__main__":
    check_concurrent_build_and_switch()
    check_restart_restore()
    check_overdraw_hard_cap()
    print("all runtime checks passed")
