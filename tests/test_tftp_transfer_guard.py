import copy
import threading

import pytest

import tftp_transfer_guard as tg

NOW = 500
CLIENT = "c1"
CLIENT_TID = 12001


def guard(**kwargs):
    return tg.TftpTransferGuard(**kwargs)


def started(path="/pub/file.bin", client=CLIENT, tid=CLIENT_TID, options=None,
            **kwargs):
    g = guard(**kwargs)
    info = g.begin_transfer(client_id=client, client_tid=tid, path=path,
                            options=options, now=NOW)
    return g, info


def test_begin_transfer_allocates_active_transfer():
    g, info = started(options={"blksize": "1024"})
    assert isinstance(info, tg.TransferInfo)
    assert info.transfer_id.startswith("t-")
    assert info.client_id == CLIENT
    assert info.client_tid == CLIENT_TID
    assert (info.path, info.mode) == ("/pub/file.bin", "octet")
    assert info.blksize == 1024
    assert info.timeout == 5
    assert info.state == "active"
    assert (info.expected_block, info.bytes_received) == (1, 0)
    assert info.server_tid == g.server_tid_for(info.transfer_id)
    assert info.server_tid > 0
    assert g.stats()["transfers_started"] == 1


def test_begin_transfer_rejects_bad_mode():
    g = guard()
    with pytest.raises(tg.TftpError) as exc:
        g.begin_transfer(client_id=CLIENT, client_tid=CLIENT_TID,
                         path="/pub/f.bin", mode="http", now=NOW)
    assert exc.value.code == "TFTP_BAD_MODE"
    info = g.begin_transfer(client_id=CLIENT, client_tid=CLIENT_TID,
                            path="/pub/f.bin", mode="netascii", now=NOW)
    assert info.mode == "netascii"
    assert g.stats()["transfers_started"] == 1


def test_begin_transfer_rejects_unsafe_path():
    g = guard()
    for bad_path in ("", "   ", "../etc/passwd", "/pub/../../etc/shadow"):
        with pytest.raises(tg.TftpError) as exc:
            g.begin_transfer(client_id=CLIENT, client_tid=CLIENT_TID,
                             path=bad_path, now=NOW)
        assert exc.value.code == "TFTP_BAD_PATH"
    assert g.active_transfers() == []


def test_negotiate_options_applies_blksize_bounds():
    g = guard()
    assert g.negotiate_options({"blksize": "8"})["blksize"] == 8
    assert g.negotiate_options({"blksize": "65464"})["blksize"] == 65464
    for bad in ("7", "65465", "zero", "512.0"):
        with pytest.raises(tg.TftpError) as exc:
            g.negotiate_options({"blksize": bad})
        assert exc.value.code == "TFTP_BAD_OPTION"


def test_negotiate_options_applies_timeout_bounds():
    g = guard()
    assert g.negotiate_options({"timeout": "1"})["timeout"] == 1
    assert g.negotiate_options({"timeout": "255"})["timeout"] == 255
    for bad in ("0", "256", "-3"):
        with pytest.raises(tg.TftpError) as exc:
            g.negotiate_options({"timeout": bad})
        assert exc.value.code == "TFTP_BAD_OPTION"


def test_negotiate_options_ignores_unknown_keys():
    g = guard()
    assert g.negotiate_options(None) == {"blksize": 512, "timeout": 5}
    assert g.negotiate_options({}) == {"blksize": 512, "timeout": 5}
    assert g.negotiate_options({"tsize": "1000", "blksize": "1024"}) == {
        "blksize": 1024, "timeout": 5}


def test_accept_data_in_order_advances_block():
    g, info = started()
    first = g.accept_data(transfer_id=info.transfer_id, block=1,
                          payload=b"x" * 512, client_tid=CLIENT_TID, now=NOW)
    assert first.accepted is True
    assert first.code == "TFTP_ACK"
    assert first.block == 1
    assert first.next_block == 2
    assert first.bytes_received == 512
    assert first.duplicate is False
    second = g.accept_data(transfer_id=info.transfer_id, block=2,
                           payload=b"y" * 100, client_tid=CLIENT_TID, now=NOW)
    assert second.next_block == 3
    assert second.bytes_received == 612
    assert g.transfer_info(info.transfer_id).bytes_received == 612


def test_accept_data_duplicate_block_is_acked_without_double_count():
    g, info = started()
    g.accept_data(transfer_id=info.transfer_id, block=1, payload=b"x" * 512,
                  client_tid=CLIENT_TID, now=NOW)
    again = g.accept_data(transfer_id=info.transfer_id, block=1,
                          payload=b"x" * 512, client_tid=CLIENT_TID, now=NOW)
    assert again.accepted is False
    assert again.duplicate is True
    assert again.code == "TFTP_DUPLICATE"
    assert again.next_block == 2
    assert again.bytes_received == 512
    assert g.stats()["duplicate_blocks"] == 1


def test_accept_data_oversize_payload_rejected():
    g, info = started(options={"blksize": "64"})
    with pytest.raises(tg.TftpError) as exc:
        g.accept_data(transfer_id=info.transfer_id, block=1,
                      payload=b"z" * 65, client_tid=CLIENT_TID, now=NOW)
    assert exc.value.code == "TFTP_OVERSIZE_BLOCK"
    row = g.transfer_info(info.transfer_id)
    assert (row.expected_block, row.bytes_received) == (1, 0)


def test_per_client_concurrency_cap():
    g, first = started(max_concurrent_per_client=2)
    g.begin_transfer(client_id=CLIENT, client_tid=CLIENT_TID + 1, path="/pub/b.bin", now=NOW)
    with pytest.raises(tg.TftpError) as exc:
        g.begin_transfer(client_id=CLIENT, client_tid=CLIENT_TID + 2,
                         path="/pub/c.bin", now=NOW)
    assert exc.value.code == "TFTP_TOO_MANY_TRANSFERS"
    other = g.begin_transfer(client_id="c2", client_tid=CLIENT_TID + 3,
                             path="/pub/c.bin", now=NOW)
    assert other.client_id == "c2"
    assert len(g.active_transfers(CLIENT)) == 2


def test_file_size_quota_enforced():
    g, info = started(max_file_bytes=1000)
    g.accept_data(transfer_id=info.transfer_id, block=1, payload=b"x" * 512,
                  client_tid=CLIENT_TID, now=NOW)
    with pytest.raises(tg.TftpError) as exc:
        g.accept_data(transfer_id=info.transfer_id, block=2, payload=b"y" * 512,
                      client_tid=CLIENT_TID, now=NOW)
    assert exc.value.code == "TFTP_QUOTA_EXCEEDED"
    row = g.transfer_info(info.transfer_id)
    assert (row.expected_block, row.bytes_received) == (2, 512)
    tail = g.accept_data(transfer_id=info.transfer_id, block=2,
                         payload=b"y" * 488, client_tid=CLIENT_TID, now=NOW)
    assert tail.accepted is True
    assert tail.bytes_received == 1000


def test_complete_transfer_frees_client_slot():
    g, info = started(max_concurrent_per_client=1)
    done = g.complete_transfer(info.transfer_id)
    assert done.state == "done"
    assert g.active_transfers(CLIENT) == []
    assert g.active_transfers() == []
    restarted = g.begin_transfer(client_id=CLIENT, client_tid=CLIENT_TID + 5,
                                 path="/pub/next.bin", now=NOW)
    assert restarted.state == "active"
    assert g.stats()["transfers_completed"] == 1


def test_abort_transfer_is_idempotent():
    g, info = started()
    assert g.abort_transfer(info.transfer_id, reason="client gone") is True
    assert g.transfer_info(info.transfer_id).state == "aborted"
    assert g.abort_transfer(info.transfer_id) is False
    assert g.active_transfers(CLIENT) == []
    with pytest.raises(tg.TftpError) as exc:
        g.accept_data(transfer_id=info.transfer_id, block=1, payload=b"x" * 512,
                      client_tid=CLIENT_TID, now=NOW)
    assert exc.value.code == "TFTP_TRANSFER_CLOSED"
    assert g.stats() == {"transfers_started": 1, "transfers_completed": 0,
                         "transfers_aborted": 1, "duplicate_blocks": 0,
                         "bytes_accepted": 0}


def test_snapshot_is_detached_and_restore_keeps_block_and_bytes():
    g, info = started()
    g.accept_data(transfer_id=info.transfer_id, block=1, payload=b"x" * 512,
                  client_tid=CLIENT_TID, now=NOW)
    g.accept_data(transfer_id=info.transfer_id, block=2, payload=b"y" * 512,
                  client_tid=CLIENT_TID, now=NOW)
    state = g.snapshot()
    pristine = copy.deepcopy(state)
    assert set(pristine) == {"version", "transfers", "budget", "counters"}

    state["transfers"].clear()
    state["budget"]["used"] = 0
    assert g.transfer_info(info.transfer_id).bytes_received == 1024
    assert g.active_transfers(CLIENT)[0].expected_block == 3

    clone = guard()
    clone.restore(pristine)
    row = clone.transfer_info(info.transfer_id)
    assert row.expected_block == 3
    assert row.bytes_received == 1024
    assert row.server_tid == info.server_tid
    cont = clone.accept_data(transfer_id=info.transfer_id, block=3,
                             payload=b"z" * 256, client_tid=CLIENT_TID, now=NOW)
    assert cont.accepted is True
    assert cont.next_block == 4
    assert cont.bytes_received == 1280


def test_concurrent_transfers_do_not_share_state():
    g = guard(max_concurrent_per_client=4, total_byte_budget=100_000)
    errors = []
    barrier = threading.Barrier(4)
    infos = {}

    def worker(index):
        try:
            tid = CLIENT_TID + index
            info = g.begin_transfer(client_id="c%d" % index, client_tid=tid,
                                    path="/pub/w%d.bin" % index, now=NOW)
            infos[index] = info.transfer_id
            barrier.wait(timeout=5)
            for block in range(1, 11):
                out = g.accept_data(transfer_id=info.transfer_id, block=block,
                                    payload=b"q" * 512, client_tid=tid, now=NOW)
                if out.accepted is not True:
                    errors.append((index, block, out.code))
        except Exception as exc:  # pragma: no cover - reported through errors
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    for index in range(4):
        row = g.transfer_info(infos[index])
        assert row.bytes_received == 5120
        assert row.expected_block == 11
    assert g.snapshot()["budget"]["used"] == 4 * 5120
    assert g.stats()["bytes_accepted"] == 4 * 5120
