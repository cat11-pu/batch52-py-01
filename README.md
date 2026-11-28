# batch52-py-game-a-25

## 题面

结婚系统上线后，客服每天都能收到被结婚的投诉：求婚方在同意窗口结束前就下线了，被求婚的一方在最后一秒点了同意，戒指被扣走，第二天两边面板上已经挂着对方的名字，双方都要求解除并退戒指；另一边是玩家在冷静期里撤销了解除，关系回到已婚，走到共同房屋门口却提示没有门锁权限。范围是 gsb/batch52-py-game-a-25 的 marriage_bond_ledger.py，类 MarriageBondLedger，负责求婚登记、双方在线同意、共享资产、纪念日礼物、冷静期与再婚冷却。

公开接口：MarriageBondLedger(*, proposal_window_seconds=300, cooling_seconds=604800, cooldown_seconds=86400, anniversary_gift=100, max_pairs=32, max_assets=16)；register_character(character, now)；set_online(character, online, now)；grant_ring(character, count=1)；rings(character)；propose(proposal_id, proposer, target, now)；accept_proposal(proposal_id, accepter, now)；proposal(proposal_id)；bond(pair_id)；bond_of(character)；add_shared_asset(pair_id, asset, amount)；assets(pair_id)；home_access(pair_id)；anniversary(pair_id, now)；dissolve(pair_id, requested_by, now)；revoke_dissolution(pair_id, now)；finalize_dissolution(pair_id, now)；snapshot()；restore(state)；stats()。拒绝一律抛 MarriageError(code, detail)，时间参数是带时区的 ISO 字符串。

要修的行为：①register_character 重复注册报 MARRIAGE_DUPLICATE，空白角色名报 MARRIAGE_INVALID；set_online 与 rings 对未注册角色报 MARRIAGE_UNKNOWN。②grant_ring 只接受正整数，返回累计戒指数，非正数报 MARRIAGE_INVALID。③propose 校验双方标识、不能对自己求婚、重复 proposal_id 报 MARRIAGE_DUPLICATE；求婚方离线报 MARRIAGE_OFFLINE；任一方已婚或在冷静期报 MARRIAGE_ALREADY_MARRIED；任一方仍在再婚冷却报 MARRIAGE_COOLDOWN；成立的求婚状态 pending，到期时间为发起时刻加同意窗口。④accept_proposal 只允许被求婚者本人操作，其他人报 MARRIAGE_NOT_TARGET，被求婚者离线报 MARRIAGE_TARGET_OFFLINE；已过期或已处理的求婚报 MARRIAGE_PROPOSAL_EXPIRED 或 MARRIAGE_PROPOSAL_CLOSED，过期时把状态转 expired 并计数。⑤同意成立需要双方同时在线，只要求婚方在同意那一刻已下线就必须拒绝并报 MARRIAGE_PROPOSER_OFFLINE，关系不得建立、戒指不得扣除，不能只校验点同意的一方是否在线。⑥戒指在关系成立时从求婚方账户扣一枚，没有戒指报 MARRIAGE_NO_RING，被拒的同意不能吞掉戒指。⑦一个角色同时只能有一段婚姻，已婚角色再发起或再被接受都要拒绝；成立后 bond_of 双方指向同一段关系，未婚角色查询返回 None，home_access 返回双方名字。⑧add_shared_asset 只对已婚关系生效，关系已解除或仍在冷静期报 MARRIAGE_NOT_MARRIED，数量必须为正，同一资产累加，assets 按资产名升序返回。⑨纪念日的日期以结婚日为准，只有到了婚后下一年的同一天才发一次礼物，同一年重复领取返回 0，跨到再下一年再发一次。⑩dissolve 只有婚姻双方能发起，进入冷静期并记下结束时刻与发起人，冷静期内共享房屋权限收回，重复解除报 MARRIAGE_ALREADY_COOLING。⑪revoke_dissolution 只在冷静期内有效，撤销后关系回到已婚，共享房屋权限要立刻恢复给双方；冷静期已过报 MARRIAGE_TOO_LATE，非冷静状态报 MARRIAGE_NOT_COOLING。⑫finalize_dissolution 必须等冷静期结束，未到结束时刻报 MARRIAGE_COOLING，每项正资产按人均分，奇数余数归发起解除的一方，结果按角色名升序返回，结束后关系转 dissolved、权限永久收回、双方进入再婚冷却；stats 返回 registered、proposals、accepted、expired、dissolved、revoked、finalized、gifts 八项。

硬约束：求婚、同意、解除、撤销、结算共用一把锁，同一个求婚被多路协程并发同意时只能成立一次，戒指只扣一枚；快照是深拷贝，含 version、characters、proposals、bonds、assets、cooldowns、stats，恢复后在线状态、戒指、关系、冷静期、资产与计数与中断前一致，缺字段或 version 不是 1 报 MARRIAGE_SNAPSHOT_INVALID 且不动现有数据；冷静期与再婚冷却的时长都是硬约束，冷却期内不允许再婚。

还有两处容易做偏的地方单独点名：纪念日要按结婚日算，不能拿角色创建日当纪念日，否则礼物日期整体错位；冷静期撤销只改状态是不够的，门锁权限必须在撤销当下恢复，不能等下次登录或下次结婚才补。

验收：python3 -m pytest -q tests 的 15 条用例全过；不得改测试、跳过或按固定输入写死；并发同意与重启恢复自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 游戏、图形与多媒体
- sub: 游戏开发
- type: Bugfix
- module: marriage_bond_ledger
- typeName: MarriageBondLedger
