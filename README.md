# batch52-py-safety-a-23

## 题面

某地市运营商接到一起投诉：宽带用户在自己机器上抓包，发现公网端口映射到了同小区另一户的地址，溯源日志按公网 IP 与端口反查出来的用户也对不上，客服回访三次都解释不清。范围是 gsb/batch52-py-safety-a-23 的 cgnat_port_block_guard.py，类 CgnatPortBlockAllocator，负责私网用户的外网端口块分配、五元组映射台账与配额回收。

公开方法：CgnatPortBlockAllocator(*, public_ips=("203.0.113.1",), block_size=512, max_blocks_per_user=4, mapping_ttl=300, quota_ttl=600, time_wait=120)；allocate(user, *, private_ip, now=0)；extend(user, *, private_ip, now=0)；blocks_of(user)；map_flow(user, *, private_ip, private_port, remote_ip, remote_port, protocol="tcp", now=0)；release_flow(user, *, private_ip, private_port, remote_ip, remote_port, protocol="tcp", now=0)；reverse_lookup(public_ip, public_port, at)；expire(now)；release_user(user, *, now=0)；purge_quota(now)；users()；stats()；snapshot()；restore(state)。非法请求抛 CgnatError(code, detail)。

要修的行为：① 首次申请从 1024 起按 block_size 连续切块，块内端口是闭区间，在多个公网地址之间挑当前占用最少的那个；② 同一用户重复申请返回原有块，不重复占配额；③ 扩容在配额内追加新块，块记录要完整可查，达到 max_blocks_per_user 后按 CGNAT_BLOCK_LIMIT 拒绝，已分配的块保持不动；④ 用户已有端口块后再申请扩容时，新块必须跳过已被任何用户占用的端口，不能从池头直接截一段就交出去，同一用户的多个块之间不得出现端口重叠；⑤ 映射要记录完整五元组到公网 IP 与端口的对应，以及创建时间与到期时间，到期时间等于当前时间加 mapping_ttl；⑥ 块内端口按从小到大取空闲；⑦ 块内端口耗尽时按最久未用的映射回收，recycled 计数加一，旧映射从台账移除；⑧ 映射到期由 expire 清理并计数，release_flow 释放单个映射，重复释放返回 False；⑨ 反查按公网 IP、端口与时间点返回当时持有映射的用户，时间点早于创建时间或达到到期时间返回空；⑩ 映射过期回收后，同一五元组在 TIME_WAIT 时间内重新申请必须换一个端口，不能立刻把刚回收的端口发回去；⑪ 用户释放全部映射后端口块要保留到配额 TTL，期间该用户新申请继续复用原块，TTL 到期才由 purge_quota 归还全局池；⑫ 未知用户建映射、端口越界、块大小非正按原因码拒绝，users 与 blocks_of 均升序返回。

另外两个现场也要算进去：一是扩容时如果直接把池头那一段再发一遍，两个块会出现重叠端口，后面按端口反查就会指到别人的会话上；二是端口回收后立刻复用，短连接场景下同一个五元组的旧包会被记到新连接头上，日志里看不出边界。

硬约束：分配与回收会在多个接入进程的线程里并发发生，端口占用判定与台账写入必须原子，任何时刻都不允许两个用户拿到同一个端口；快照要能完整还原端口块、映射台账与计数，结构非法时按 CGNAT_SNAPSHOT_INVALID 拒绝且不动现有数据。stats 至少给出 blocks_allocated、flows_mapped、expired、released、recycled 五项。

验收：python3 -m pytest -q tests 15 条必须全过，不得改测试、不得跳过、不得按固定输入写死；并发与重启场景自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 网络与通信安全
- type: Bugfix
- module: cgnat_port_block_guard
- typeName: CgnatPortBlockAllocator
