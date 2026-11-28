# batch52-py-safety-b-05

## 题面

固件升级通道这两天出了两件事：一台设备刷完固件校验不过，日志里看到传输中途一直报成功，但内容已被改过，换小包重刷又能过；另一台设备刷 40MB 的包卡在 32MB 附近反复超时，重试十几次都过不去，最后是换了台设备才刷完；抓包还看到服务端用同一个端口应答所有客户端，分不清哪个数据包属于哪次传输。请在 gsb/batch52-py-safety-b-05 的 tftp_transfer_guard.py 里补全 TftpTransferGuard，把传输标识、选项协商、块号跟踪与额度封顶做完整。

公开接口：TftpTransferGuard(*, max_concurrent_per_client=4, max_file_bytes=1_000_000, total_byte_budget=10_000_000, default_blksize=512, port_base=40000)；negotiate_options(options) 返回归一化后的 blksize 与 timeout；begin_transfer(client_id, client_tid, path, mode, options, now) 返回 TransferInfo；accept_data(transfer_id, block, payload, client_tid, now) 返回 DataAck(accepted, block, next_block, bytes_received, duplicate, code)；server_tid_for(transfer_id)；transfer_info(transfer_id)；complete_transfer(transfer_id)；abort_transfer(transfer_id, reason)；active_transfers(client_id)；snapshot()、restore(state)、stats()。异常一律抛 TftpError(code, detail)。

要修的地方：①路径为空、全空白或含 .. 段报 TFTP_BAD_PATH，模式只认 octet 与 netascii，其它报 TFTP_BAD_MODE；②blksize 只接受 8 到 65464 的十进制整数，timeout 只接受 1 到 255，越界或非数字报 TFTP_BAD_OPTION，未知选项忽略、缺省取 512 与 5 秒；③新传输从 1 号块开始，初始已收字节为 0，状态为 active，传输标识形如 t- 加序号且在同一实例内单调递增、结束后不再复用；④块号等于期望值时接收，期望块号加一、已收字节累加，应答里带回本块号与下一块号；⑤块号小于期望值视为重复块，重复应答但不重复累加字节，计入 duplicate_blocks；⑥单块载荷超过协商的 blksize 报 TFTP_OVERSIZE_BLOCK，不改动块号与字节数；⑦单文件字节数超过 max_file_bytes 报 TFTP_QUOTA_EXCEEDED，本次数据不入账，后续小块仍可补齐；⑧同一客户端的在役传输数有硬顶，超出报 TFTP_TOO_MANY_TRANSFERS，完成或中止后额度立刻释放；⑨完成把状态置 done、中止置 aborted 且重复中止返回 False，已结束的传输再收数据报 TFTP_TRANSFER_CLOSED；快照与实例断开，恢复后块号、已收字节、服务端标识与额度占用一致，非法结构报 TFTP_SNAPSHOT_INVALID 且现网台账不动。

硬约束：不同传输之间不得串账，四路并发各推十块互不影响；同一传输的数据处理必须持有锁，额度与字节计数不能重复累加，额度按在役字节记，完成或中止即归还。stats 固定返回 transfers_started、transfers_completed、transfers_aborted、duplicate_blocks、bytes_accepted 五个键。

另外三条边界要点名：每个传输要用新的临时端口作为服务端传输标识，只接受客户端标识发来的数据包，不能在 69 端口上一路传完；块号涨到 65535 后回绕到 0，回绕判定要按已传字节数而不是块号大小，否则大文件在回绕点会被当成重复块丢掉；尾块必须小于协商的 blksize 才算结束，长度恰为整倍数时要补一个零字节块收尾。

验收：python3 -m pytest -q tests 15 条全过；不得改测试、跳过或按固定输入写死；并发与重启自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 网络与通信安全
- type: Bugfix
- module: tftp_transfer_guard
- typeName: TftpTransferGuard
