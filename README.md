# batch52-py-safety-b-22

## 题面

整机产线这周返修的主板里有一半是刷完固件点不亮的：更新工具按起始偏移提交镜像，写入却越过了 BIOS 区的上界，把管理引擎区一起改掉；另一批是写保护位已经置位的机器仍然被工装写进去，工单号根本没校验；还有一台写到一半掉电，重启后保护位没有恢复，区域表也丢了，只能拆机重烧。范围是 gsb/batch52-py-safety-b-22 的 flash_region_guard.py，类 FlashRegionGuard，负责闪存区域表的解析校验、写入前区间判定、临时解锁与保护恢复、写后回读以及快照恢复。

公开接口：FlashRegionGuard(*, flash_size=0x1000000, max_regions=16, max_write_bytes=0x100000, max_leases=8, unlock_ttl=60)；load_regions(regions)；region_table()；region_for(offset)；check_region(start, length, *, now=None)；begin_write(start, length, *, ticket=None, now=None)；commit_write(lease_id, payload, *, readback=None, now=None)；unlock(region, ticket, *, ttl=None, now=None)；restore_protection(now=None)；protection_state()；pending_expiries(now=None)；snapshot()；restore(state)；stats()。区域用 FlashRegion(name, start, end, writable, protected) 表示，区间判定结果用 RegionCheck(allowed, region, overrun_bytes, code)，解锁记录用 UnlockRecord，租约用 WriteLease，回执用 WriteReceipt；拒绝时抛 FlashRegionError(code, detail)。

要修的行为：①load_regions 校验区域名非空且唯一、start 与 end 为整数且 0 ≤ start < end ≤ flash_size、两端都按 4096 字节对齐、任意两区不重叠、条目数不超过 max_regions，任一条不满足报 FREG_TABLE_INVALID，整表原样保留不得半途生效，成功后按 start 升序保存并返回；②region_for 要求 offset 是落在 [0, flash_size) 的整数，否则报 FREG_RANGE_INVALID，落空档返回 None，边界左闭右开；③check_region 要求 start 为非负整数、length 为正整数、start+length 不超过 flash_size，否则报 FREG_RANGE_INVALID 且不计入 check_failures；④起点不落在任何区域时返回不允许、code 为 FREG_OUTSIDE_REGION；⑤整段区间必须完全落在起点所在区域内，终点超出该区上界就整段拒绝、code 为 FREG_CROSS_REGION、overrun_bytes 给出越界字节数，不能只看起点在区内就放行，否则一次写入就能把相邻的管理引擎区覆盖掉；⑥writable 为假时一律拒写，code 为 FREG_REGION_READONLY，且先于写保护判断；⑦protected 为真且没有生效的解锁时返回 FREG_WRITE_PROTECTED；⑧unlock 只能按整区解除，区域必须存在且 protected 为真，否则分别报 FREG_UNKNOWN_REGION 与 FREG_REGION_NOT_PROTECTED；工单号必须形如 WO- 加至少 6 位数字，否则报 FREG_TICKET_INVALID；ttl 必须是正整数，默认取 unlock_ttl，同一区域的新解锁替换旧解锁并累加 unlocks；⑨begin_write 先判长度上限与租约数量，超过 max_write_bytes 报 FREG_WRITE_TOO_LARGE，未消耗租约达到 max_leases 报 FREG_LEASE_CAPACITY，再做区间判定；受保护区域必须带合规工单号才放行，放行时按 unlock_ttl 自动登记临时解锁；租约号自 lease-0001 起单调递增、永不复用；⑩commit_write 要求 payload 是 bytes 且长度等于租约长度，否则报 FREG_LENGTH_MISMATCH 且不消耗租约；回读默认等于 payload，回读与 payload 不一致必须按写入失败处理，标记该区域待修复并尝试用备份区恢复，不能只记日志；成功返回 WriteReceipt，含 sha256 与 verified；租约一经提交立即失效，重复提交报 FREG_LEASE_UNKNOWN；⑪临时解锁到期必须把保护位收回，restore_protection 返回本次收回的区域名，进程崩溃时由外部看门狗按 pending_expiries 补做；protection_state 每区返回 PROTECTED 或 UNPROTECTED；快照里带工单号与到期时间，重启恢复后仍能继续回收；⑫snapshot 是 dict 深拷贝，含 version、flash_size、regions、unlocks、leases 与 stats，恢复整体替换现有区域表与租约，区域表为空、缺字段、类型不对、区域重叠或越界、start 不小于 end、解锁指向未知区域、租约长度非正都报 FREG_SNAPSHOT_INVALID 且不动现存状态；stats 返回 regions、writes、check_failures、unlocks、restored、readback_failures、leases、restores 八项，check_failures 只统计 check_region 判定不允许的次数，leases 是当前未消耗租约数。

硬性约束：区域表、解锁记录与租约账目在同一把锁下读写，判定与登记之间不能插入另一笔写入；快照恢复后区域表、生效解锁、未消耗租约与各项计数必须一致，恢复出来的租约仍可提交；同一张区域表重复加载结果一致，不依赖字典遍历顺序；区域数与未消耗租约数受硬顶限制，超限报错不静默扩容。

验收：`python3 -m pytest -q tests` 15 条用例全过；测试不许改、不许跳过、不许按固定输入写死；并发与重启自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 系统安全
- type: Bugfix
- module: flash_region_guard
- typeName: FlashRegionGuard
