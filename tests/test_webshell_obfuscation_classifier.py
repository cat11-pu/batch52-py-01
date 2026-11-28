import base64
import copy
import hashlib
import threading

import pytest

import webshell_obfuscation_classifier as ws

PAYLOAD = "<?php system($_GET['c']); file_put_contents('x','y'); ?>"
B64_PAYLOAD = base64.b64encode(PAYLOAD.encode()).decode()
HEX_PAYLOAD = "passthru($_POST['cmd']);"
HEX_TEXT = HEX_PAYLOAD.encode().hex()


def classifier(**kwargs):
    return ws.WebShellClassifier(**kwargs)


def test_decode_chain_peels_single_base64_layer():
    ev = classifier()
    chain = ev.decode_chain(B64_PAYLOAD.encode())
    assert chain == ws.DecodeChain(steps=("base64",), plaintext=PAYLOAD,
                                   truncated=False, reason="")


def test_decode_chain_peels_single_hex_layer():
    ev = classifier()
    chain = ev.decode_chain(HEX_TEXT.encode())
    assert chain.steps == ("hex",)
    assert chain.plaintext == HEX_PAYLOAD
    assert chain.truncated is False


def test_decode_chain_leaves_plaintext_untouched():
    ev = classifier()
    chain = ev.decode_chain(b"print('ok');")
    assert chain.steps == ()
    assert chain.plaintext == "print('ok');"
    assert (chain.truncated, chain.reason) == (False, "")


def test_iter_decode_stops_at_layer_budget():
    ev = classifier()
    chain = ev.iter_decode(B64_PAYLOAD.encode(), {"max_layers": 0, "max_bytes": 1024})
    assert chain.steps == ()
    assert chain.plaintext == B64_PAYLOAD
    assert (chain.truncated, chain.reason) == (True, "MAX_LAYERS")


def test_iter_decode_stops_at_byte_budget():
    ev = classifier()
    chain = ev.iter_decode(B64_PAYLOAD.encode(), {"max_layers": 3, "max_bytes": 4})
    assert chain.steps == ()
    assert chain.plaintext == B64_PAYLOAD
    assert (chain.truncated, chain.reason) == (True, "MAX_BYTES")


def test_iter_decode_rejects_bad_budget():
    ev = classifier()
    for budget in ({"max_layers": 3}, {"max_bytes": 10},
                   "nope", {"max_layers": -1, "max_bytes": 10},
                   {"max_layers": 1, "max_bytes": -1}):
        with pytest.raises(ws.WebShellError) as refused:
            ev.iter_decode(B64_PAYLOAD.encode(), budget)
        assert refused.value.code == "BUDGET_INVALID"


def test_score_plaintext_weights_exec_write_and_network():
    ev = classifier()
    result = ev.score_plaintext(
        "eval($c); file_put_contents('/tmp/x', $d); fsockopen($h, 80);")
    assert result.hits == ("eval", "file_put_contents", "fsockopen")
    assert result.categories == ("exec", "net", "write")
    assert result.score == 6


def test_score_plaintext_requires_whole_tokens():
    ev = classifier()
    result = ev.score_plaintext(
        "evaluate_the_result(); system_check(); file_get_contents_extra();")
    assert result.hits == ()
    assert result.categories == ()
    assert result.score == 0


def test_classify_file_reports_malicious_sample(tmp_path):
    ev = classifier()
    blob = B64_PAYLOAD.encode()
    sample = tmp_path / "upload.php"
    sample.write_bytes(blob)
    report = ev.classify(str(sample))
    assert report.sha == hashlib.sha256(blob).hexdigest()
    assert report.steps == ("base64",)
    assert report.hits == ("file_put_contents", "system")
    assert report.score == 5
    assert report.verdict == "malicious"
    assert report.cached is False


def test_classify_missing_file_is_rejected(tmp_path):
    ev = classifier()
    with pytest.raises(ws.WebShellError) as refused:
        ev.classify(str(tmp_path / "gone.php"))
    assert refused.value.code == "SAMPLE_MISSING"


def test_classify_empty_file_is_clean(tmp_path):
    ev = classifier()
    sample = tmp_path / "empty.php"
    sample.write_bytes(b"")
    report = ev.classify(str(sample))
    assert report.sha == hashlib.sha256(b"").hexdigest()
    assert (report.steps, report.hits, report.score) == ((), (), 0)
    assert report.verdict == "clean"


def test_scan_bytes_caches_repeated_content():
    ev = classifier()
    blob = base64.b64encode(b"<?php shell_exec($_GET['c']); ?>")
    first = ev.scan_bytes(blob, "same.php")
    second = ev.scan_bytes(blob, "same.php")
    assert first.cached is False
    assert second.cached is True
    assert second.sha == first.sha
    assert second.verdict == "suspicious"
    assert ev.stats() == {"scans": 1, "cache_hits": 1, "layers": 1,
                          "truncated": 0, "restores": 0}
    assert [item.sha for item in ev.reports()] == [first.sha]


def test_concurrent_scans_analyze_each_content_once():
    ev = classifier()
    blob = base64.b64encode(b"<?php eval($c); fwrite($h, $d); ?>")
    results = []
    errors = []
    barrier = threading.Barrier(8)

    def worker():
        try:
            barrier.wait(timeout=5)
            results.append(ev.scan_bytes(blob, "burst.php"))
        except Exception as exc:  # pragma: no cover - reported through errors
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert len(results) == 8
    assert {item.verdict for item in results} == {"malicious"}
    assert sum(1 for item in results if not item.cached) == 1
    assert ev.stats()["scans"] == 1
    assert ev.stats()["cache_hits"] == 7


def test_snapshot_restore_keeps_cache_and_stats():
    ev = classifier()
    blob = B64_PAYLOAD.encode()
    ev.scan_bytes(blob, "first.php")

    state = ev.snapshot()
    pristine = copy.deepcopy(state)
    assert set(state) == {"version", "entries", "stats"}
    state["entries"].clear()
    state["stats"]["scans"] = 99
    assert ev.stats()["scans"] == 1
    assert ev.scan_bytes(blob, "first.php").cached is True

    clone = classifier()
    clone.restore(pristine)
    assert clone.stats()["scans"] == 1
    assert clone.stats()["restores"] == 1
    restored = clone.scan_bytes(blob, "first.php")
    assert restored.cached is True
    assert restored.verdict == "malicious"
    assert [item.sha for item in clone.reports()] == [restored.sha]


def test_restore_rejects_malformed_state():
    ev = classifier()
    ev.scan_bytes(B64_PAYLOAD.encode(), "first.php")
    bad_states = [
        {},
        {"version": 2, "entries": {}, "stats": {}},
        {"version": 1, "entries": {}, "stats": {"scans": 0}},
    ]
    for bad in bad_states:
        with pytest.raises(ws.WebShellError) as refused:
            ev.restore(bad)
        assert refused.value.code == "SNAPSHOT_INVALID"
    assert ev.stats()["scans"] == 1
    assert ev.stats()["restores"] == 0
    assert len(ev.reports()) == 1
