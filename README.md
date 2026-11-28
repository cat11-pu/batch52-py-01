# batch52-py-safety-a-14

## 题面

钱包登录上线后安全团队复现了一条重放链：在 3000 端口签发的登录消息被拿到同一台机器的 4000 端口重新提交，服务照单全收；另一个案例里，一条已经用过的消息被原样再投一遍，签名校验依然通过，两个浏览器同时拿到了会话。范围是 gsb/batch52-py-safety-a-14 的 siwe_message_guard.py，类 SiweMessageGuard，按 EIP-4361 逐行解析登录消息，校验来源、nonce 与签名后建立会话。

公开接口：SiweMessageGuard(*, domain, uri, chain_ids=(1,), version="1", nonce_ttl=300, clock_skew=60, max_failures=5, failure_window=60, verifier=None)；issue_nonce(address, *, now)；nonce_state(nonce, *, now)；parse_message(text)；format_challenge(address, *, now, statement=None, expiration_seconds=300)；verify(text, *, origin, signature, now)；revoke_session(session_id)；sessions_for(address)；prune(*, now)；snapshot()；restore(state)；stats()。时间参数是整数 epoch 秒；消息内的时间字段用 UTC 的 ISO 8601 字符串并以 Z 结尾。签名恢复由构造时注入的 verifier(message, signature) 完成，返回恢复出的地址或 None。拒绝统一抛 SiweError(code, detail)，错误码取 SIWE_PARSE_ERROR、SIWE_DOMAIN_MISMATCH、SIWE_ORIGIN_MISMATCH、SIWE_VERSION_UNSUPPORTED、SIWE_CHAIN_UNSUPPORTED、SIWE_URI_INVALID、SIWE_ISSUED_IN_FUTURE、SIWE_EXPIRED、SIWE_NOT_YET_VALID、SIWE_NONCE_UNKNOWN、SIWE_NONCE_EXPIRED、SIWE_NONCE_CONSUMED、SIWE_SIGNATURE_INVALID、SIWE_SIGNATURE_MISMATCH、SIWE_SESSION_CONFLICT、SIWE_RATE_LIMITED。解析结果字段为 domain、address、statement、uri、version、chain_id、nonce、issued_at、expiration_time、not_before、request_id、resources；会话字段为 session_id（以 sess- 开头）、address、domain、chain_id、nonce、issued_at、created_at。stats 返回 issued、verified、failed、rate_limited、revoked。

消息格式：首行为 `<domain> wants you to sign in with your Ethereum account:`，第二行为 0x 加 40 位十六进制的地址，随后一个空行；可选声明段若干行后再一个空行；之后是 URI、Version、Chain ID、Nonce、Issued At 五条必填行，以及可选的 Expiration Time、Not Before、Request ID；再往后可选 Resources: 段，每行以 `- ` 开头。Chain ID 解析为整数，Resources 解析为字符串元组。键名不认识、必填行缺失、地址格式不符都按解析失败拒绝。

要修的行为：① 解析之后先做限速判定，再依次校验 domain、origin、version、chain-id、uri、签发时间、到期时间、生效时间、nonce、签名、会话冲突，前一步拒绝后不再看后面的值；② domain 与构造时的站点完全一致，比较必须带上端口；③ origin 必须等于站点来源，Version 只接受 1，Chain ID 必须在允许列表内；④ URI 必须是 https 且主机名与 domain 一致，路径不限；⑤ Issued At 晚于当前时间加偏移判签发时间在未来，Expiration Time 不晚于当前时间即判过期，Not Before 晚于当前时间加偏移判尚未生效；⑥ nonce 必须由本模块为该地址签发，过期或不属于该地址按 nonce 无效拒绝，nonce_state 如实返回 active、consumed、expired、unknown；⑦ 签名恢复出的地址必须与消息内地址一致，比较前统一归一到小写，大小写混合的校验和地址与全小写恢复地址必须视为同一地址，恢复失败与地址不一致使用不同原因码；⑧ 同一地址同一时刻只保留一个有效会话，已有会话时再次登录按会话冲突拒绝，撤销后可以重新登录，sessions_for 返回会话元组，revoke_session 返回是否真的撤销了会话；⑨ 同一地址与来源在 failure_window 秒内失败达到 max_failures 次后按限速拒绝，窗口从第一次失败起算，成功登录清零；⑩ nonce 一旦消费，即使签名有效也必须拒绝；⑪ 快照要还原已签发 nonce、会话与计数，恢复后未消费的 nonce 仍可用、已撤销的会话不得复活；⑫ nonce_ttl、clock_skew、max_failures、failure_window 必须为正数，chain_ids 不得为空。

硬约束：同一 nonce 并发提交只能有一次成功，其余拿到已消费的原因码；同一地址两个不同 nonce 并发登录时只能建立一个会话，判定、消费与建会话在同一把锁内完成；nonce 表按存活期裁剪，失败计数按窗口清理，内存不随登录次数无界增长。

验收：python3 -m pytest -q tests 15 条必须全过；不得改测试、跳过或按固定输入写死；并发与重启场景自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 身份认证
- type: Bugfix
- module: siwe_message_guard
- typeName: SiweMessageGuard
