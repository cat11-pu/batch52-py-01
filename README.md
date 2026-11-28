# batch52-py-safety-b-15

## 题面

日志转发升级后，数据库那台节点的宕机告警整整一小时没人收到，事后查是限速把 emergency 级别的日志一起吞了；另一头值班也在抱怨，抑制结束后只看到一句限速生效，到底丢了多少条全靠猜。现在要给每个服务单元做速率与抑制管理，落点是 gsb/batch52-py-safety-b-15 的 syslog_burst_guard.py，类 SyslogBurstGuard，负责窗口计数、抑制判定、抑制结束后的丢弃汇总，以及紧急级别的旁路。复盘要求把每一级的去向都记清楚，紧急告警不许再被任何限速分支吞掉。

公开接口：SyslogBurstGuard(*, burst=5, window_seconds=10, suppress_seconds=30)；priority_name(priority)；services()；configure(service, *, burst=None, window_seconds=None)；reload_config(overrides)；admit(service, priority, now)；state(service)；suppression_summary(service)；snapshot()；restore(state)；stats()。放行结果用 Admission(service, priority, admitted, reason, window_start, window_used)，抑制汇总用 SuppressionSummary(service, started_at, ended_at, dropped)，优先级常量为 PRIO_EMERGENCY 到 PRIO_DEBUG 共八级，拒绝时抛 SyslogGuardError(code, detail)。

要修的行为：①抑制期内又来一条 emergency 或 alert 级别的日志，必须立即旁路转发，不能因为处于抑制态就丢弃，抑制计数与丢弃汇总只统计普通级别；②抑制期结束必须补发一条汇总，说明这段时间丢了多少条，条数只统计被丢弃的普通级别，不能只写一句有丢弃；③配置重载后已用额度与抑制状态必须保留，不能借重载把窗口清零绕过限制；④窗口按固定边界对齐，起点是 now 整除窗口长度再乘回去，跨窗口时已用额度与窗口内丢弃数一起清零；⑤窗口内放行 burst 条，超出部分返回 SYSLOG_RATE_LIMITED，放行的记 SYSLOG_ADMITTED；⑥窗口内丢弃条数达到 burst 就进入抑制，抑制到 now 加 suppress_seconds，抑制期内普通级别返回 SYSLOG_SUPPRESSED 并继续计入丢弃；⑦服务名只允许小写字母数字与点、下划线、连字符，长度 1 到 64，否则报 SYSLOG_INVALID_SERVICE，优先级必须是 0 到 7 的整数，否则报 SYSLOG_INVALID_PRIORITY；⑧速率状态按服务名分桶，一个服务被限速不影响邻居，services 返回已建桶的服务名升序元组；⑨configure 只改参数，burst 或窗口长度非正报 SYSLOG_INVALID_CONFIG，构造时 burst、窗口长度、抑制时长同样必须为正；⑩state 返回 service、burst、window_seconds、window_start、used、dropped、dropped_total、suppressed、suppressed_until 九项，未建桶的服务按当前默认参数返回且不建桶；⑪快照是深拷贝，含 version、config、services 与 stats，恢复后窗口起点、已用额度、窗口内丢弃数与抑制截止时刻一致，结构不对抛 SYSLOG_SNAPSHOT_INVALID 且不动现存状态；stats 返回 services、admitted、limited、suppressed_dropped、summaries 五组计数。

硬性约束：抑制、恢复与放行都要留可核对的计数，同一批日志重复送进来时计数只增不重算；状态可快照，恢复后窗口内已用额度与抑制标记必须与中断前一致，重启不重置窗口；窗口长度、burst 与抑制时长是硬顶，调用方反复调用也不能放宽，跨窗口只清零一次。

验收：`python3 -m pytest -q tests` 的 15 条用例全过；测试不许改、不许跳过、不许按固定输入写死；并发投递与重启恢复自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 系统安全
- type: Bugfix
- module: syslog_burst_guard
- typeName: SyslogBurstGuard
