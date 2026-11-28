# batch52-py-safety-b-25

## 题面

值班组这周连着两起提权事故：一起是安全策略刚重载、某个运维的提权被收回，对方在旧 tty 上的票据还没过期，继续免密提权了将近五分钟；另一起是口令连续输错已经把某个 tty 锁住，换到同一用户的另一个 tty 上照样能用旧票据提权；还有一台机器换过主机名，旧票据在新主机标识下继续被认。范围是 gsb/batch52-py-safety-b-25 的 sudo_timestamp_guard.py，类 SudoTimestampGuard，负责票据签发与核验、策略版本推进、失败计数与冷却、显式清除与快照恢复。

公开接口：SudoTimestampGuard(*, ttl=300, max_failures=3, cooldown=60, clock=None)；issue_ticket(user, *, key, host, ttl=None, now=None)；check_ticket(user, key, *, host, now=None)；clear_key(user, key)；clear_user(user)；bump_policy_version()；policy_version()；record_failure(user, key, *, host, now=None)；failure_state(user, key)；reset_failures(user, key)；tickets(user)；snapshot()；restore(state)；stats()。票据用 Ticket(user, key, host, policy_version, issued_at, expires_at) 表示，核验结果用 TicketVerdict(status, ticket, remaining)，失败记录用 FailureState(user, key, count, locked_until)；拒绝时抛 SudoTimestampError(code, detail)。

要修的行为：①issue_ticket 要求 user 只含字母数字与 . _ -、长度 1 到 64，key 必须是 tty: 或 ppid: 前缀加 1 到 64 个非空白字符，host 与 user 同一套字符规则，ttl 缺省取构造参数且必须是正整数，依次报 SUDO_USER_INVALID、SUDO_KEY_INVALID、SUDO_HOST_INVALID、SUDO_TTL_INVALID；②票据记录签发时的 policy_version，策略版本从 1 起，bump_policy_version 每次加一并返回新值，新签票据一律带当前版本；③check_ticket 的判定顺序固定：没有票据返回 NO_TICKET、remaining 为 0；now 大于等于 expires_at 返回 EXPIRED 并删除票据、expired 加一；host 与签发时不一致返回 HOST_MISMATCH 并删除票据；处于失败冷却返回 COOLDOWN；票据签发时的策略版本与当前版本不一致返回 POLICY_CHANGED 并删除票据；以上都不命中才返回 VALID，remaining 为剩余秒数；④策略版本一变，旧票据即使没超时也必须作废并要求重新认证，不能只按用户加 tty 命中就放行，否则刚收回的授权会在票据剩余有效期内继续生效；⑤record_failure 按用户加 key 把失败计数加一并封顶在 max_failures，达到上限时把 locked_until 置为 now 加 cooldown；已经处于冷却时继续失败不延长冷却，计数也不再增长；⑥冷却期内即使票据有效、口令正确也必须拒绝，冷却结束后计数清零；⑦失败记录与票据都按用户加 key 分开，同一用户两个 tty 的记录互相独立，不能因为一条记录存在就给另一个 key 放行；⑧clear_key 删除一条票据返回布尔，clear_user 删除该用户全部票据返回删除条数，重复清除返回假或零；⑨failure_state 返回计数与 locked_until（未锁定为 None），reset_failures 把两者清零；⑩tickets 按 key 字典序返回该用户全部票据；⑪snapshot 是 dict 深拷贝，含 version、policy_version、tickets、failures 与 stats，tickets 与 failures 都按用户再按 key 嵌套；恢复保留绝对到期时间，剩余有效期按剩余量计算，缺字段、类型不对、策略版本小于 1、host 为空、expires_at 不大于 issued_at、计数为负都报 SUDO_SNAPSHOT_INVALID 且不动现存状态；⑫stats 返回 tickets、issued、checked、expired、failures、restores 六项，tickets 是当前票据数，checked 只统计核验成功的次数，restores 统计成功恢复次数。

硬性约束：签发、核验、失败计数、清除与快照持同一把锁，并发核验不能读到半签发的票据，也不能出现已删票据被重新命中；快照恢复后票据、失败记录、策略版本与计数必须一致，恢复出来的票据仍按绝对到期时间判定；重复清除与重复重置是幂等的；冷却时长与票据有效期是硬边界，不能用四舍五入或默认值放宽。

验收：`python3 -m pytest -q tests` 15 条用例全过；测试不许改、不许跳过、不许按固定输入写死；并发与重启自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 系统安全
- type: Bugfix
- module: sudo_timestamp_guard
- typeName: SudoTimestampGuard
