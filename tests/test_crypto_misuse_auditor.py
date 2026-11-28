import copy
import threading

import pytest

import crypto_misuse_auditor as ca

WEAK_HASH_SOURCE = (
    "import hashlib\n"
    "\n"
    "def digest_one(data):\n"
    "    return hashlib.md5(data).hexdigest()\n"
    "\n"
    "def digest_two(data):\n"
    "    return hashlib.sha1(data).digest()\n"
)


def auditor(**kwargs):
    return ca.CryptoMisuseAuditor(**kwargs)


def test_audit_source_flags_weak_hash_calls():
    out = auditor().audit_source(WEAK_HASH_SOURCE, filename="hashes.py")
    assert isinstance(out, ca.AuditOutcome)
    assert out.module == "hashes.py"
    assert out.cached is False
    assert [(row.rule, row.line) for row in out.findings] == [
        ("weak_hash", 4), ("weak_hash", 7)]
    assert all(row.file == "hashes.py" for row in out.findings)
    assert "md5" in out.findings[0].evidence
    assert "sha1" in out.findings[1].evidence
    assert out.verdict == "medium"


def test_audit_source_accepts_strong_hashes_and_exposes_rules():
    source = (
        "import hashlib\n"
        "def digest(data):\n"
        "    return hashlib.sha256(data).digest() + hashlib.sha512(data).digest()\n"
    )
    aud = auditor()
    out = aud.audit_source(source, filename="strong.py")
    assert out.findings == ()
    assert out.verdict == "none"
    rules = aud.rules()
    assert set(rules) == {"weak_hash", "weak_cipher", "ecb_mode", "static_iv",
                          "insecure_random", "token_algo_none"}
    assert list(rules) == sorted(rules)


def test_audit_module_and_source_reject_invalid_inputs():
    aud = auditor()
    for tree in (object(), "import hashlib", None):
        with pytest.raises(ca.CryptoAuditError) as exc:
            aud.audit_module(tree)
        assert exc.value.code == "CRYPTO_TREE_INVALID"
    with pytest.raises(ca.CryptoAuditError) as syntax:
        aud.audit_source("def broken(:\n", filename="bad.py")
    assert syntax.value.code == "CRYPTO_SOURCE_INVALID"
    with pytest.raises(ca.CryptoAuditError) as missing:
        aud.audit_source(None, filename="bad.py")
    assert missing.value.code == "CRYPTO_SOURCE_INVALID"
    assert aud.stats()["modules"] == 0


def test_audit_file_reads_source_and_reports_missing_file(tmp_path):
    aud = auditor()
    path = tmp_path / "module_one.py"
    path.write_text("import hashlib\ndef f(d):\n    return hashlib.md5(d)\n",
                    encoding="utf-8")
    out = aud.audit_file(str(path))
    assert out.module == "module_one.py"
    assert len(out.findings) == 1
    assert out.findings[0].file == "module_one.py"
    assert out.findings[0].line == 3

    with pytest.raises(ca.CryptoAuditError) as exc:
        aud.audit_file(str(tmp_path / "absent.py"))
    assert exc.value.code == "CRYPTO_FILE_UNREADABLE"


def test_weak_block_ciphers_are_flagged():
    source = (
        "from Crypto.Cipher import DES\n"
        "def enc(key, data):\n"
        "    return DES.new(key, DES.MODE_ECB).encrypt(data)\n"
    )
    out = auditor().audit_source(source, filename="des.py")
    assert [row.rule for row in out.findings] == ["ecb_mode", "weak_cipher"]
    assert all(row.line == 3 for row in out.findings)
    assert out.verdict == "high"


def test_ecb_mode_is_flagged_with_evidence():
    source = (
        "from Crypto.Cipher import AES\n"
        "def enc(key, data):\n"
        "    return AES.new(key, AES.MODE_ECB).encrypt(data)\n"
    )
    out = auditor().audit_source(source, filename="ecb.py")
    assert [row.rule for row in out.findings] == ["ecb_mode"]
    assert "MODE_ECB" in out.findings[0].evidence
    assert out.verdict == "high"


def test_cbc_with_random_iv_is_clean():
    source = (
        "import os\n"
        "from Crypto.Cipher import AES\n"
        "def enc(key, data):\n"
        "    iv = os.urandom(16)\n"
        "    return AES.new(key, AES.MODE_CBC, iv).encrypt(data)\n"
    )
    out = auditor().audit_source(source, filename="cbc.py")
    assert out.findings == ()
    assert out.verdict == "none"


def test_static_iv_is_flagged():
    source = (
        "from Crypto.Cipher import AES\n"
        "def enc(key, data):\n"
        "    return AES.new(key, AES.MODE_CBC, iv=b'\\x00' * 16).encrypt(data)\n"
    )
    out = auditor().audit_source(source, filename="static_iv.py")
    assert [row.rule for row in out.findings] == ["static_iv"]
    assert "iv=" in out.findings[0].evidence
    assert out.verdict == "high"


def test_insecure_random_for_tokens_is_flagged():
    source = (
        "import random\n"
        "def make_token():\n"
        "    return random.getrandbits(64)\n"
    )
    out = auditor().audit_source(source, filename="token.py")
    assert [row.rule for row in out.findings] == ["insecure_random"]
    assert "getrandbits" in out.findings[0].evidence
    assert out.findings[0].line == 3
    assert out.verdict == "medium"


def test_token_algorithm_none_is_flagged():
    source = (
        "import jwt\n"
        "def sign(payload):\n"
        "    return jwt.encode(payload, 'k', algorithm='none')\n"
    )
    out = auditor().audit_source(source, filename="jwt_none.py")
    assert [row.rule for row in out.findings] == ["token_algo_none"]
    assert "algorithm" in out.findings[0].evidence
    assert out.verdict == "medium"


def test_findings_are_deduplicated_across_audits():
    aud = auditor()
    source = "import hashlib\ndef f(d):\n    return hashlib.md5(d)\n"
    first = aud.audit_source(source, filename="dup.py")
    second = aud.audit_source(source, filename="dup.py")
    assert len(first.findings) == 1
    assert len(second.findings) == 1
    assert aud.findings() == (first.findings[0],)
    keys = [(row.file, row.line, row.rule) for row in aud.findings()]
    assert keys == [("dup.py", 3, "weak_hash")]


def test_repeated_audit_hits_content_cache():
    aud = auditor()
    source = "import hashlib\ndef f(d):\n    return hashlib.sha1(d)\n"
    first = aud.audit_source(source, filename="cache.py")
    second = aud.audit_source(source, filename="cache.py")
    assert first.cached is False
    assert second.cached is True
    assert second.findings == first.findings
    assert aud.stats() == {"modules": 1, "findings": 1, "wrappers": 0,
                           "cache_hits": 1}


def test_snapshot_is_detached_and_restore_roundtrips():
    aud = auditor()
    out = aud.audit_source(WEAK_HASH_SOURCE, filename="hashes.py")
    state = aud.snapshot()
    pristine = copy.deepcopy(state)
    assert set(pristine) == {"version", "findings", "wrappers", "stats"}

    state["findings"].clear()
    state["wrappers"].clear()
    state["stats"]["modules"] = 99
    assert aud.stats()["modules"] == 1
    assert len(aud.findings()) == 2

    clone = auditor()
    clone.restore(pristine)
    assert clone.stats() == {"modules": 1, "findings": 2, "wrappers": 0,
                             "cache_hits": 0}
    assert clone.findings() == out.findings
    cached = clone.audit_source(WEAK_HASH_SOURCE, filename="hashes.py")
    assert cached.cached is True
    assert cached.verdict == "medium"


def test_restore_rejects_malformed_state_and_keeps_live_data():
    aud = auditor()
    aud.audit_source(WEAK_HASH_SOURCE, filename="hashes.py")
    bad_states = [
        None,
        {},
        {"version": 2, "findings": [], "wrappers": {}, "stats": {}},
        {"version": 1, "findings": "nope", "wrappers": {}, "stats": {}},
        {"version": 1, "findings": [], "wrappers": [], "stats": {}},
        {"version": 1, "findings": [], "wrappers": {}, "stats": {"modules": 1}},
    ]
    for bad in bad_states:
        with pytest.raises(ca.CryptoAuditError) as exc:
            aud.restore(bad)
        assert exc.value.code == "CRYPTO_SNAPSHOT_INVALID"
    assert aud.stats()["modules"] == 1
    assert len(aud.findings()) == 2


def test_concurrent_audits_keep_every_module():
    aud = auditor()
    sources = [
        (f"import hashlib\ndef f{i}(d):\n    return hashlib.md5(d)\n",
         f"module_{i}.py")
        for i in range(8)
    ]
    errors = []
    barrier = threading.Barrier(len(sources))

    def worker(item):
        try:
            barrier.wait(timeout=5)
            out = aud.audit_source(item[0], filename=item[1])
            assert len(out.findings) == 1
            assert out.verdict == "medium"
        except Exception as exc:  # pragma: no cover - surfaced through errors
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker, args=(item,)) for item in sources]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert aud.stats()["modules"] == len(sources)
    assert aud.stats()["findings"] == len(sources)
    assert aud.stats()["cache_hits"] == 0
    keys = [(row.file, row.line, row.rule) for row in aud.findings()]
    assert keys == sorted(keys)
