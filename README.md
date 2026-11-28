# batch52-py-safety-b-21

## 题面

内存超分集群这周的工单都落在页合并上：财务租户的一台虚机被同宿主另一个租户的批处理带崩，复盘发现两个租户的匿名页内容与保护属性完全一样，被并成了同一份物理页，一侧的写入时机能被另一侧观测到；隔天运维关掉某租户的合并开关，节省量指标却一直挂在高位，直到整机重启才回落；还有一台机器把锁定内存的页也并进了共享组，实时任务出现不可解释的延迟抖动。范围是 gsb/batch52-py-safety-b-21 的 ksm_merge_guard.py，类 KsmMergeGuard，负责每个租户的合并开关、合并键计算、页归并与拆分、共享与节省统计以及快照恢复。

公开接口：KsmMergeGuard(*, page_size=4096, max_tenants=32)；register_tenant(tenant)；tenants()；tenant_state(tenant)；set_merging(tenant, enabled)；merge_key(tenant, *, content, protection, vma_flags=())；merge_page(tenant, address, *, content, protection, vma_flags=(), can_fork=True, locked=False)；unmerge_page(tenant, address)；handle_write(tenant, address, *, content=None)；page(tenant, address)；pages(tenant)；snapshot()；restore(state)；stats()。租户状态用 TenantState(tenant, merging, pages, shared_pages, exclusive_pages, saved_bytes) 表示，合并键用 MergeKey(tenant, digest, protection, vma_flags)，页记录用 PageRecord(tenant, address, digest, protection, vma_flags, can_fork, locked, shared, group_size)，归并结果用 MergeOutcome，拆出结果用 UnmergeOutcome，写入结果用 WriteOutcome；pages 按地址升序返回，共享页的 shared 为真、group_size 为所在组大小；拒绝时抛 KsmError(code, detail)。

要修的行为：①register_tenant 的租户名只允许字母数字与 . _ -，长度 1 到 64，空串、带空白、带斜杠、非字符串一律报 KSM_TENANT_INVALID；重复注册报 KSM_TENANT_EXISTS；数量超出 max_tenants 报 KSM_CAPACITY_EXCEEDED；新租户默认开启合并，各项计数为 0，tenants 按名字升序返回；②其余按租户的调用先校验租户存在，未注册报 KSM_UNKNOWN_TENANT；③merge_key 要求 content 是 bytes，protection 只能由 r、w、x、s 组成且不能为空，vma_flags 只能取 anon、stack、heap、growsdown；保护属性去重后按 r、w、x、s 的固定顺序拼接，vma_flags 去重后按字典序排列，非法输入报 KSM_REQUEST_INVALID；④合并键必须同时包含租户标识、保护属性、vma 标志与内容摘要，不能只用内容哈希，两个租户内容与保护属性完全相同也必须各自保留独立物理页，跨租户共享会被写时复制时序做成侧信道；⑤带禁止 fork 语义或已锁定内存的页不参与合并，即使内容一致也各占一份物理页；⑥merge_page 首次登记一个地址返回 INSERTED、组大小 1；同租户同保护属性同内容再登记另一个地址返回 MERGED，组大小累加、saved_bytes 增加一个页大小；内容不同则各自独占；⑦同一地址重复登记且属性一致返回 UNCHANGED，计数与组大小都不动；属性不一致报 KSM_PAGE_CONFLICT，被拒请求不计入 inserts 与 merges；⑧租户关闭合并后 merge_page 报 KSM_MERGING_DISABLED，重新开启后恢复；已共享的页在租户关闭合并后的下一次写入时必须拆分，节省字节同步回落，不能永久保留共享计数；⑨unmerge_page 把页移出共享组，返回是否共享、释放字节与最新节省量，组里只剩一页时该页回到独占、saved_bytes 归零，地址不存在报 KSM_UNKNOWN_PAGE；⑩handle_write 写入独占页时更新摘要并返回 UPDATED，content 省略返回 UNCHANGED；写入共享页要先拆出独立物理页再改内容，split 为真、freed_bytes 等于页大小；⑪snapshot 是 dict 深拷贝，含 version、tenants（每租户的 tenant、merging 与 pages 列表，每页含 address、digest、protection、vma_flags、can_fork、locked）与 stats，调用方就地清空或改写快照不得影响运行中的状态；恢复整体替换现有租户集合，缺字段、类型不对、摘要长度不是 64、地址为负或重复都报 KSM_SNAPSHOT_INVALID 且不动现存状态；⑫stats 返回 tenants、inserts、merges、refused、splits、writes、shared_pages、saved_bytes、restores 九项，refused 只统计 merge_page 被拒的次数，restores 统计成功恢复次数。

硬性约束：合并、拆分、写入与快照持同一把锁，并发合并时共享页数与节省字节必须与组大小严格自洽，不能出现只加了一半的中间态；快照恢复后共享与独占计数由页表重新推导，必须与恢复前一致；同一组登记重复执行结果一致，不依赖字典遍历顺序；租户总数受 max_tenants 硬顶，超出报错不静默扩容。

验收：`python3 -m pytest -q tests` 15 条用例全过；测试不许改、不许跳过、不许按固定输入写死；并发与重启自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 系统安全
- type: Bugfix
- module: ksm_merge_guard
- typeName: KsmMergeGuard
