# batch52-py-safety-b-09

## 题面

直通 GPU 上线后安全评审直接打回：组 12 的三个功能只把调用方点名的那一个迁进了租户域，另外两个还留在默认域继续做 DMA，隔离边界等于没有；另有一块网卡的保留内存区被映射覆盖，机器不定时复位；域编号用满之后分配请求返回了成功，两个租户最后共用同一套页表。范围是 gsb/batch52-py-safety-b-09 的 iommu_domain_guard.py，类 IommuDomainGuard，负责为直通设备分配 IOMMU 组与 DMA 域，包括组内设备全量纳入、与设备专用保留内存区避让、域编号配额、热拔插后的重算，以及分配失败时回滚已建立的映射。

公开接口：IommuDomainGuard(*, max_domains=64, max_mappings_per_domain=256)；register_group(group_id, devices)；unregister_group(group_id)；group_state(group_id)；groups()；assign_domain(group_id, *, devices=None)；release_domain(domain_id)；domain(domain_id)；domains()；map_range(domain_id, device_id, iova, length, *, prot="rw")；unmap_range(domain_id, device_id, iova, length)；mappings(domain_id, *, device_id=None)；hotplug_add(device_id)；hotplug_remove(device_id)；snapshot()；restore(state)；stats()。设备用 DeviceSpec(device_id, reserved) 登记，reserved 是（起始地址, 长度）二元组的序列；组状态用 GroupState(group_id, devices, domain_id, reserved)，域状态用 DomainState(domain_id, group_id, devices, mapping_count)，映射用 Mapping(domain_id, device_id, iova, length, prot)；groups 与 domains 按编号升序，reserved 按设备与起始地址升序展开；拒绝时抛 IommuError(code, detail)。

要修的行为：①组号是非负整数，组内设备按 BDF 去重且不得同时属于两个组，空组、组内重复设备、设备已属其它组分别报 IOMMU_GROUP_EMPTY、IOMMU_DEVICE_CONFLICT、IOMMU_DEVICE_CONFLICT，重复组号报 IOMMU_GROUP_EXISTS，保留区起始地址或长度未按 4 KiB 对齐报 IOMMU_INVALID_ARGUMENT；②同一组只能归属一个域，组已在域里再分配报 IOMMU_GROUP_BUSY，组内没有在位设备报 IOMMU_GROUP_EMPTY，未知组报 IOMMU_UNKNOWN_GROUP；③分配要整组纳入：调用方只点名组里的一个设备时，整组在位设备必须一次性进入同一个域，点了不属于该组的设备报 IOMMU_DEVICE_NOT_IN_GROUP，只要有一个无法纳入就整组拒绝并且不建立任何映射、不占用域编号，绝不能只迁被点名的那个、把其余设备留在原域；④设备声明的保留内存区与请求映射区间有任何重叠时必须拒绝映射并报 IOMMU_RESERVED_OVERLAP，不能覆盖保留区，也不许把保留区当成普通已映射区域跳过；⑤映射区间必须按页对齐、长度为正、结束地址不超过 2^40，未对齐报 IOMMU_ALIGNMENT_ERROR，长度非正或起始为负报 IOMMU_INVALID_ARGUMENT，越界报 IOMMU_RANGE_EXCEEDED；⑥同一域同一设备的 IOVA 空间不允许重叠，重叠报 IOMMU_MAPPING_CONFLICT，首尾相接的相邻区间允许；⑦prot 只接受 r、w、rw、rwx，其它取值报 IOMMU_INVALID_ARGUMENT；设备不在该域报 IOMMU_DEVICE_NOT_IN_DOMAIN，未知域报 IOMMU_UNKNOWN_DOMAIN；⑧unmap_range 必须与实际映射逐字段一致才删除，否则报 IOMMU_MAPPING_NOT_FOUND；⑨release_domain 拆除该域全部映射并返回拆除条数，组归属清空、编号回收，未知域报 IOMMU_UNKNOWN_DOMAIN；域编号只从 1 到 max_domains 里取未占用的最小值，用满之后必须返回 IOMMU_DOMAIN_QUOTA_EXHAUSTED，绝不能把仍在使用的编号再发一次，否则两个租户共用同一页表；⑩热拔插：移除设备时该设备的映射一并拆除，组内最后一个设备移除后域自动释放、编号回收；重新插入的设备作为未分配成员回到组里，允许再次分配；移除不在位设备报 IOMMU_DEVICE_ABSENT，重复插入报 IOMMU_DEVICE_PRESENT，从未登记的设备报 IOMMU_UNKNOWN_DEVICE；⑪快照是 dict 深拷贝，含 version、groups（设备、在位集合、域号）、domains（组号、设备、映射表）与 stats，恢复后域编号、组归属、映射与计数一致，缺字段、类型不对或域指向不存在的组都报 IOMMU_SNAPSHOT_INVALID 且不动现存状态，stats 返回 allocations、releases、mappings、hotplug_removals、hotplug_adds 五项。

硬性约束：同一组的并发分配只能有一个成功，其余必须看到 IOMMU_GROUP_BUSY，不能出现两个线程各建一半页表；分配或映射失败必须回滚已建立的部分，不留半套页表，也不留下只迁了一半设备的组；快照恢复后映射表与组归属必须自洽，不会出现域已释放但组还指向它的悬挂状态；域数量与每域映射条数受 max_domains 与 max_mappings_per_domain 硬性限制，超限报错不静默扩容。

验收：`python3 -m pytest -q tests` 15 条用例全过；测试不许改、不许跳过、不许按固定输入写死；并发与重启自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 系统安全
- type: Bugfix
- module: iommu_domain_guard
- typeName: IommuDomainGuard
