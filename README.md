# batch52-py-safety-b-13

## 题面

线上报表任务的延迟在夜间抖成锯齿，事后核对发现一批租户的进程把内存分配到了机房另一侧的节点上：他们申请的 nodemask 是节点 2，可 cpuset 只给了 0 和 1，准入那一段直接把租户自己的 nodemask 当成有效节点集合，跨租户的内存带宽被互相踩，隔离形同虚设；同一周还有一次节点离线，挂在它上面的额度没有迁走，重算后额度凭空少了一截，几个租户直接被判超限。现在要把内存策略的节点集合收敛做起来，落点是 gsb/batch52-py-safety-b-13 的 numa_policy_guard.py，类 NumaPolicyGuard，负责 nodemask 与 cpuset 求交、按模式判定、节点离线重算与每节点额度记账。

公开接口：NumaPolicyGuard(node_ids, *, node_capacity=None, max_tenants=8)；node_ids()；online_nodes()；node_capacity(node)；declare_cpuset(tenant, mems)；cpuset(tenant)；resolve_nodes(mode, nodemask, cpuset_mems)；set_policy(tenant, mode, nodemask, *, weights=None)；policy(tenant)；quota(tenant)；charge(tenant, node, size)；usage(tenant)；node_usage(node)；set_online(nodes)；snapshot()；restore(state)；stats()。策略用 NumaPolicy(tenant, mode, nodes, weights, generation) 表示，变更结果用 PolicyChange(tenant, previous, current)；模式常量为 MPOL_DEFAULT、MPOL_BIND、MPOL_PREFERRED、MPOL_INTERLEAVE，拒绝时抛 NumaError(code, detail)。

要修的行为：①nodemask 只含节点 2 而 cpuset.mems 只有 0 和 1 时，MPOL_BIND 求交得空集必须抛 NUMA_EMPTY_INTERSECTION 且不动进程策略，不能把租户 nodemask 当成有效集合放行；同一输入下 MPOL_PREFERRED 回退到 cpuset 内的本地节点而不是报错；②节点离线后要把该节点上的额度迁到剩余节点并重算每节点上限，额度不能凭空消失也不能重复计入，重算次数要留痕；③MPOL_INTERLEAVE 的权重按节点带宽给，权重完全按调用方给的整数比例分配额度，权重和为 0 要拒绝，不能退化成等权；④nodemask 与 cpuset 求交后按节点号升序返回，MPOL_DEFAULT 只吃 cpuset 且 nodemask 必须为空，越界节点号报 NUMA_UNKNOWN_NODE，未知模式报 NUMA_UNKNOWN_MODE；⑤拓扑里节点号不能重复也不能为负，容量表只能覆盖已知节点，违规一律 NUMA_INVALID_TOPOLOGY，max_tenants 至少为 1；⑥set_policy 返回 PolicyChange，previous 是变更前策略、首次为空，代次按租户从 1 起递增；⑦weights 只允许 MPOL_INTERLEAVE 使用，缺省时每个节点等权，负权重报 NUMA_INVALID_WEIGHT，给未知节点报 NUMA_UNKNOWN_NODE，给不在本次节点集合里的节点报 NUMA_NODE_NOT_ALLOWED；⑧每节点额度等于节点容量乘本节点权重除以权重和取整，charge 返回该节点剩余额度，超限报 NUMA_QUOTA_EXCEEDED 且账目一分不扣；⑨策略变更整体替换，旧节点上的占用清零、新节点从零起，旧节点再计费报 NUMA_NODE_NOT_ALLOWED；⑩新增租户超过 max_tenants 报 NUMA_TENANT_LIMIT，租户之间账目互不可见，node_usage 汇总全部租户；⑪快照是深拷贝，含 version、node_ids、capacities、online、tenants（每租户的 cpuset、策略与占用）与 stats，恢复后策略、代次、占用与在线集合一致，结构不对抛 NUMA_SNAPSHOT_INVALID 且不动现存状态。

硬性约束：策略变更原子生效，并发读方只能看到完整的旧节点集合或完整的新节点集合，看不到半个集合；每节点额度是硬顶，超限当场拒绝而不是排队或先记后扣；额度账目可快照，恢复后与中断前逐节点一致，重启不重算也不清零。

验收：`python3 -m pytest -q tests` 的 15 条用例全过；测试不许改、不许跳过、不许按固定输入写死；节点离线重算与并发变更自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 系统安全
- type: Bugfix
- module: numa_policy_guard
- typeName: NumaPolicyGuard
