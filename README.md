# batch52-py-game-a-12

## 题面

强化活动上线第三天，客服就收到两类互相矛盾的工单：一类说保护符用了跟没用一样，12 级装备照样碎、等级照样掉；另一类说同一笔强化请求重发一次，金币和材料被扣了两遍，背包里的强化石对不上账。还有玩家发现换一把武器继续强化，保底次数像是从上一把继承过来的，连着两把都吃满保底。改动落在 gsb/batch52-py-game-a-12 的 gear_enhance_ledger.py，对外类是 GearEnhanceLedger。

强化等级 0 到 15，成功率按等级段查表：0 到 2 级 95，3 到 5 级 80，6 到 8 级 60，9 到 11 级 40，12 到 14 级 20；幸运值直接加在成功率上，总和超过 100 按 100 算，幸运本身按 luck_max 封顶。单次消耗金币 100 加 40 乘当前等级，材料为 1 加等级整除 5。失败后果分段：0 到 5 级不掉级，6 到 9 级掉一级，10 到 11 级掉两级，12 级以上碎装、等级归零并置 broken；保护符在失败时消耗一个，同时免除降级与碎装，等级保持不动。

公开接口保持现有签名：GearEnhanceLedger(*, luck_max=20, pity_threshold=4, rates=None)；register_equipment(equipment_id, *, level=0)；set_luck(equipment_id, luck) 与 luck_of(equipment_id)；grant_materials(equipment_id, *, gold=0, shards=0)；grant_charm(equipment_id, n=1)；enhance(equipment_id, request_id, *, use_charm=False, roll=None) 返回 EnhanceResult；preview(equipment_id, *, use_charm=False, luck=None) 返回 EnhancePreview；record_for(request_id)；history(equipment_id)；level_of(equipment_id)；pity_count(equipment_id)；inventory(equipment_id)；charm_count(equipment_id)；is_broken(equipment_id)；snapshot() 与 restore(state)。EnhanceResult 携带 request_id、equipment_id、level_before、level_after、success、roll、rate、forced、charm_consumed、broken、pity_after；EnhancePreview 携带 equipment_id、level、base_rate、effective_rate、downgrade_steps、break_possible、gold_cost、shard_cost、pity_count。

要修的行为如下。一、掷点 roll 取值 0 到 99，严格小于有效成功率判成功，越界抛 INVALID_ROLL。二、保护符要覆盖碎装与降级两条失败路径：12 级强化失败且携带保护符时，不能先命中碎装分支就直接返回，必须在失败时消耗保护符并同时免除碎装与降级，否则付费道具形同虚设，这一条是本期工单的主因。三、保护符使用请求但库存为零时抛 NO_CHARM，等级与材料都不动。四、保底计数按装备累计，达到 pity_threshold 后下一次强制成功，forced 置真且 roll 如实记录，成功后保底清零；保底不得按账号累计，换装备不能继承别人的计数。五、材料扣除与掷点必须按 request_id 幂等：同一请求重放返回字段完全相同的记录，不得二次扣金币材料，也不得新增历史条目。六、材料不足抛 INSUFFICIENT_MATERIALS，且不扣任何资源、不生成记录。七、未知装备抛 UNKNOWN_EQUIPMENT，已到 15 级再强化抛 LEVEL_MAX。八、preview 只读不落库，返回当前等级、基础成功率、有效成功率、掉级步数、是否可能碎装、金币与材料消耗、当前保底计数。九、有效成功率等于基础成功率加幸运值，上限 100；幸运值超过 luck_max 时按上限存储，preview 与 enhance 必须使用同一个有效成功率。十、history 按请求发生顺序返回，record_for 能按 request_id 取回原记录，未出现过返回 None。十一、快照要能完整恢复等级、保底、保护符、材料与历史，恢复后继续强化的结果与未中断时一致，非法结构抛 SNAPSHOT_INVALID 且不改原状态。

硬约束：同一装备的强化请求要串行处理，并发提交时材料只能扣一次、等级只能前进或后退一次，不得出现两次结算；不同装备之间互不阻塞。request_id 幂等与保底计数是硬语义，重试与重放都不得改变已记录的结果。资源扣减与等级变更在同一事务内完成，失败要么全不动要么全生效。验收按 python3 -m pytest -q tests 执行，15 条必须全过，不得改测试、跳过或按固定输入写死；并发重放与重启恢复自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 游戏、图形与多媒体
- sub: 游戏开发
- type: Bugfix
- module: gear_enhance_ledger
- typeName: GearEnhanceLedger
