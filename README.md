# batch52-py-safety-c-28

## 题面

上周扩容窗口里，一块两 TiB 的卷被换成了总扇区数少四千多的映射表，上层文件系统第二天报元数据校验失败，现场只能从备份回滚；同一批操作里还有一台机器加载新表时校验没过，设备却停在一张只写了一半的表上，读写全部落到表外扇区。范围是 gsb/batch52-py-safety-c-28 的 device_mapper_policy_guard.py，类 DeviceMapperPolicyGuard 负责在加载前校验目标类型、表行格式、扇区边界与容量变化，并保证活动表与非活动表的切换是原子的，异常一律抛 TableError(code, detail)。

公开接口：DeviceMapperPolicyGuard(*, max_devices_per_tenant=4, allowed_targets=DEFAULT_TARGETS)；allowed_targets()；register_device(dev, tenant, sectors)；capacity(dev)；state(dev)；devices_for(tenant)；validate_rows(rows)；load_table(dev, rows)；pending_table(dev)；active_table(dev)；suspend(dev)；resume(dev)；snapshot()；restore(state)；stats()。表行是含 start、length、target、params 四个键的字典，模块常量 DEFAULT_TARGETS 为 crypt、linear、striped、thin，SECTOR_ALIGNMENT 为 8。

要修的地方：①validate_rows 要求每行四个键齐全，start 为非负整数、length 为正整数，缺键、类型错、负值一律报 DM_ROW_INVALID，空表同样报 DM_ROW_INVALID；②表行必须从 0 扇区起首尾相接铺满，第一行 start 为 0，后续每行 start 等于前一行 start 加 length，出现空洞或重叠报 DM_ROW_INVALID；③length 按 SECTOR_ALIGNMENT 对齐，不是 8 的倍数报 DM_ROW_INVALID；④target 必须命中白名单，按目标名精确匹配，linear2 这类前缀相同的变体不得因为前缀一样就放行，报 DM_TARGET_NOT_ALLOWED；⑤validate_rows 成功返回规范化后的行元组，start、length、target、params 原样保留；⑥load_table 只接受已注册设备，未知设备报 DM_DEVICE_UNKNOWN，加载成功后返回该表总扇区数，表只进非活动位，active_table 保持原值、pending_table 取到新表；⑦新表总扇区数不得小于设备当前容量，缩短必须拒绝并报 DM_SHRINK_REFUSED，要求先调整上层文件系统，只校验每行字段与对齐会让缩表悄悄生效，恢复后文件系统访问表外扇区直接输入输出错误；⑧非活动表加载或激活失败时必须让旧表继续生效，不能先把活动表指针换过去再校验，否则设备会落在半张表上；⑨suspend(dev) 把有活动表的设备置为 suspended，没有活动表报 DM_NO_ACTIVE_TABLE；resume(dev) 有非活动表时原子换上并清空非活动位、状态回到 active，没有非活动表时只解除挂起、活动表不变；⑩同一设备的 load、suspend、resume 串行执行，读方看到的是完整旧表或完整新表；⑪每租户设备数超过 max_devices_per_tenant 报 DM_DEVICE_LIMIT，设备名重复报 DM_DEVICE_EXISTS，配额按租户单独计算；⑫snapshot() 含 devices 与 stats 两项，stats 里是 loads、suspends、resumes、refusals 四个计数，restore(state) 结构不符报 DM_SNAPSHOT_INVALID 且原状态不变，恢复后活动表描述不得丢失。

硬约束：活动表切换是原子的，加载失败不得影响正在服务的表；同一设备的表操作并发进来要串行化，快照不得半更新；每租户设备数是硬上限；重启后按快照恢复，活动表、非活动表与设备状态都要在。这两块盘承载的都是在线业务的底层卷，缩表之后表面上还能读写，等到文件系统做一次全量校验才暴露，回滚代价极大。

验收：`python3 -m pytest -q tests` 的 15 条用例必须全过；不得改测试、跳过或按固定输入写死；并发与重启场景自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 系统安全
- type: Bugfix
- module: device_mapper_policy_guard
- typeName: DeviceMapperPolicyGuard
- file: device_mapper_policy_guard.py
