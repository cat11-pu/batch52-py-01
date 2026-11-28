# batch52-py-safety-b-02

## 题面

接入网关升级后，一批宽带用户报障：拨号界面显示连接成功，但网页一个都打不开，会话表里查不到他们的会话；运维重启一次网关，已经建立的隧道全部回到未建立，用户不得不重新拨号，客服一天接到四十多张单子；抓包看对端一直在重传同一条控制消息，本端却记成已经收下，序号窗口越走越偏。请在 gsb/batch52-py-safety-b-02 的 l2tp_tunnel_guard.py 里补全 L2tpTunnelGuard，把控制连接、会话与序号窗口的状态机做完整。

公开接口：L2tpTunnelGuard(*, endpoint_id="lns", shared_secret=None, max_tunnels=8, max_sessions_per_tunnel=4)；begin_tunnel(tunnel_id, peer_tunnel_id, peer_host, now)；accept_control(tunnel_id, msg_type, ns, nr, avps, hidden_avps, now)；required_avps(msg_type)；hide_avp(plaintext, vector_hex) 与 restore_hidden(ciphertext_hex)；allocate_tunnel_id()、allocate_session_id(tunnel_id)；open_session(tunnel_id, session_id, call_serial)、close_session(tunnel_id, session_id)；stop_tunnel(tunnel_id, result_code)；tunnel_state(tunnel_id)、sessions_for(tunnel_id)；snapshot()、restore(state)、stats()。拒绝一律抛 L2tpError(code, detail)。

必需 AVP：SCCRQ 与 SCCRP 要 Message Type、Host Name、Assigned Tunnel ID；ICRQ 要 Message Type、Assigned Session ID、Call Serial Number；ICRP 要 Message Type、Assigned Session ID；SCCCN、ICCN、HELLO 只要 Message Type；StopCCN 还要 Result Code。缺项报 L2TP_MISSING_AVP 并在 detail 里列出缺的名字，AVP 值长度超过 255 的直接判非法。

要修的地方：①未知消息类型报 L2TP_BAD_MESSAGE_TYPE，隧道不存在报 L2TP_TUNNEL_UNKNOWN；②隧道 ID 为 0 或负数报 L2TP_INVALID_ID，同一端点内重复报 L2TP_TUNNEL_EXISTS；③按 Ns 顺序接收，接收成功把期望 Ns 加一并让应答 Nr 等于新 Ns，应答里带回隧道 ID、消息类型与原 Ns，对端已收的 nr 只作记录不参与应答；④SCCCN 把隧道推到 established，HELLO 不改变状态只推进序号；⑤ICRQ 只能在 established 之后处理，否则 L2TP_TUNNEL_NOT_OPEN，隧道在未建立前不许出现会话，也不许先占掉会话额度；⑥会话 ID 归属单一隧道，重复报 L2TP_SESSION_EXISTS，关闭幂等且第二次返回 False；⑦ID 从空闲池里取最小可用值，关闭后立刻可以复用，被占用的值不会分配给第二条隧道；⑧隐藏 AVP 以共享密钥加随机向量异或还原，往返一致、向量不同则密文不同，计数单独统计；⑨快照与实例断开，恢复非法结构报 L2TP_SNAPSHOT_INVALID 且现网数据不动。

硬约束：同一条隧道的控制消息必须串行处理，不同隧道可并行，四路并发各推六条消息不能串号，任何一条隧道的序号推进都不能影响另一条的应答内容；快照恢复后未完成隧道的期望 Ns、在途会话与 ID 池占用必须与中断前一致，恢复后能从断点继续收消息。stats 固定返回 tunnels_opened、tunnels_closed、control_accepted、control_dropped、sessions_opened、sessions_closed、hidden_restored。

另外三条边界要点名：期望 Ns 为 5 时收到 Ns 为 6 的消息（中间丢了一条 SCCCN），必须丢弃该消息、期望 Ns 保持 5 并告诉对端缺口，不能接收后把期望值推到 7；隐藏 AVP 必须先用共享密钥还原再做类型与长度校验，没配共享密钥时收到隐藏 AVP 要整条拒绝；隧道 ID 与会话 ID 用尽后要拒绝新建而不是复用仍在使用的 ID，StopCCN 要连带清掉该隧道下的全部会话。

验收：python3 -m pytest -q tests 15 条全过；不得改测试、跳过或按固定输入写死；并发与重启自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 网络与通信安全
- type: Bugfix
- module: l2tp_tunnel_guard
- typeName: L2tpTunnelGuard
