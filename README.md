# batch52-py-safety-b-01

## 题面

互联网关这周出了两起说不清的单子：一起是 A 域的用户收到了显示为 C 域发来的在线状态，另一起是两个只完成了单向拨号回拨的流，从第三分钟起就开始往对端投递 message，按流 ID 对账怎么也对不上；值班同事把流删掉重开一次又恢复正常，复现不了，只能先怀疑是流表串了。请在 gsb/batch52-py-safety-b-01 的 xmpp_dialback_guard.py 里补全 XmppDialbackGuard，把本端域与各对端域之间的流协商、拨号键校验和节投递授权做完整。

公开接口：XmppDialbackGuard(*, local_domain, stream_secret="", max_streams_per_peer=4, clock=None)；register_domain_key(domain, key)；expected_key(from_domain, to_domain, stream_id)；open_stream(stream_id, from_domain, to_domain, now)；verify_dialback(stream_id, from_domain, to_domain, key, now)；accept_stanza(stream_id, remote_domain, stanza, now)；record_bytes(stream_id, remote_domain, count)；close_stream(stream_id, remote_domain)；stream_state(stream_id, remote_domain)；streams_for(remote_domain)；snapshot()、restore(state)、stats()。拒绝一律抛 DialbackError(code, detail)，detail 里带缺口信息。

要修的地方：①流头的接收域必须是本端域，否则 XM_DOMAIN_MISMATCH，流 ID 为空白串报 XM_REQUEST_INVALID，两种情况都不落台账；②同一对端同一流 ID 只能开一次，重复报 XM_STREAM_DUPLICATE，不同对端可以用同一个流 ID 且各自独立记账；③拨号键用 HMAC-SHA256 计算，密钥取发起域登记的密钥，报文串按接收域、发起域、流 ID 顺序用换行连接，输出 64 位小写十六进制，发起域没登记密钥报 XM_UNKNOWN_DOMAIN；④键比对用恒时间比较，不匹配只累加 bad_keys，流状态停在 opening，返回结果里带原因且不授权投递；⑤同一对端的在役流数封顶，超出报 XM_STREAM_LIMIT，已关闭的流不占额度，流不存在报 XM_STREAM_UNKNOWN；⑥节只认 message、iq、presence 三种，其它类型报 XM_STANZA_INVALID，被接受的节按流累计条数；⑦字节计数只收正整数，累计值跟着流走，不同对端同 ID 的流互不影响；⑧关闭流幂等，第二次返回 False 且不重复计数，关闭后该流不再出现在对端流表里；⑨快照与实例完全断开，改快照不影响现网，恢复非法结构报 XM_SNAPSHOT_INVALID 且现网数据一条不动。

硬约束：同一对端的流表在开流、校验、记字节、关流时都要持锁，八路并发开流加校验不能丢计数；快照恢复后，未完成校验的流、已收字节数与已授权状态必须与中断前一致。stats 固定返回 streams_opened、streams_closed、verified、bad_keys、stanzas_accepted、bytes_in 六个键。

另外三条边界要点名：拨号键必须由发起域密钥对接收域、发起域与流 ID 三元组算出，三元组任一变化都要重算，只绑流 ID 会让同一把键换域后继续有效；拨号结果里声明的 from 与 to 只要与流头的发起域、接收域不一致就必须整条拒绝并断开，不能因为键能解出就放行；双向校验完成之前收到的 message、iq、presence 一律拒绝，不许先缓存再补投，否则等于给未授权域开了投递通道。

验收：python3 -m pytest -q tests 15 条全过；不得改测试、跳过或按固定输入写死；并发与重启自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 网络与通信安全
- type: Bugfix
- module: xmpp_dialback_guard
- typeName: XmppDialbackGuard
