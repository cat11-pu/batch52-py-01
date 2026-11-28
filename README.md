# batch52-py-safety-b-16

## 题面

值班这周连着报了三起容器越权：一个标了 deny c 10:* 的组里，子组只写 allow c 10:200，容器照样打开 /dev/raw200 读出裸盘头几个扇区；另一台机器把同一组规则换了书写顺序，本该被精确规则挡住的设备被通配规则放了过去；还有节点热插拔一块盘后，重新出现的节点直接命中旧结论放行。现场的共同点是组树越往下越敢放行，规则一多就只看最后写的那一条。范围是 gsb/batch52-py-safety-b-16 下的 device_cgroup_guard.py，类名 DeviceCgroupGuard，组按树组织，规则按最具体匹配与 deny 优先裁决，子组权限必须是父组权限的子集。

公开接口：DeviceCgroupGuard(*, max_rules=256, max_groups=64)；create_group(name, parent=None)；drop_group(name)；add_rule(group, action, major, minor)；remove_rule(group, action, major, minor)；set_rules(group, rules)；rules_for(group)；evaluate(group, major, minor, devnode=None)；audit_chain(group, major, minor)；groups()；snapshot()；restore(state)；stats()。major 与 minor 取非负整数或 "*"，规则用 DeviceRule 表示且字段为 group、action、major、minor、ordinal，evaluate 返回 DeviceAccess 且字段为 allowed、reason、matched_group、matched_rule，拒绝抛 DeviceCgroupError(code, detail)。

现象与边界：①组名必须非空，重复创建报 DEVICE_GROUP_EXISTS，父组不存在报 DEVICE_GROUP_UNKNOWN，drop_group 连子树一起摘除并返回摘除的组数，groups() 按名字升序返回；②action 只认 allow 与 deny，负数设备号、通配主设备号配精确次设备号、非字符串组名一律报 DEVICE_RULE_INVALID；③同组同 action 同主次设备号的规则重复写入幂等，返回已有规则且 ordinal 不新增，ordinal 从 1 起全局递增；④规则总数受 max_rules 硬顶，超出报 DEVICE_CAPACITY_EXCEEDED 且不落库，容量判定在产生任何副作用之前完成；⑤同组内同设备同时命中 allow 与 deny 时 deny 优先，与书写顺序无关；⑥没有任何规则命中时默认拒绝，evaluate 的 reason 为 no_allow；⑦子组没有本地规则时完全继承父组结论，audit_chain 按根到叶返回每级的 allow、deny、inherit，每级为 (组名, 结论) 二元组，inherit 表示本地没有规则、沿用上级结论；⑧子组不能放宽父组：父组 deny c 10:* 而子组 allow c 10:200 时，查询 10:200 仍必须拒绝，不能因为子组命中 allow 就放行；⑨通配 *:*、主设备号通配与精确规则并存时按具体度决胜，不看书写顺序，精确 c 1:3 必须压过通配；⑩规则集合热替换用 set_rules 一次生效，返回受影响的已查询设备列表（改动前允许、改动后拒绝或反之），每项为 (主设备号, 次设备号)，受影响列表按主次设备号升序并去重，单次求值只能看到替换前或替换后的完整规则集；⑪热插拔设备重新出现时必须按当前规则重新求值，不能沿用按设备路径缓存的旧结论；⑫snapshot 深拷贝，快照包含 version、groups、rules、queried、stats 五个键，restore 非法结构报 DEVICE_SNAPSHOT_INVALID 且不破坏现有状态。

硬约束：add_rule、set_rules 与 evaluate 共享同一临界区，多路并发热替换时不得读到半份规则；快照恢复后组树、规则、已查询设备与计数齐全，且不得与原实例共享可变结构；规则按 ordinal 升序稳定输出。evaluate 的 reason 取 allow、deny、no_allow，stats 返回 rules、groups、evaluations、allowed、denied、hot_updates 六个键且与实际裁决一致。

验收：python3 -m pytest -q tests 的 15 条用例必须全过，测试不得修改、跳过或按固定输入写死；并发与快照恢复自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 系统安全
- type: Bugfix
- module: device_cgroup_guard
- typeName: DeviceCgroupGuard
