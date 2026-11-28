# batch52-py-safety-c-30

## 题面

一次虚拟机快照回滚之后，审计库里出现了比前一条早九十秒的时间戳，取证同事排不出先后，整条证据链被打回；同一周另一台机器上，运维的手工对时脚本把时钟往前拨了五分钟，证书校验把已经过期的证书判成有效，签发的令牌窗口也全乱了。范围是 gsb/batch52-py-safety-c-30 的 clock_step_guard.py，类 ClockStepGuard 负责维护墙钟与单调时钟的双读数基线，识别手动改时、网络校时步进与快照恢复，判定时间还能不能继续用于审计排序与证书有效期判断，异常一律抛 ClockError(code, detail)。

公开接口：ClockStepGuard(*, clock=None, max_step_seconds=5.0)；read_clock()；check_step(prev, cur)；reanchor(source)；audit_stamp()；cert_valid(not_before, not_after)；trusted()；baseline()；sources()；snapshot()；restore(state)；stats()。clock 是返回 wall、monotonic、boot_id 三项的读数函数，读数在外部按需变化，sources() 返回 manual、ntp、snapshot 三种重锚来源。

要修的地方：①read_clock 调用注入的读数函数并返回副本，没有时钟源报 CLOCK_SOURCE_MISSING，读数缺项或类型不对报 CLOCK_READING_INVALID；首次读数即为基线；②check_step 同时比较墙钟差与单调时钟差，返回 accepted、reason、wall_delta、monotonic_delta 四项，reason 取 ok、step、rollback、snapshot；③两路差值相差超过 max_step_seconds 判 step 拒绝，单调时钟倒退判 rollback 拒绝，被拒绝时基线不前进、受信状态转为未受信；④允许的正常校时量很小（默认五秒），超过即拒绝并触发重锚；把阈值放到三百秒会让手动回拨九十秒被当成正常校时放行，审计里随即写进一条更早的时间戳；⑤启动标识变化说明发生过快照恢复：墙钟与单调时钟可能同时回退，只比墙钟差会把它当成正常休眠，必须结合启动标识判 snapshot 拒绝；⑥reanchor 只接受 sources() 里列出的三种来源，其它报 CLOCK_SOURCE_INVALID，重锚后基线取当前读数、重新受信、段号加一，段号从 1 起算，返回新段号；⑦audit_stamp 在受信状态返回 wall、segment、seq 三项，seq 从 1 起逐次加一，未受信时报 CLOCK_NOT_TRUSTED；⑧重锚之后旧审计时间戳不能与新时间戳混排，写入重锚标记把序列分段，段号必须能区分重锚前后；⑨cert_valid 只用受信时间判定，区间端点含在内，未受信报 CLOCK_NOT_TRUSTED，区间颠倒报 CLOCK_RANGE_INVALID；⑩trusted 反映当前能否继续用于排序与证书判断，一次拒绝后转为未受信，直到 reanchor；⑪snapshot() 含 baseline、trusted、segment、seq、stats 五项，stats 里是 accepted、rejected、reanchors、stamps 四个计数，restore(state) 结构不符报 CLOCK_SNAPSHOT_INVALID 且原状态不变；⑫恢复后的基线不得早于恢复前已确认的基线，段号与序号只增不减，违反报 CLOCK_BASELINE_REGRESSION。

硬约束：读时钟、判定步进、重锚会从审计写入与定时校时两路并发调用，共用同一把 threading.Lock，基线与序号不得出现半更新；允许步进量是硬阈值；重启后按快照恢复，基线、受信状态与计数都在且不倒退。取证链一旦断掉，事故复盘和对外说明都失去依据，值班同事现在只能人工比对日志时间，效率很低。

验收：`python3 -m pytest -q tests` 的 15 条用例必须全过；不得改测试、跳过或按固定输入写死；并发与重启场景自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 系统安全
- type: Bugfix
- module: clock_step_guard
- typeName: ClockStepGuard
- file: clock_step_guard.py
