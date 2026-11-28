# batch52-py-safety-a-17

## 题面

递归解析器上线 ECS 隐私策略后，客服与合规同时报障：不少域名的缓存命中率一周内掉到三成，缓存里出现带客户端 /32 网段的条目；某个域改成 opt-out 之后仍在按老键命中；还有客户端自带的 ECS 被原样转发到上游，暴露了办公网出口。三件事分别对应分键、策略切换与入站裁剪三个环节，值班同学希望先把命中率拉回原来水平。范围是 gsb/batch52-py-safety-a-17 的 ecs_privacy_guard.py，类 EcsPrivacyGuard，负责维护每域策略、默认策略、前缀上限与结果缓存。

公开接口：EcsPrivacyGuard(*, default_prefix_v4=24, default_prefix_v6=56, max_cache_entries=1024)；set_default_policy(*, mode="forward", max_prefix_v4=None, max_prefix_v6=None)；set_policy(domain, *, mode, max_prefix_v4=None, max_prefix_v6=None)；remove_policy(domain)；policy_for(domain)；plan_query(domain, client_addr)；cache_key(*, domain, qtype, client_addr, scope_prefix)；cache_store(key, payload, ttl, now=0.0)；cache_get(key, now=0.0)；cache_entries()；invalidate_domain(domain)；purge_expired(now)；stats()；snapshot()；restore(state)。set_policy 与 remove_policy 返回失效条目数，remove_policy 后该域回到默认策略，invalidate_domain 返回删除条目数。拒绝时抛 EcsError(code, detail)。

故障与边界：①默认策略为 forward，按客户端地址截断到策略的 IPv4 或 IPv6 上限，上游 ECS 文本为 ip4:网段 或 ip6:网段，结果里的 family 为 v4 或 v6，避免把客户端完整地址带到上游；②strip 与 opt_out 两种模式都不得向上游携带 ECS，分别计入 stripped 与 opt_out，递归侧不应替客户端决定共享范围；③域名忽略大小写与末尾点，空域名抛 ECS_INVALID_REQUEST；④非法地址或非法 scope 前缀长度抛 ECS_INVALID_REQUEST，且不计入统计，避免坏请求污染计数；⑤缓存键格式为 域名|类型|v4或v6|网段，类型统一大写，同一域名不同记录类型各自成键；⑥上游 scope 为 0 时缓存键使用 shared，所有客户端共享；⑦策略为 strip 或 opt_out 的域强制 shared，客户端地址不参与分键；⑧上游返回的 scope 超过本地 IPv4 或 IPv6 上限时，缓存键必须按本地上限截断后再构造，不能按上游长度分键，否则缓存被切成大量碎片并泄露精细位置；⑨客户端请求自带的 ECS 必须剥离，只按客户端地址与出口策略重建，不能原样转发；⑩策略从携带 ECS 改为 opt_out 时，该域旧缓存条目必须失效，不能继续命中旧键；⑪未知模式、前缀超范围或空域名抛 ECS_INVALID_POLICY，且策略表保持不动；⑫stats 固定返回 queries、forwarded、stripped、opt_out、cache_hits、cache_misses、invalidated、purged 八项，cache_get 取到过期条目时按未命中计并删除，计数用于核对每次查询与缓存读写；快照为 version、default_policy、policies、cache、stats 五键深拷贝，policies、cache、stats 为字典，version 必须为 1，非法结构抛 ECS_SNAPSHOT_INVALID 且原状态不变。

硬约束：缓存条目数受 max_cache_entries 硬顶，超出按最早过期条目淘汰；缓存过期时刻为写入的 now 加 ttl，到达即过期，purge_expired 幂等；快照恢复后策略、缓存与计数一致且不共享结构；并发 plan_query 的计数不得丢失；策略表变更要立刻反映到后续查询；默认策略变更只影响未单独设策略的域。

验收：python3 -m pytest -q tests 15 条必须全过；不得修改测试、跳过或用固定输入写死；边界行为按题面逐条实现，不要依赖固定样本；并发与重启自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 网络与通信安全
- type: Bugfix
- module: ecs_privacy_guard
- typeName: EcsPrivacyGuard
