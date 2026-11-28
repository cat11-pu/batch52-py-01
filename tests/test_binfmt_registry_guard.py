import copy
import threading

import pytest

import binfmt_registry_guard as bg

FULL4 = b"\xff\xff\xff\xff"


def guard(**kwargs):
    return bg.BinfmtRegistryGuard(**kwargs)


def test_magic_entry_registers_with_full_default_mask():
    g = guard()
    entry = g.register("elf64", interpreter="/usr/bin/qemu-x86_64", magic=b"\x7fELF")
    assert entry == bg.Entry(index=0, name="elf64", namespace="default",
                             interpreter="/usr/bin/qemu-x86_64", magic=b"\x7fELF",
                             mask=FULL4, extension=None, flags="", offset=0)
    assert g.entries() == (entry,)
    assert g.get("elf64") == entry
    assert g.stats() == {"registrations": 1, "unregistrations": 0, "matches": 0,
                         "no_match": 0, "replaced": 0, "handles": 0, "closed": 0}


def test_extension_entry_and_entry_shape_validation():
    g = guard()
    entry = g.register("py", interpreter="/usr/bin/python3", extension=".py")
    assert (entry.magic, entry.mask, entry.extension) == (None, None, ".py")
    assert entry.index == 0

    cases = [
        (dict(name="both", interpreter="/bin/sh", magic=b"\x01", extension=".x"),
         "BINFMT_ENTRY_INVALID"),
        (dict(name="neither", interpreter="/bin/sh"), "BINFMT_ENTRY_INVALID"),
        (dict(name="", interpreter="/bin/sh", magic=b"\x01"), "BINFMT_ENTRY_INVALID"),
        (dict(name="bad/name", interpreter="/bin/sh", magic=b"\x01"),
         "BINFMT_ENTRY_INVALID"),
        (dict(name="relative", interpreter="bin/sh", magic=b"\x01"),
         "BINFMT_INTERPRETER_INVALID"),
        (dict(name="emptyip", interpreter="", magic=b"\x01"),
         "BINFMT_INTERPRETER_INVALID"),
        (dict(name="nodot", interpreter="/bin/sh", extension="py"),
         "BINFMT_ENTRY_INVALID"),
        (dict(name="shortmask", interpreter="/bin/sh", magic=b"\x01",
              mask=b"\xff\xff"), "BINFMT_ENTRY_INVALID"),
        (dict(name="neg", interpreter="/bin/sh", magic=b"\x01", offset=-1),
         "BINFMT_ENTRY_INVALID"),
    ]
    for call, code in cases:
        with pytest.raises(bg.BinfmtError) as refused:
            g.register(**call)
        assert refused.value.code == code
    assert [item.name for item in g.entries()] == ["py"]


def test_flags_are_validated_and_normalised():
    g = guard()
    entry = g.register("a", interpreter="/bin/sh", magic=b"\x01", flags="FC")
    assert entry.flags == "CF"
    for bad in ("X", "FF", "cf"):
        with pytest.raises(bg.BinfmtError) as refused:
            g.register("b", interpreter="/bin/sh", magic=b"\x01", flags=bad)
        assert refused.value.code == "BINFMT_FLAG_INVALID"
    assert [item.name for item in g.entries()] == ["a"]


def test_magic_match_requires_every_masked_byte():
    g = guard()
    g.register("elf", interpreter="/usr/bin/qemu", magic=b"\x7fELF", mask=FULL4)
    hit = g.match_entry("/opt/tool", b"\x7fELF\x02\x01\x01\x00")
    assert hit == bg.Match(entry=g.get("elf"), via="magic",
                           argv=("/usr/bin/qemu", "/opt/tool"))
    assert g.match_entry("/opt/tool", b"\x7fELG") is None
    assert g.match_entry("/opt/tool", b"") is None
    assert g.stats()["matches"] == 1
    assert g.stats()["no_match"] == 2


def test_masked_out_bytes_are_ignored():
    g = guard()
    g.register("arch", interpreter="/usr/bin/qemu", magic=b"\x7fELF\x00",
               mask=b"\xff\xff\xff\x00")
    assert g.match_entry("/bin/x", b"\x7fELF\x07") is not None
    assert g.match_entry("/bin/x", b"\x7fELF\xff") is not None
    assert g.match_entry("/bin/x", b"\x7fELG\x07") is None


def test_magic_offset_and_short_headers():
    g = guard()
    g.register("java", interpreter="/usr/bin/java", magic=b"JAVA", mask=FULL4, offset=4)
    hit = g.match_entry("/opt/app.class", b"\xca\xfe\xba\xbeJAVA")
    assert hit is not None
    assert hit.argv == ("/usr/bin/java", "/opt/app.class")
    assert g.match_entry("/opt/app.class", b"\xca\xfe\xba\xbeJAV") is None
    assert g.match_entry("/opt/app.class", b"JAVA") is None


def test_first_registered_matching_entry_wins():
    g = guard()
    g.register("first", interpreter="/bin/one", magic=b"\x7fELF", mask=FULL4)
    g.register("second", interpreter="/bin/two", magic=b"\x7fELF", mask=FULL4)
    assert g.match_entry("/x", b"\x7fELF").entry.name == "first"
    g.unregister("first")
    assert g.match_entry("/x", b"\x7fELF").entry.name == "second"


def test_extension_entries_match_the_path_suffix_only():
    g = guard()
    g.register("py", interpreter="/usr/bin/python3", extension=".py")
    hit = g.match_entry("run.py", b"#!/usr/bin/env python3\n")
    assert hit.via == "extension"
    assert hit.argv == ("/usr/bin/python3", "run.py")
    assert g.match_entry("run.txt", b"") is None
    assert g.match_entry("runpy", b"") is None
    with pytest.raises(bg.BinfmtError) as no_match:
        g.open_binary("run.txt", b"")
    assert no_match.value.code == "BINFMT_NO_MATCH"


def test_unregister_removes_the_named_entry_and_refuses_unknown_names():
    g = guard()
    g.register("a", interpreter="/bin/a", magic=b"\x01", mask=b"\xff")
    middle = g.register("b", interpreter="/bin/b", magic=b"\x02", mask=b"\xff")
    g.register("c", interpreter="/bin/c", magic=b"\x03", mask=b"\xff")

    assert g.unregister("b") == middle
    assert [item.name for item in g.entries()] == ["a", "c"]

    with pytest.raises(bg.BinfmtError) as unknown_entry:
        g.get("b")
    assert unknown_entry.value.code == "BINFMT_UNKNOWN_ENTRY"

    with pytest.raises(bg.BinfmtError) as unknown_removal:
        g.unregister("zz")
    assert unknown_removal.value.code == "BINFMT_UNKNOWN_ENTRY"
    assert g.stats()["unregistrations"] == 1


def test_fix_binary_handle_survives_unregistration():
    g = guard()
    g.register("elf", interpreter="/usr/bin/qemu", magic=b"\x7fELF", mask=FULL4,
               flags="F")
    handle = g.open_binary("/opt/tool", b"\x7fELF\x02")
    assert handle.handle_id == 1
    assert handle.pinned is True
    assert handle.argv == ("/usr/bin/qemu", "/opt/tool")

    g.unregister("elf")
    assert g.handle(handle.handle_id) == handle

    assert g.close_handle(handle.handle_id) == handle
    with pytest.raises(bg.BinfmtError) as unknown_handle:
        g.handle(handle.handle_id)
    assert unknown_handle.value.code == "BINFMT_UNKNOWN_HANDLE"
    assert g.stats()["handles"] == 1
    assert g.stats()["closed"] == 1


def test_handle_without_fix_binary_goes_stale_after_unregistration():
    g = guard()
    g.register("elf", interpreter="/usr/bin/qemu", magic=b"\x7fELF", mask=FULL4)
    handle = g.open_binary("/opt/tool", b"\x7fELF\x02")
    assert handle.pinned is False

    g.unregister("elf")
    with pytest.raises(bg.BinfmtError) as stale:
        g.handle(handle.handle_id)
    assert stale.value.code == "BINFMT_HANDLE_STALE"

    with pytest.raises(bg.BinfmtError) as unknown_handle:
        g.close_handle(999)
    assert unknown_handle.value.code == "BINFMT_UNKNOWN_HANDLE"


def test_namespaces_keep_separate_tables_and_per_namespace_capacity():
    g = guard(max_entries=2)
    g.register("elf", interpreter="/bin/a", magic=b"\x01", mask=b"\xff",
               namespace="default")
    g.register("elf", interpreter="/bin/b", magic=b"\x02", mask=b"\xff",
               namespace="init")
    assert [item.interpreter for item in g.entries(namespace="init")] == ["/bin/b"]
    assert [item.interpreter for item in g.entries()] == ["/bin/a"]
    assert g.namespaces() == ("default", "init")
    assert g.match_entry("x", b"\x02", namespace="init").entry.interpreter == "/bin/b"
    assert g.match_entry("x", b"\x02") is None

    g.register("second", interpreter="/bin/c", magic=b"\x03", mask=b"\xff")
    with pytest.raises(bg.BinfmtError) as full:
        g.register("third", interpreter="/bin/d", magic=b"\x04", mask=b"\xff")
    assert full.value.code == "BINFMT_CAPACITY_EXCEEDED"
    assert [item.name for item in g.entries()] == ["elf", "second"]


def test_snapshot_is_detached_and_restore_replays_entries_and_handles():
    g = guard()
    g.register("elf", interpreter="/bin/qemu", magic=b"\x7fELF", mask=FULL4, flags="F")
    g.register("py", interpreter="/usr/bin/python3", extension=".py")
    handle = g.open_binary("/opt/tool", b"\x7fELF\x02")

    state = g.snapshot()
    pristine = copy.deepcopy(state)
    assert set(pristine) == {"version", "namespaces", "handles", "stats"}
    assert set(pristine["namespaces"]["default"]) == {"next_index", "entries"}

    state["namespaces"]["default"]["entries"].clear()
    state["handles"].clear()
    assert [item.name for item in g.entries()] == ["elf", "py"]
    assert g.handle(handle.handle_id) == handle

    clone = guard()
    clone.restore(pristine)
    assert [item.name for item in clone.entries()] == ["elf", "py"]
    assert clone.get("py").extension == ".py"
    assert clone.handle(handle.handle_id) == handle
    assert clone.stats()["registrations"] == 2
    assert set(clone.stats()) == {"registrations", "unregistrations", "matches",
                                  "no_match", "replaced", "handles", "closed"}
    assert clone.register("third", interpreter="/bin/x", magic=b"\x05",
                          mask=b"\xff").index == 2


def test_restore_rejects_malformed_state_without_touching_live_data():
    g = guard()
    g.register("elf", interpreter="/bin/qemu", magic=b"\x7fELF", mask=FULL4)
    good = g.snapshot()

    bad_states = [None]
    for key in ("version", "namespaces", "handles", "stats"):
        broken = copy.deepcopy(good)
        broken.pop(key)
        bad_states.append(broken)

    broken = copy.deepcopy(good)
    broken["version"] = 7
    bad_states.append(broken)

    broken = copy.deepcopy(good)
    broken["namespaces"]["default"]["entries"][0]["magic"] = 5
    bad_states.append(broken)

    broken = copy.deepcopy(good)
    broken["namespaces"]["default"].pop("next_index")
    bad_states.append(broken)

    broken = copy.deepcopy(good)
    broken["stats"].pop("matches")
    bad_states.append(broken)

    for bad in bad_states:
        with pytest.raises(bg.BinfmtError) as refused:
            g.restore(bad)
        assert refused.value.code == "BINFMT_SNAPSHOT_INVALID"

    assert [item.name for item in g.entries()] == ["elf"]
    assert g.stats()["registrations"] == 1


def test_concurrent_registration_never_exposes_a_partial_table():
    g = guard()
    errors = []
    observed = [()]
    stop = threading.Event()

    def writer():
        try:
            for index in range(40):
                name = f"e{index:02d}"
                g.register(name, interpreter="/usr/bin/qemu", magic=b"\x7fELF",
                           mask=FULL4)
                g.unregister(name)
        except Exception as exc:  # pragma: no cover - reported through errors
            errors.append(repr(exc))
        finally:
            stop.set()

    def reader():
        while not stop.is_set():
            try:
                observed.append(tuple(item.name for item in g.entries()))
            except Exception as exc:  # pragma: no cover - reported through errors
                errors.append(repr(exc))

    readers = [threading.Thread(target=reader) for _ in range(3)]
    for thread in readers:
        thread.start()
    writer_thread = threading.Thread(target=writer)
    writer_thread.start()
    writer_thread.join()
    for thread in readers:
        thread.join()

    assert errors == []
    assert all(len(names) <= 1 for names in observed)
    assert all(len(set(names)) == len(names) for names in observed)
    assert g.entries() == ()
    assert g.stats()["registrations"] == 40
    assert g.stats()["unregistrations"] == 40
