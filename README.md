# batch52-py-safety-r-05

## 题面

客服和风控这周被同一件事来回折腾：有个云主机地址一夜之间试了上千个账号，每个账号只试两三次，单看某个账号的失败次数永远碰不到告警线，直到第二天有客户投诉异地登录；另一头，一个被误判的运营账号在登录页反复提示已锁定，客服手动放行之后，同样的误封第二天又原样回来；审计复盘还发现，账号锁一到到期就自动解锁，失败记录连同来源被顺手清空，攻击者等锁过期就从零开始，冷却窗口形同虚设。范围是 gsb/batch52-py-safety-r-05 的 credential_spray_guard.py，类 CredentialSprayGuard，负责按来源与账号两个维度统计失败、识别密码喷洒、触发锁定、解锁与留痕，任何一处计数口径不一致，撞库都能从前门走进来。值班同学还发现，同一批失败被网关重试上报后，计数会翻倍，锁定时长乱跳。

公开接口：CredentialSprayGuard(*, window_seconds=600, source_threshold=5, account_threshold=3, lock_seconds=1800, max_events=5000)；record_failure(*, source, account, at)；record_success(*, source, account, at)；normalize_account(account)；is_locked(kind, key, at)；locked_accounts(at)；locked_sources(at)；unlock(kind, key)；rollback_lock(account, *, at, reason)；account_summary(account, at)；source_summary(source, at)；failure_events(*, account=None, source=None)；stats()；snapshot()、restore(state)；其余公开方法见同文件；拒绝抛 SprayGuardError(code, detail)。

故障与边界：①同一来源在窗口内涉及的不同账号数达到 source_threshold 即锁该来源，同一账号在窗口内被不同来源失败达到 account_threshold 即锁该账号，两个维度分开统计、互不顶替，锁定到期时刻取触发阈值那次失败的时间加 lock_seconds；②同一来源轮换账号名的大小写或前后空格时必须按归一后的账号去重计数，归一口径为去首尾空白、转小写、内部连续空白压成一个空格，否则每个变体各自未达阈值，喷洒检测形同虚设；③同一来源对同一账号的重复失败只计一次，不能让重复请求堆出锁定；④窗口按 at 减 window_seconds 到 at 的闭区间滑动，窗口之外的失败不参与计数；⑤锁定期间的新失败不延长锁定，outcome 返回原来的 lock_until；到期后自动解锁，但失败计数保留到冷却窗口结束，不能一到期就把证据清零；⑥成功登录清空该账号在窗口内的失败证据并把清除条数计入 success_clears，但不解除已经生效的锁定；⑦误封回滚只撤销锁定，不抹除已记录的失败证据，回滚未锁定的账号返回 had_lock 为假且不报错，rollbacks 只统计真正撤销的次数，removed_at 为被撤销的 lock_until，未锁定时为 None；⑧手动解锁只对处于锁定态的目标生效，重复解锁返回 False，kind 不是 source 或 account 报 KIND_INVALID；锁定以独立记录保存，解锁与回滚之后不会仅凭历史计数自动重建，直到新的一次失败再次触发；⑨失败事件从 1 连续编号，超过 max_events 淘汰最旧，failure_events 按 seq 升序返回，每条含 seq、source、account、at，返回的 outcome 与事件都保留上报时的原始来源和账号写法；⑩来源或账号为空或全空白、时间戳不是整数或为负，一律报 INPUT_INVALID 且不落库；⑪account_summary 返回 account、distinct_sources、failures、locked_until，source_summary 返回 source、distinct_accounts、failures、locked_until，stats 返回 failures、successes、source_locks、account_locks、success_clears、rollbacks 六个计数；⑫快照固定含 schema、events、locks、counters、stats 五个键，必须是可 JSON 序列化的深拷贝，结构不合法报 SNAPSHOT_INVALID 且原状态不变。

硬约束：上报、判定、加锁与统计在同一把锁内完成，同一来源的并发失败只能产生一次锁定，source_locks 与 account_locks 不得重号；同一来源同一账号的重复失败按去重维度只算一次，但事件序号照常前进；事件表与计数受 max_events 硬顶，长跑进程的内存不随失败总量增长；快照恢复后事件、锁定与计数都要在，且不与实例共享结构，恢复失败的半份数据一律丢弃。

验收：python3 -m pytest -q tests 15 条必须全过；不得改测试、跳过、按固定输入写死；并发与重启自行验证；只做本地实现，不引入外部依赖。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 漏洞检测与攻防
- type: Bugfix
- module: credential_spray_guard
- typeName: CredentialSprayGuard
