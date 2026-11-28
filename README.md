# batch52-py-safety-b-26

## 题面
值班这周被系统请求键坑两次：有人在维护窗口按了强制崩溃的组合键，节点直接 panic、未落盘数据全丢；另一段时间连续两次重挂载把服务卡住，事后查不到谁触发。系统请求键是旁路运维的最后手段，权限边界必须收紧到字符一级：谁在什么时间、用什么工单、触发了哪一类动作、结果是放行还是拒绝，都要能还原。低权限进程一旦拿到触发入口，任何一处判断放松都会直接变成整机不可用，安全上只能按失败关闭处理。相关代码在 gsb/batch52-py-safety-b-26 的 sysrq_trigger_guard.py，主类 SysrqTriggerGuard，负责触发字符归类、逐类启用位与限频、工单校验和审计。

公开接口：SysrqTriggerGuard(*, clock=None, audit_sink=None)；set_emergency_enabled(enabled, subject)；configure_category(category, enabled, min_interval=0.0, require_ticket=None, subject)；category_of(char)；trigger(char, subject, ticket=None, now=None)；rate_status(category)；audit_records(limit=None)；其余公开方法见同文件。参数或字符不合法抛 SysrqError(code)，拒绝结果见返回码。

故障与边界：①字符映射：s 同步、u 重挂载、e/i 终止、c 与 m/t/w/l 转储、b/o 重启，未知字母报未知字符，空串或多字符报非法；②总开关关闭时任何触发都拒绝，优先于逐类启用位；③逐类位关闭时拒绝，优先于工单与限频；④非紧急类必须带非空工单号，终止与重启不需要；⑤限频按类别各自计时，未到点拒绝且不推进下一次允许时间；⑥每次尝试都落审计，含序号、主体、字符、类别、结果与时间；⑦审计写失败时拒绝触发，动作未执行、台账不留记录；⑧快照深拷贝，恢复后启用位、限频水位、审计与计数一致；⑨恢复非法结构整份拒绝，现场不变；⑩并发触发同一类别只能有一个成功，审计序号连续。

这些边界对应的是真实的误放行路径：字符分类错一次就会绕过工单，总开关被当成逐类开关就会让被禁用的转储动作落地，限频窗口算错就会在故障窗口里被反复触发，审计缺失则事后无法追责。工单号是变更凭证，空串与纯空白都按缺失处理；审计写入通道不可用时宁可拒绝，也不能留下无法追溯的动作。

硬约束：判定、限频水位推进与审计追加在同一把锁内完成。字符 c 属于转储类，总开关打开但转储类被禁用时必须按最具体类别裁决并拒绝，不能因为终止或重启类还开着就放行，否则一次误触发就让节点崩溃。并发路径上不能出现两个线程同时读到过期的限频水位，也不能出现审计序号重复或断号；恢复快照时若结构非法要整份拒绝，避免有人用篡改过的快照把已禁用的类别重新打开。

验收：python3 -m pytest -q tests 15 条全过；不改测试、不跳过、不按固定输入写死；并发与重启自行验证；只做本地实现。
## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 系统安全
- type: Bugfix
- module: sysrq_trigger_guard
- typeName: SysrqTriggerGuard
