# batch52-py-safety-a-27

## 题面

推送网关这周连吃投诉：断线重连后消息从中间接上，界面少一截；令牌过期连接还挂着；一个人开第五页时新旧连接互抢事件。推送通道是租户数据的主干，断点续传只要静默丢一批事件，客户端的会话状态就会和后端长期分叉，越权可见与审计缺口都跟着出现；令牌过期不封口，等于把长连接留成绕过认证的旁路；同一账号的连接数不设上限，还会被拿来做资源耗尽。落点 gsb/batch52-py-safety-a-27 的 sse_stream_guard.py，类 SseStreamGuard，要求把序号、补发边界与令牌生命周期一起收口。

公开接口：SseStreamGuard(*, buffer_limit=1024, max_streams_per_account=4)；subscribe(sid, account, channel, token_expires_at, now)；poll(sid, now)、resume(sid, last_id, now)；close(sid)、snapshot()、restore(state)、stats。拒绝抛 SseStreamError(code, detail)。

故障与边界：①publish 按频道从 1 起递增发号并返回，序号是补发与去重的唯一凭据，不能拿时间戳代替，一旦回退客户端就会把已确认的事件当成新事件再处理一遍；②subscribe 回 sid、account、channel、next_seq=最新加一、重号 SSE_EXISTS，重号订阅会把两条连接的事件流搅在一起；③同账号流数达上限抛 SSE_LIMIT，上限是防止单账号占满网关连接池的硬边界，按账号独立计算，别的账号不能受牵连；④resume 按序号升序补发 last_id 之后事件，等于最新为空、gap 为 False，顺序错乱会让客户端把旧状态盖在新状态上；⑤last_id 非法或大于最新抛 SSE_LAST_ID，早于缓冲下界则补 gap 事件要求全量刷新，不得静默续上，否则客户端会带着缺口继续跑；⑥缓冲超 buffer_limit 淘汰最旧，oldest_seq 前移、latest_seq 不变，buffered 为保留数，缓冲是内存硬顶，不能让慢连接把网关拖垮，淘汰顺序必须严格按序号；⑦poll 从游标取事件并前移，取空回空列表，游标必须按连接隔离，取空时不要制造空事件；⑧close 幂等，关闭后 poll 抛 SSE_CLOSED、active 为 False，退订之后不得再收到任何事件，关闭原因要留痕便于审计；⑨令牌过期先交付已到事件再断，原因写 auth_expired，refresh_token 可续期，token_state 有效期内回 active，断开原因要让客户端分得清认证到期与网络故障，否则会拿着旧令牌反复重试；⑩多流各持游标，关一个不影响另一个，未知 sid 抛 SSE_UNKNOWN。

硬约束：并发发布与多流读取时序号不得重复或回退；stats 返回 published、delivered、resumed、closed；snapshot 为 version、channels、streams、stats 深拷贝，恢复后缓冲与游标都在，restore 版本非 1 或结构不全抛 SSE_SNAPSHOT；缓冲与流数硬顶，超限时拒绝新连接而不是丢弃已有连接。序号回退等于给重放攻击开窗，游标串流等于越权投递，两者都要在同一把锁内判定；快照要支撑重启续传，已投递事件不得在恢复后被重发，否则客户端会看到重复通知。

验收：python3 -m pytest -q tests 15 条全过，不改测试、不跳过、不写死；并发与断线重连自验；只做本地。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 网络与通信安全
- type: Bugfix
- module: sse_stream_guard
- typeName: SseStreamGuard
