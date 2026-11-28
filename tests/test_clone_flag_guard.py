import pytest

import clone_flag_guard as cg

VM = cg.CLONE_VM
FS = cg.CLONE_FS
FILES = cg.CLONE_FILES
SIGHAND = cg.CLONE_SIGHAND
THREAD = cg.CLONE_THREAD
NEWNS = cg.CLONE_NEWNS
NEWIPC = cg.CLONE_NEWIPC
NEWUSER = cg.CLONE_NEWUSER
NEWPID = cg.CLONE_NEWPID
NEWNET = cg.CLONE_NEWNET


def guard(**kwargs):
    return cg.CloneFlagGuard(**kwargs)


def test_parse_and_format_flags_roundtrip():
    g = guard()
    mask = g.parse_flags(["CLONE_VM", "CLONE_NEWPID", "CLONE_VM"])
    assert mask == 0x20000100
    assert g.parse_flags([]) == 0
    assert g.format_flags(mask) == "0x20000100"
    assert g.format_flags(0) == "0x00000000"


def test_parse_rejects_unknown_flag_name():
    g = guard()
    with pytest.raises(cg.CloneFlagError) as err:
        g.parse_flags(["CLONE_VM", "CLONE_NOSUCH"])
    assert err.value.code == "CLONE_UNKNOWN_FLAG_NAME"
    assert "CLONE_NOSUCH" in str(err.value.detail)


def test_flag_names_orders_by_bit_and_marks_unknown_bits():
    g = guard()
    assert g.flag_names(NEWPID | VM | 0x1) == ("BIT_0", "CLONE_VM", "CLONE_NEWPID")
    assert g.flag_names(0) == ()


def test_plain_thread_flags_allowed_under_sandbox_profile():
    g = guard()
    verdict = g.check_flags(VM | FS | FILES | SIGHAND | THREAD, target_is_thread=True)
    assert verdict.allowed is True
    assert verdict.code == "CLONE_OK"
    assert verdict.conflicts == ()
    assert verdict.reason == ""


def test_unknown_bit_refused_with_bit_number():
    g = guard()
    verdict = g.check_flags(VM | 0x1_0000_0000)
    assert verdict.allowed is False
    assert verdict.code == "CLONE_UNKNOWN_BIT"
    assert verdict.conflicts == ("BIT_32",)


def test_unknown_profile_refused_by_verdict():
    g = guard()
    verdict = g.check_flags(VM, profile="not-a-profile")
    assert verdict.allowed is False
    assert verdict.code == "CLONE_PROFILE_UNKNOWN"
    assert verdict.conflicts == ()
    assert "not-a-profile" in verdict.reason


def test_namespace_allowlist_follows_profile():
    g = guard()
    denied = g.check_flags(NEWNS, profile="thread-worker")
    assert (denied.allowed, denied.code) == (False, "CLONE_NS_NOT_ALLOWED")
    assert denied.conflicts == ("CLONE_NEWNS",)
    allowed = g.check_flags(NEWNS | NEWNET, profile="privileged-build")
    assert (allowed.allowed, allowed.code) == (True, "CLONE_OK")


def test_namespace_superset_lists_every_offender():
    g = guard()
    verdict = g.check_flags(NEWNET | NEWNS | NEWIPC | VM, profile="thread-worker")
    assert verdict.allowed is False
    assert verdict.code == "CLONE_NS_NOT_ALLOWED"
    assert verdict.conflicts == ("CLONE_NEWIPC", "CLONE_NEWNET", "CLONE_NEWNS")


def test_thread_group_target_must_match_flag():
    g = guard()
    not_a_thread = g.check_flags(VM | SIGHAND | THREAD, target_is_thread=False)
    assert (not_a_thread.allowed, not_a_thread.code) == (False, "CLONE_THREAD_GROUP_MISMATCH")
    assert not_a_thread.conflicts == ("CLONE_THREAD",)
    thread_without_flag = g.check_flags(VM | SIGHAND | FS, target_is_thread=True)
    assert thread_without_flag.allowed is False
    assert thread_without_flag.code == "CLONE_THREAD_GROUP_MISMATCH"


def test_forbidden_combination_from_profile_table():
    g = guard()
    denied = g.check_flags(NEWPID | NEWUSER | VM)
    assert (denied.allowed, denied.code) == (False, "CLONE_FORBIDDEN_COMBO")
    assert denied.conflicts == ("CLONE_NEWPID", "CLONE_NEWUSER")
    allowed = g.check_flags(NEWPID | NEWUSER | VM, profile="privileged-build")
    assert (allowed.allowed, allowed.code) == (True, "CLONE_OK")


def test_explain_lists_reasons_by_bit_order():
    g = guard()
    reasons = g.explain(NEWNET | NEWNS | SIGHAND, profile="thread-worker")
    assert reasons == ("CLONE_NEWNS: not allowed by profile thread-worker",
                       "CLONE_NEWNET: not allowed by profile thread-worker")
    assert g.explain(VM | FS, profile="thread-worker") == ()


def test_check_is_pure_and_repeatable():
    g = guard()
    first = g.check_flags(VM | NEWUSER | FILES)
    second = g.check_flags(VM | NEWUSER | FILES)
    assert first == second
    assert first == cg.FlagVerdict(True, "CLONE_OK", (), "")
    stats = g.rate_stats()
    assert stats["admitted"] == {}
    assert stats["refused"] == {}
    assert stats["active"] == {}
    assert stats["peak"] == {}


def test_admit_counts_active_and_enforces_concurrency_cap():
    g = guard(max_concurrent=2)
    assert g.admit(VM).allowed is True
    assert g.admit(VM).allowed is True
    capped = g.admit(VM)
    assert (capped.allowed, capped.code) == (False, "CLONE_LIMIT_EXCEEDED")
    assert capped.conflicts == ()
    stats = g.rate_stats()
    assert stats["admitted"] == {"sandbox-default": 2}
    assert stats["refused"] == {"sandbox-default": 1}
    assert stats["active"] == {"sandbox-default": 2}
    assert stats["peak"] == {"sandbox-default": 2}
    g.finish("sandbox-default")
    assert g.rate_stats()["active"] == {"sandbox-default": 1}
    g.finish("sandbox-default")
    assert g.rate_stats()["active"] == {"sandbox-default": 0}
    with pytest.raises(cg.CloneFlagError) as err:
        g.finish("sandbox-default")
    assert err.value.code == "CLONE_LIMIT_UNDERFLOW"
    assert g.admit(VM | 0x1_0000_0000).code == "CLONE_UNKNOWN_BIT"
    assert g.rate_stats()["refused"] == {"sandbox-default": 2}


def test_install_profiles_swaps_table_and_bumps_generation():
    g = guard()
    assert g.table_generation() == 0
    locked = {"locked": cg.ProfileRule(name="locked", namespaces=(), forbidden=())}
    assert g.install_profiles(locked) == 1
    assert g.table_generation() == 1
    denied = g.check_flags(NEWNS, profile="locked")
    assert (denied.allowed, denied.code) == (False, "CLONE_NS_NOT_ALLOWED")
    with pytest.raises(cg.CloneFlagError) as err:
        g.install_profiles({"bad": cg.ProfileRule(
            name="bad", namespaces=("CLONE_NOPE",), forbidden=())})
    assert err.value.code == "CLONE_PROFILE_INVALID"
    assert g.table_generation() == 1
    assert g.check_flags(VM, profile="locked").allowed is True
    assert g.check_flags(VM, profile="sandbox-default").code == "CLONE_PROFILE_UNKNOWN"


def test_snapshot_restore_roundtrip_and_validation():
    g = guard()
    g.admit(VM | NEWUSER)
    saved = g.snapshot()
    assert saved["version"] == 1
    clone = guard()
    clone.restore(saved)
    assert clone.table_generation() == g.table_generation()
    assert clone.rate_stats() == g.rate_stats()
    probe = NEWPID | NEWUSER | VM
    assert clone.check_flags(probe) == g.check_flags(probe)
    saved["profiles"].clear()
    saved["stats"]["admitted"].clear()
    assert clone.rate_stats()["admitted"] == {"sandbox-default": 1}
    assert clone.check_flags(probe).code == "CLONE_FORBIDDEN_COMBO"
    with pytest.raises(cg.CloneFlagError) as err:
        clone.restore({"version": 99, "generation": 0, "profiles": {}, "stats": {}})
    assert err.value.code == "CLONE_SNAPSHOT_INVALID"
    assert clone.rate_stats()["admitted"] == {"sandbox-default": 1}
