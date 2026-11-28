# batch52-py-safety-b-07

## 题面

这周有两块盘先后从阵列里掉了：一块是因为出厂序列号属性被写了两遍，固件直接拒绝再次写入并锁成只读；另一块是临时改的队列深度在租约到期后没有回滚，重启后待恢复清单还是空的，运维只能整机重启。范围是 gsb/batch52-py-safety-b-07 的 sysfs_attribute_guard.py，类 SysfsAttributeGuard，负责按设备类准入属性写入、校验取值域、管理临时写入的租约回滚，并在设备移除或策略撤销时把改动过的属性恢复原值。

公开接口：SysfsAttributeGuard(*, default_lease_s=300, max_devices=256)；define_class(device_class, specs)；class_specs(device_class)；attach_device(device_id, *, device_class, values=None)；detach_device(device_id)；device(device_id)；devices()；write_attribute(device_id, path, value, *, mode="temp", lease_s=None, now_ns=0)；read_attribute(device_id, path)；expire_leases(now_ns)；pending_restores()；complete_restore(device_id, path, now_ns=0)；restore_pending(now_ns=0)；snapshot()；restore(state)；stats()。属性用 AttributeSpec(path, kind, minimum, maximum, choices, write_once) 声明，kind 只接受 int、enum、str；设备用 DeviceRecord(device_id, device_class, values, write_counts) 表示，values 与 write_counts 都按属性路径排序并覆盖该类全部属性；写入返回 WriteResult(device_id, path, previous, written, mode, lease_deadline_ns)，补做返回 RestoreResult(device_id, path, restored_value, reason)；拒绝时抛 SysfsError(code, detail)。

要修的行为：①设备类定义按属性路径字典序返回，同一类里属性重名、kind 不在三种之内、int 缺上下界或下界大于上界、enum 没有候选值、属性表为空，一律报 SYSFS_SCHEMA_INVALID 且旧定义保持不动；②挂载设备按类补齐默认值（int 取下界、enum 取第一个候选、str 取空串），显式给的初值要按值域校验，未知类报 SYSFS_UNKNOWN_CLASS、重复设备报 SYSFS_DEVICE_EXISTS、初值非法报 SYSFS_VALUE_OUT_OF_RANGE 或 SYSFS_VALUE_INVALID、超过 max_devices 报 SYSFS_CAPACITY_EXCEEDED，判定顺序就是未知类、重复、初值、容量；③写入只认设备类里声明的属性，未声明的路径报 SYSFS_UNKNOWN_ATTRIBUTE，未知设备报 SYSFS_UNKNOWN_DEVICE，mode 只接受 temp 与 persistent，其他报 SYSFS_MODE_INVALID；④int 属性只接受十进制整数且在上下界之内，越界、非数字、空串报 SYSFS_VALUE_OUT_OF_RANGE，enum 只接受候选值，str 长度为 1 到 64 且不含空白，非法报 SYSFS_VALUE_INVALID；⑤临时写把第一次写入之前的原值记成恢复目标并给出截止时间（now_ns 加租约秒数），同一租约内再写只刷新截止时间，不许把中间值当成原值，持久写不产生恢复任务；⑥临时改动要在租约到期后自动回滚，expire_leases 只回滚已到期的任务并返回条数，重复调用不重复回滚；⑦每次成功写入后必须回读校验，回读值与写入值不一致时按失败处理并立刻把原值写回，报 SYSFS_READBACK_MISMATCH，不能只记一条日志就返回成功；⑧标记 write_once 的属性（例如出厂序列号）只能写一次，已经有成功写入记录时再写要在下发之前直接按 SYSFS_WRITE_ONCE 拒绝，设备值与写入计数都不动；⑨设备移除时该设备上所有未完成的恢复任务要转成待恢复状态保留下来，设备重新上线后补做，不能静默丢弃；⑩pending_restores 按设备与属性字典序返回 RestoreTask(device_id, path, target_value, reason, deadline_ns)，complete_restore 只做一条并返回 RestoreResult，找不到任务报 SYSFS_RESTORE_NOT_FOUND，restore_pending 批量补做；⑪快照是 dict 深拷贝，含 version、classes、devices（device_class、values、write_counts）、pending 与 stats，设备属性集必须与所属类完全一致，缺字段或类型不对报 SYSFS_SNAPSHOT_INVALID 且不动现存状态；⑫stats 返回 classes、devices、writes、refused、reverts、restores 六项，refused 只统计被拒的写入请求，restores 统计成功补做的属性恢复条数。

硬性约束：同一属性的并发写必须串行，写一半失败不得留下半套状态，属性值、写入计数与恢复任务三者要一致；快照恢复后类定义、设备值、写入计数、待恢复任务与计数一并还原，并可以继续回滚；待恢复任务要能随快照落盘，重启后继续补做未完成的恢复；设备数与属性数受 max_devices 与类定义硬性限制，超限报错不静默扩容。

验收：`python3 -m pytest -q tests` 15 条用例全过；测试不许改、不许跳过、不许按固定输入写死；并发与重启自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 系统安全
- type: Bugfix
- module: sysfs_attribute_guard
- typeName: SysfsAttributeGuard
