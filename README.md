# batch52-py-safety-a-25

## 题面

边缘网关接入 OPC UA 服务器之后，审计从抓包里发现几条链路的安全策略被协商成 None 还在跑，报文是明文；另有一批会话按理早该到期，通道却一直挂着，客户端重连时反被会话数上限拦住。范围是 gsb/batch52-py-safety-a-25 的 opcua_session_guard.py，类 OpcUaSessionGuard，负责安全通道握手、会话生命周期与请求序号。

公开方法：OpcUaSessionGuard(*, policies=("Basic256Sha256", "Aes256Sha256RsaPss"), trusted_certs=(), revoked_certs=(), max_sessions_per_client=2, session_timeout=60, channel_timeout=300)；expected_signature(client_cert, nonce)，对 client_cert|nonce 求 SHA-256 并返回小写十六进制；cert_status(client_cert)；verify_nonce(client_id, nonce)；open_secure_channel(*, client_id, security_policy, client_cert, nonce, signature, now=0)；close_secure_channel(channel_id)；channel_status(channel_id)；request_seq(channel_id, seq)；open_session(*, channel_id, client_id, session_id, token_expires_at, now=0)；close_session(session_id)；session_state(session_id, now=0)；session_expire(now)；channel_expire(now)；stats()；snapshot()；restore(state)。非法请求抛 OpcUaError(code, detail)。

要修的行为：① 握手先看证书，信任列表之外按 OPCUA_CERT_UNTRUSTED 拒绝，已吊销按 OPCUA_CERT_REVOKED 拒绝，两者都通过才继续；② 安全策略必须在服务端允许列表内，不在列表按 OPCUA_POLICY_UNSUPPORTED 拒绝，协商结果原样记到通道上；③ 客户端把安全策略协商为 None 时，必须直接拒绝并关闭通道，不能只在配置里告警后继续建链，否则审计看着是安全的、链路上却是明文；④ nonce 按客户端一次性使用，重复使用按 OPCUA_NONCE_REPLAY 拒绝；⑤ 签名必须等于 expected_signature 的结果，对不上按 OPCUA_SIGNATURE_INVALID 拒绝；⑥ 通道记录客户端、策略、打开时间与最近请求序号，channel_status 给出 client_id、security_policy、open 与 last_request_seq；⑦ 请求序号单调，重复或回退返回 False 并计 seq_rejected，接受的序号要推进 last_request_seq；⑧ 通道序号接近 2 的 32 次方回绕时按无符号比较，不能当成回退把链路断掉；⑨ 建会话要求通道存在且未关闭，否则按 OPCUA_CHANNEL_UNKNOWN 拒绝；同一客户端活跃会话数不得超过 max_sessions_per_client，超限按 OPCUA_SESSION_LIMIT 拒绝；⑩ 会话状态由令牌有效期决定，未到期是 active，到期后是 inactive，显式关闭或超时释放后是 closed；⑪ 会话超时只释放会话本身，不连带释放通道，通道由客户端显式关闭或自身 channel_timeout 到期释放；⑫ 快照保存通道、会话、nonce 与计数，结构非法按 OPCUA_SNAPSHOT_INVALID 拒绝且不动现有数据。

现场还有两处需要一起看：一是运维把安全策略从强策略换成 None 做兼容测试，换回去时忘了收紧，链路上明文跑了一整天；二是会话到期只清会话不关通道，时间一长通道数越堆越多，重启后这些状态全丢，客户端重连全被上限挡住。这两条都是运营侧实际踩过的坑，实现里要能直接对上，不能靠改配置绕过去。

硬约束：多个客户端连接会并发握手、推进序号与建会话，同一通道的序号比较和同一客户端的会话计数必须原子，不能出现两个线程同时拿到同一个序号或超发会话；快照恢复后通道、会话、nonce 与计数要与源对象一致且不共享可变结构。stats 至少给出 channels_opened、channels_closed、sessions_opened、sessions_closed、sessions_expired、seq_rejected 六项。

验收：python3 -m pytest -q tests 15 条必须全过，不得改测试、不得跳过、不得按固定输入写死；并发与重启场景自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 网络与通信安全
- type: Bugfix
- module: opcua_session_guard
- typeName: OpcUaSessionGuard
