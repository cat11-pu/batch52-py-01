# batch52-py-safety-c-26

## 题面

交易前置机的宿主机这周被安全巡检判成高风险：运维坚称去年就切到了完整性保护，可检查脚本照样能打开 kexec 与 /dev/mem；另一台同型号机器重启后级别比重启前低了一档，值班记录里只写着改过启动参数。范围是 gsb/batch52-py-safety-c-26 的 lockdown_mode_guard.py，类 LockdownModeGuard 负责维护内核锁定级别、按级别裁决敏感特性放行，并把每次裁决留进审计，异常一律抛 LockdownError(code, detail)。

公开接口：LockdownModeGuard(*, max_audit_entries=64)；set_level(level, reason)；level()；feature_allowed(feature)；features_for(level)；reconcile(boot_param, config)；conflicts()；audit_log()；snapshot()；restore(state)；stats()；模块级 rank_of(level)。模块常量 LEVEL_NONE、LEVEL_INTEGRITY、LEVEL_CONFIDENTIALITY 与特性名元组 FEATURES 保持现有取值。

要修的地方：①初始级别为 none，none 下 FEATURES 里每个特性都放行，features_for(level) 返回该级别放行特性名的升序元组，级别非法报 LOCKDOWN_LEVEL_INVALID；②rank_of 返回 none 为 0、integrity 为 1、confidentiality 为 2，未知取值报 LOCKDOWN_LEVEL_INVALID；③set_level 只允许单向升档，成功返回新级别并追加一条 set_level 审计，条目里带 from、to、reason；④同级别重复设置按幂等处理，返回当前级别，不重复追加审计也不增加计数；⑤降级请求必须拒绝，报 LOCKDOWN_DOWNGRADE_REFUSED，当前级别与可放行特性一概不变，并留一条拒绝审计，按目标级别直接赋值会把机密性保护静默削掉；⑥set_level 的级别不在三档内报 LOCKDOWN_LEVEL_INVALID，reason 不是非空字符串（空串、全空白、None）报 LOCKDOWN_REASON_REQUIRED；⑦完整性档下 kexec、hibernate、dev_mem、ioport 一律拒绝，module_load 与 vfs_read 继续放行；⑧机密性档在完整性基础上再收紧调试与追踪类，debugfs、perf_event、tracefs、kprobe 这类接口必须一并拒绝，只按完整性那一层表放行会让追踪接口在最高档仍然可用；⑨feature_allowed 遇到 FEATURES 之外的名字报 LOCKDOWN_FEATURE_UNKNOWN，级别不为 none 时每次拒绝都要追加一条 deny 审计并计入 stats()["denials"]；⑩reconcile 接受启动参数与配置两侧取值，None、空串、全空白都视为缺省，两侧都缺省报 LOCKDOWN_LEVEL_INVALID，给出的取值非法同样报错且不改动当前级别与冲突记录，只有一侧给出时按该侧设定级别；⑪启动参数与配置文件不一致时必须取更严的一档，并把两侧取值记进 conflicts()，以后加载者为准会让重启后的保护级别被压低；⑫审计按发生顺序追加，超过 max_audit_entries 时淘汰最旧，audit_log() 返回副本；snapshot() 含 level、audit、conflicts、stats 四项，stats 里是 escalations、denials、conflicts 三个计数，restore(state) 结构或取值不符报 LOCKDOWN_SNAPSHOT_INVALID 且原状态不变，恢复后的级别不得低于恢复前的当前级别，重启不许把保护级别倒退一档。

这几种情况在现网都出现过：级别被静默压下去之后，内存与调试接口重新可读，敏感进程的页表和密钥都可能被取走，审计里却查不到是谁改的；重启后级别掉档那次，值班同事只能从告警时间反推，没有任何一条记录能对上。

硬约束：set_level、feature_allowed、reconcile 会从配置守护与请求处理两路并发调用，必须共用同一把 threading.Lock，级别、审计与计数不得出现半更新；审计条数是硬顶；重启后按快照恢复，级别、审计、冲突都在且不回退。

验收：`python3 -m pytest -q tests` 的 15 条用例必须全过；不得改测试、跳过或按固定输入写死；并发与重启场景自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 系统安全
- type: Bugfix
- module: lockdown_mode_guard
- typeName: LockdownModeGuard
- file: lockdown_mode_guard.py
