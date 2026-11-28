import copy
import threading
import zipfile

import pytest

import macro_threat_analyzer as me


def analyzer(**kwargs):
    return me.MacroThreatAnalyzer(**kwargs)


def build_archive(path, members):
    with zipfile.ZipFile(path, "w") as archive:
        for name, data in members.items():
            archive.writestr(name, data)


def test_extract_streams_returns_sorted_streams(tmp_path):
    path = tmp_path / "sample.docm"
    build_archive(path, {
        "word/vbaProject.bin": b"Sub AutoOpen()\nEnd Sub",
        "xl/vbaProject.bin": b"Sub Workbook_Open()\nEnd Sub",
        "[Content_Types].xml": b"<Types/>",
    })
    streams = analyzer().extract_streams(str(path))
    assert [row.part for row in streams] == ["word/vbaProject.bin",
                                             "xl/vbaProject.bin"]
    assert streams[0].size == len(b"Sub AutoOpen()\nEnd Sub")
    assert streams[0].digest != streams[1].digest
    assert all(len(row.digest) == 64 for row in streams)


def test_extract_streams_rejects_bad_archives_and_over_limit(tmp_path):
    ana = analyzer()
    with pytest.raises(me.MacroError) as missing:
        ana.extract_streams(str(tmp_path / "absent.docm"))
    assert missing.value.code == "MACRO_ARCHIVE_UNREADABLE"

    plain = tmp_path / "plain.docm"
    plain.write_text("not a zip", encoding="utf-8")
    with pytest.raises(me.MacroError) as invalid:
        ana.extract_streams(str(plain))
    assert invalid.value.code == "MACRO_ARCHIVE_INVALID"

    archive = tmp_path / "many.docm"
    build_archive(archive, {"a/vbaProject.bin": b"one",
                            "b/vbaProject.bin": b"two"})
    with pytest.raises(me.MacroError) as limit:
        analyzer(max_streams=1).extract_streams(str(archive))
    assert limit.value.code == "MACRO_STREAM_LIMIT"


def test_auto_entrypoints_returns_canonical_order():
    ana = analyzer()
    code = ("Sub Document_Open()\nEnd Sub\n"
            "sub autoopen()\nEnd Sub\n"
            "Sub AutoOpen()\nEnd Sub\n"
            "Sub Helper()\nEnd Sub\n")
    assert ana.auto_entrypoints(code) == ("Document_Open", "AutoOpen")
    assert ana.auto_entrypoints("") == ()


def test_auto_entrypoints_rejects_non_string_code():
    ana = analyzer()
    for code in (None, 5, b"Sub AutoOpen()"):
        with pytest.raises(me.MacroError) as exc:
            ana.auto_entrypoints(code)
        assert exc.value.code == "MACRO_CODE_INVALID"


def test_deobfuscate_concatenation_and_chr():
    ana = analyzer()
    assert ana.deobfuscate('"cmd " & "whoami"') == "cmd whoami"
    assert ana.deobfuscate('"po" & Chr(119) & "er"') == "power"
    assert ana.deobfuscate('Chr(99) & "md"') == "cmd"
    assert ana.deobfuscate('"plain"') == "plain"


def test_deobfuscate_rejects_invalid_expressions():
    ana = analyzer()
    for expr in ("", None, 5):
        with pytest.raises(me.MacroError) as exc:
            ana.deobfuscate(expr)
        assert exc.value.code == "MACRO_EXPR_INVALID"


def test_dangerous_calls_separate_shell_statement_from_object_string():
    ana = analyzer()
    assert ana.dangerous_calls(
        'Sub AutoOpen()\n  Shell "cmd /c whoami"\nEnd Sub') == ("shell",)
    assert ana.dangerous_calls(
        'Set w = CreateObject("WScript.Shell")\nw.Run "calc"') == (
            "createobject", "wscript.shell")


def test_dangerous_calls_ignore_benign_code():
    ana = analyzer()
    code = 'Sub Helper()\n  Dim x\n  x = 1\n  MsgBox "ok"\nEnd Sub\n'
    assert ana.dangerous_calls(code) == ()


def test_score_sums_weights_and_caps():
    ana = analyzer()
    assert ana.score(()) == 0
    assert ana.score(("shell",)) == 40
    assert ana.score(("shell", "powershell")) == 70
    assert ana.score(("shell", "shell")) == 40
    assert ana.score(("unknown",)) == 0
    assert ana.score(("shell", "powershell", "wscript.shell")) == 100


def test_analyze_flags_auto_exec_macro(tmp_path):
    path = tmp_path / "invoice.docm"
    code = ('Sub AutoOpen()\n'
            '  Shell "cmd /c whoami"\n'
            '  CreateObject("WScript.Shell").Run "powershell -enc AAAA"\n'
            'End Sub\n')
    build_archive(path, {"word/vbaProject.bin": code.encode("latin-1")})
    report = analyzer().analyze(str(path))
    assert isinstance(report, me.MacroReport)
    assert report.document == "invoice.docm"
    assert len(report.digest) == 64
    assert len(report.streams) == 1
    assert report.entrypoints == ("AutoOpen",)
    assert report.calls == ("createobject", "powershell", "shell",
                            "wscript.shell")
    assert report.score == 100
    assert report.verdict == "malicious"
    assert report.cached is False


def test_analyze_archive_without_macro_streams_is_clean(tmp_path):
    path = tmp_path / "report.docx"
    build_archive(path, {"word/document.xml": b"<w:document/>",
                         "_rels/.rels": b"<Relationships/>"})
    report = analyzer().analyze(str(path))
    assert report.streams == ()
    assert report.entrypoints == ()
    assert report.calls == ()
    assert report.score == 0
    assert report.verdict == "clean"
    assert report.cached is False


def test_analyze_caches_by_content_digest(tmp_path):
    path = tmp_path / "cached.docm"
    code = 'Sub Document_Open()\n  Shell "cmd /c calc"\nEnd Sub\n'
    build_archive(path, {"word/vbaProject.bin": code.encode("latin-1")})
    ana = analyzer()
    first = ana.analyze(str(path))
    second = ana.analyze(str(path))
    assert first.cached is False
    assert second.cached is True
    assert (second.digest, second.score, second.verdict) == (
        first.digest, first.score, first.verdict)
    assert ana.stats() == {"documents": 1, "streams": 1, "cache_hits": 1}


def test_snapshot_is_detached_and_restore_roundtrips(tmp_path):
    path = tmp_path / "snap.docm"
    code = 'Sub AutoOpen()\n  Shell "cmd /c calc"\nEnd Sub\n'
    build_archive(path, {"word/vbaProject.bin": code.encode("latin-1")})
    ana = analyzer()
    ana.analyze(str(path))
    state = ana.snapshot()
    pristine = copy.deepcopy(state)
    assert set(pristine) == {"version", "cache", "stats"}

    state["cache"].clear()
    state["stats"]["documents"] = 99
    assert ana.stats()["documents"] == 1
    assert ana.analyze(str(path)).cached is True

    clone = analyzer()
    clone.restore(pristine)
    assert clone.stats() == {"documents": 1, "streams": 1, "cache_hits": 0}
    restored = clone.analyze(str(path))
    assert restored.cached is True
    assert restored.verdict == "suspicious"


def test_restore_rejects_malformed_state_and_keeps_live_data(tmp_path):
    path = tmp_path / "live.docm"
    code = 'Sub AutoOpen()\n  Shell "cmd /c calc"\nEnd Sub\n'
    build_archive(path, {"word/vbaProject.bin": code.encode("latin-1")})
    ana = analyzer()
    ana.analyze(str(path))
    bad_states = [
        None,
        {},
        {"version": 2, "cache": {}, "stats": {}},
        {"version": 1, "cache": [], "stats": {}},
        {"version": 1, "cache": {}, "stats": {"documents": 1}},
    ]
    for bad in bad_states:
        with pytest.raises(me.MacroError) as exc:
            ana.restore(bad)
        assert exc.value.code == "MACRO_SNAPSHOT_INVALID"
    assert ana.stats()["documents"] == 1
    assert ana.analyze(str(path)).cached is True


def test_concurrent_analysis_keeps_every_document(tmp_path):
    paths = []
    for index in range(6):
        path = tmp_path / f"doc-{index}.docm"
        code = (f'Sub AutoOpen()\n  Shell "cmd /c task{index}"\n'
                f'  MsgBox "{index}"\nEnd Sub\n')
        build_archive(path, {"word/vbaProject.bin": code.encode("latin-1")})
        paths.append(str(path))

    ana = analyzer()
    errors = []
    barrier = threading.Barrier(len(paths))

    def worker(target):
        try:
            barrier.wait(timeout=5)
            report = ana.analyze(target)
            assert report.verdict == "suspicious"
            assert report.entrypoints == ("AutoOpen",)
        except Exception as exc:  # pragma: no cover - surfaced through errors
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker, args=(path,)) for path in paths]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert ana.stats()["documents"] == len(paths)
    assert ana.stats()["streams"] == len(paths)
    assert ana.stats()["cache_hits"] == 0
