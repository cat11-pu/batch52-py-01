# batch52-py-game-a-18

## 题面

运维值夜班的同事最近被基地防守搞得很累。有玩家凌晨被推平，防守回放里建筑数量比快照少了两座，结算却照常扣走仓储；有玩家刚被打出护盾，转头还能被匹配；还有同一份快照被反复打，攻击方拿到的总量超过仓储比例。范围是 gsb/batch52-py-game-a-18 的 base_defense_snapshot.py，类 BaseDefenseSnapshot，负责基地快照、攻击回放校验、掠夺与护盾。

公开接口：BaseDefenseSnapshot(*, loot_ratio=0.2, shield_seconds=28800.0, attack_cooldown_seconds=43200.0, max_snapshots_per_base=20)；register_base(*, player_id, buildings, storage, now)；update_buildings(*, player_id, buildings, now)；latest_snapshot(player_id)；get_snapshot(player_id, version)；start_attack(*, attacker_id, defender_id, snapshot_version, now)；resolve_attack(*, attacker_id, defender_id, snapshot_version, replay, damage, now)；shield_remaining(player_id, *, now)；grant_shield(*, player_id, seconds, now)；storage_of(player_id)；snapshot()；restore(state)；stats()。拒绝一律抛 DefenseError(code, detail)。

要修的地方：①登记基地时玩家非空、建筑至少一座、单座血量不超过上限、仓储数量非负，否则报 DEFENSE_INVALID_BASE，坏数据不得生成快照；②每次建筑变更版本加一并重建快照，旧版本立刻失效，按旧版本读取或攻击报 DEFENSE_SNAPSHOT_STALE，新版本要完整带上建筑、仓储与重建时刻；③基地或版本不存在分别报 DEFENSE_UNKNOWN_BASE 与 DEFENSE_SNAPSHOT_MISSING，错误码不能混用；④攻击只能读钉扎快照，不得读实时建筑与仓储，结算结果要写回快照版本、攻击方、防守方、摧毁数、掠夺量、剩余仓储与护盾标记；⑤回放校验同时比对建筑数量与血量总和，任何一项不符返回 valid=False、reason=REPLAY_MISMATCH，不扣资源也不计掠夺，无效回放要单独计数；⑥掠夺按仓储总量乘以 loot_ratio 取整，单次不得超过可用量，实时仓储不得扣成负数，伤害为空时也必须走完整校验；⑦同一快照允许被多个攻击者独立结算，已掠走的部分必须先从可用量里扣除，后续攻击只能按剩余量计算，防止资源超发；⑧建筑全部被摧毁时给防守方护盾，护盾期内 start_attack 报 DEFENSE_SHIELDED，护盾剩余秒数按服务端时间递减；⑨玩家处于护盾期时主动发起攻击，必须立即解除自身护盾并进入攻击冷却，不能等下线或被攻击才解除；⑩攻击自己报 DEFENSE_SELF_ATTACK，伤害索引越界或为负报 DEFENSE_INVALID_DAMAGE；⑪快照深拷贝，含 version、bases、snapshots、shields、looted、stats，恢复非法结构报 DEFENSE_SNAPSHOT_INVALID 且现网状态不动；⑫stats 固定返回 bases、snapshots、attacks、invalid_replays、shields_granted、shields_broken、restores。

硬性约束：同一份快照的并发攻击必须在锁内完成校验、扣除与记账，六路并发下仓储余额与攻击计数不得错乱，任何一次结算都要看到前一次扣除后的余额；服务重启后快照版本、护盾剩余、已掠量与统计要从快照一致恢复，旧快照淘汰后仍按失效处理；每个基地保留的快照数量有上限，内存与快照表不能随攻击次数无限增长。

验收：python3 -m pytest -q tests 的 15 条测试必须全过；不得修改测试、跳过用例或针对固定输入写死；并发与重启场景自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 游戏、图形与多媒体
- sub: 游戏开发
- type: Bugfix
- module: base_defense_snapshot
- typeName: BaseDefenseSnapshot
