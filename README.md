# batch52-py-game-a-20

## 题面

客服这周收到一串传送异常投诉。有玩家打完最后一击立刻点传送，被判战斗中不可传送，之后连续几次传送都提示冷却中；有玩家跨地图传送直接落到没激活过的中间节点后面；还有玩家改本地时钟绕过冷却，服务端照单全收。范围是 gsb/batch52-py-game-a-20 的 waypoint_unlock_ledger.py，类 WaypointUnlockLedger，负责传送点发现、激活、账号共享与传送记账。

公开接口：WaypointUnlockLedger(*, cooldown_seconds=30.0, combat_grace_seconds=5.0)；register_waypoint(*, node_id, map_id, neighbors=(), cost=0)；discover(*, account_id, character_id, node_id, now)；activate(*, account_id, character_id, node_id, now)；is_unlocked(account_id, node_id)；discovered(account_id)；unlocked(account_id)；credit(*, account_id, amount)；funds(account_id)；enter_combat(*, account_id, character_id, now)；leave_combat(*, account_id, character_id, now)；teleport(*, account_id, character_id, from_node, to_node, now, client_now=None)；cooldown_remaining(*, account_id, character_id, now)；snapshot()；restore(state)；stats()。拒绝一律抛 WaypointError(code, detail)。

要修的地方：①传送点编号唯一且非空，重复登记报 WAYPOINT_DUPLICATE，费用不得为负，邻居列表只记编号并允许后登记；②必须先发现再激活，未发现就激活报 WAYPOINT_NOT_DISCOVERED，未知节点报 WAYPOINT_UNKNOWN，发现记录按账号保存；③激活按账号扣费并绑定账号，同一账号下多角色共享解锁，重复激活直接返回原记录且不二次扣费，原记录要保留首次激活的角色与时刻；④余额不足报 WAYPOINT_NO_FUNDS，失败不得留下解锁记录，也不得把余额扣成负数；⑤传送两端都必须已激活，同点传送报 WAYPOINT_SAME_NODE，结果要带起止节点、到达时刻、冷却截止与完整路径；⑥路径必须沿已登记连线逐跳连通，且中间节点必须全部已激活，不能只检查当前地图内部就放行跨地图传送，找不到通路报 WAYPOINT_NO_PATH；⑦冷却未结束就再次传送报 WAYPOINT_COOLDOWN；冷却只在传送成功时写入，任何失败路径都不得消耗冷却，否则玩家连续几次传送都会卡在冷却里；⑧战斗判定用服务端记录的脱战时刻，脱战后仍要经过 combat_grace_seconds 才可传送，战斗中报 WAYPOINT_IN_COMBAT，失败次数单独计数；⑨冷却从服务端 tick 计算，忽略客户端上报的 client_now，改本地时钟不得绕过，冷却剩余按秒向下取整返回；⑩冷却按角色独立记账，同一账号另一个角色不受影响，两个角色各自传送互不覆盖冷却；⑪快照深拷贝，含 version、waypoints、unlocked、discovered、funds、cooldowns、combat、stats，恢复非法结构报 WAYPOINT_SNAPSHOT_INVALID 且现网状态不动；⑫stats 固定返回 registered、discovered、activations、teleports、combat_blocks、cooldown_blocks、restores。

硬性约束：同一账号两个角色并发激活同一节点只能扣一次费用，解锁集合、余额与统计必须持同一把锁，重复提交不得产生第二条解锁记录；进程重启后未过期的冷却、战斗锁定、已解锁集合与余额要从快照原样恢复，恢复后继续传送不得重置冷却；冷却与战斗宽限都按服务端时间推进，客户端参数一律不作为判定依据，任何失败分支都不得写冷却或扣资源。

验收：python3 -m pytest -q tests 的 15 条测试必须全过；不得修改测试、跳过用例或针对固定输入写死；并发与重启场景自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 游戏、图形与多媒体
- sub: 游戏开发
- type: Bugfix
- module: waypoint_unlock_ledger
- typeName: WaypointUnlockLedger
