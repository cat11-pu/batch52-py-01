# batch52-py-game-a-08

## 题面

未成年人保护版本上线后，家长投诉集中在两件事：一是明明设了二十二点到次日八点的宵禁，孩子凌晨一点还在打副本，后台日志显示登录被放行；二是孩子在副本里被踢下线，客服解释“到了时长”，家长说刚进副本不到十分钟，按规则应该能打完这一局。夜班运维还发现维护窗口里的在线时长照样被计进当日预算，玩家第二天一上线就被限。范围是 gsb/batch52-py-game-a-08 的 playtime_curfew_guard.py，类 PlaytimeCurfewGuard，负责每日额度、宵禁准入、副本宽限与状态快照。

公开接口：PlaytimeCurfewGuard(*, daily_budget_seconds=3600, curfew_start="22:00", curfew_end="08:00", tz_offset_minutes=480, grace_seconds=600, max_accounts=10000)；day_key(now)；heartbeat(account_id, character_id, seconds, event_id, now)；daily_remaining(account_id, now)；in_curfew(now)；admit(account_id, now)；begin_session(account_id, character_id, instance_id, now)；end_session(session_id, now)；session_allowed(session_id, now)；account_status(account_id, now)；register_maintenance(start, end)；maintenance_windows()；snapshot、restore、stats。时间参数是带偏移的 ISO 字符串，按 tz_offset_minutes 折算成本地时间。凡是拒绝或非法输入一律抛 PlaytimeError(code, detail)，它继承 ValueError。

要修的地方：①在线秒数按账号累计，同一账号下所有角色共享一份预算；②心跳的秒数必须是正整数，布尔、字符串、零和负数都算非法输入；③同一 event_id 在同一账号下只计一次，重复上报只加重复计数不加时长；④本地日期变化时当日累计归零，额度随重置恢复；⑤admit 先判宵禁再判额度，宵禁命中时 reason 记 curfew，额度耗尽记 budget_exhausted，通过记 ok；⑥宵禁窗口是左闭右开区间，起点时刻算在窗口内，终点时刻不算；⑦已达额度的账号不允许开新对局，但已经开出的对局允许打完，end_session 返回超出额度的秒数且不抛错，超出部分等于会话时长减去 budget_at_start，最低为 0；⑧begin_session 内部先走一次 admit，被拒时抛 PLAYTIME_DENIED，detail 带拒绝原因，budget_at_start 记录开局时剩余额度；⑨重复 end_session 返回同一份超出秒数，不得二次累计；⑩register_maintenance 合并重叠的维护区间并返回合并后的窗口数，起点不早于终点算非法；⑪maintenance_windows 按开始时间升序返回二元组；⑫快照键固定为 version、accounts、sessions、maintenance、stats 五个，恢复非法结构抛 PLAYTIME_SNAPSHOT_INVALID 且不动现存数据。

硬约束：心跳、准入、会话共用一把锁，十六个线程并发上报同一账号的心跳必须一条不少地累加；快照深拷贝，恢复后当日累计、会话、维护窗口与六个计数都要与中断前一致；同一 event_id 的重复上报保持幂等；账号表有硬顶。stats 固定返回 heartbeats、seconds_counted、duplicate_events、admitted、denied_curfew、denied_budget 六个键，不多不少，其中 heartbeats 只计成功计入的心跳，duplicate_events 单独计重复事件。

还有三处容易做偏的边界单独点名：宵禁配成 22:00 到次日 08:00、玩家 23:30 登录时必须识别为跨零点窗口并拦下，写成 start <= now <= end 的单区间判断会把 23:30 漏掉，等于给未成年开了通宵通道；副本宽限要从当日额度真正耗尽的那一刻起算，不能从进入副本的时刻起算，否则宽限在开局就被提前吃掉；维护停机要按实际停机的起止区间扣除，按整点窗口估算会把玩家的在线时长多算。

验收：`python3 -m pytest -q tests` 的 15 条用例全过；不得改测试、跳过或按固定输入写死；并发与重启恢复自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 游戏、图形与多媒体
- sub: 游戏开发
- type: Bugfix
- module: playtime_curfew_guard
- typeName: PlaytimeCurfewGuard
