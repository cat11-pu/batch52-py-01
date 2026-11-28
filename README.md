# batch52-py-game-a-23

## 题面

藏宝图合成上线两天，风控和客服各转来一条线：风控发现有人把刚交易到手的碎片立刻用掉，四片里明明有一片还挂在交易绑定冷却里，合成照样成功，等于交易绑定被整条绕过；客服那边是玩家投诉挖掘被打断后次数退回来了，背包里的铲子却少了一把，白赔一件道具。范围是 gsb/batch52-py-game-a-23 的 treasure_map_dig.py，类 TreasureMapDig，负责碎片持有与交易冷却、按服务器种子合成坐标、坐标先到先得、挖掘计时与每日次数。

公开接口：TreasureMapDig(*, server_seed=90210, dig_seconds=300, daily_limit=3, bind_cooldown_seconds=3600, max_maps=32, shovels=10)；grant_fragment(fragment_id, map_id, owner, tier, now)；trade_fragment(fragment_id, from_owner, to_owner, now)；fragments_for(map_id, owner)；compose(map_id, owner, now)；coordinate_for(map_id)；map_state(map_id)；bind_account(character, account)；set_luck(character, luck)；loot_for(tier, luck)；start_dig(map_id, character, now)；finish_dig(map_id, now)；interrupt(map_id, now)；daily_remaining(account, now)；shovels_left()；snapshot()；restore(state)；stats()。拒绝一律抛 TreasureError(code, detail)，时间参数是带时区的 ISO 字符串。

要修的行为：①grant_fragment 的档位只允许 1 到 3，查询不存在的图报 DIG_UNKNOWN，碎片 ID 重复报 DIG_DUPLICATE，空白 ID 或空白持有者报 DIG_INVALID。②fragments_for 只返回该图该持有者名下的碎片，按 ID 升序。③trade_fragment 只允许当前持有者操作，换人后记录绑定到期时刻为交易时刻加冷却秒数；冷却未过再次交易报 DIG_BOUND，非持有者操作报 DIG_INVALID。④compose 只认冷却已过的可用碎片，按下限取同档位四片，凑不出四片同档而总数够四片报 DIG_MIXED_TIER，可用碎片不足四片报 DIG_FRAGMENT_INSUFFICIENT；合成消耗掉那四片，重复合成同一张图报 DIG_DUPLICATE。⑤coordinate_for 由服务器种子与图 ID 决定，先算 (种子乘 31 加 ID 字符码之和乘 7) 对 25 取余，横坐标是余数对 5 取余，纵坐标是余数整除 5，同一张图恒定，换种子必须变。⑥同一坐标先到先得：先合成的图 claimed 与 first_claim 均为真，后到的图状态 contested、claimed 为假，对 contested 的图发起挖掘报 DIG_CONTESTED。⑦未显式 bind_account 的角色以自身名字作为账号；start_dig 只允许对已合成且处于 ready 的图发起，未合成报 DIG_NOT_READY，正在挖报 DIG_BUSY，空白角色名报 DIG_INVALID；发起时扣一把铲子、占一次当日次数，并给出 started_at 与 ready_at。⑧每日次数按账号计，同一账号下多个角色共用同一份额度，超出报 DIG_DAILY_LIMIT，铲子为零报 DIG_NO_SHOVEL，跨到第二天额度恢复。⑨finish_dig 必须等到 ready_at 才结算，提前结算报 DIG_NOT_READY，结算按档位与幸运查掉落表，结算后图状态转 dug，重复结算报 DIG_NOT_DIGGING。⑩interrupt 只对正在挖的图生效，取消本次挖掘，把当日次数和那把铲子一起退回，图回到 ready，非挖掘状态报 DIG_NOT_DIGGING。⑪掉落表：一档只有 gold，二档 gem 加 gold，三档在此之上再加 relic，幸运达到 5 且档位不低于 2 时补一件 relic，结果按名字升序。⑫stats 返回 granted、traded、composed、dug、interrupted、contested 六项，被拒的调用不计入。

硬约束：合成、发起挖掘、结算、打断共用一把锁，同一张图被多路协程并发发起挖掘时只能成功一次，铲子与当日次数都只扣一份；快照是深拷贝，含 version、fragments、maps、accounts、luck、daily、shovels、stats，恢复后碎片、坐标归属、挖掘会话与剩余额度与中断前一致，缺字段或 version 不是 1 报 DIG_SNAPSHOT_INVALID 且不动现有数据；每实例图数量、每日次数与铲子都是硬上限。

还有一处最容易做偏的地方单独点名：合成可用数量只能数冷却已过的碎片，手里三片可用加一片交易冷却中的碎片时不能按四片放行，冷却中的碎片要留在背包里不能消耗掉，等冷却结束才算数。

验收：python3 -m pytest -q tests 的 15 条用例全过；不得改测试、跳过或按固定输入写死；并发发起挖掘与重启用例自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 游戏、图形与多媒体
- sub: 游戏开发
- type: Bugfix
- module: treasure_map_dig
- typeName: TreasureMapDig
