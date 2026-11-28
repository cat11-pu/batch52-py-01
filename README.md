# batch52-py-game-a-13

## 题面

词条重铸一上线，论坛就炸了：有玩家锁了两个暴击槽去重铸，出图后发现装备上两条暴击并存，面板爆伤叠到设计上限之外；有人预览完关掉界面，第二天拿同一张预览回执又免费出了一次完全一样的结果；还有跨时区玩家发现在自己这边刚过零点，重铸费用本该重置，客户端却还是按上一档收费。改动落在 gsb/batch52-py-game-a-13 的 stat_reforge_guard.py，对外类是 StatReforgeGuard。

装备有固定数量的词条槽，每槽一个词条类型，类型取自配置池；锁定槽在重铸时不被替换，但会按锁定数量加收材料，锁定数量有上限。费用随当日重铸次数线性递增，日切后回到基准价。预览只生成候选、不落库，确认必须带预览返回的一次性令牌，令牌与装备绑定。

公开接口保持现有签名：StatReforgeGuard(*, slot_count=4, max_locked=2, pool=("crit", "haste", "mastery", "versatility", "stamina"), base_cost=100, step_cost=50, lock_cost=30, tz_offset_minutes=480)；create_equipment(equipment_id, stats=None)；grant_shards(equipment_id, n) 与 shards_of(equipment_id)；lock(equipment_id, slot_index) 与 unlock(equipment_id, slot_index)；locked_slots(equipment_id)；day_key(at)；cost_for(equipment_id, at)；reforge_count_today(equipment_id, at)；preview(equipment_id, *, at, seed=None) 返回 ReforgePreview；confirm(equipment_id, token) 返回 ReforgeRecord；rollback(equipment_id)；stats_of(equipment_id)；history(equipment_id)；purge_tokens(at)；snapshot() 与 restore(state)。ReforgePreview 携带 token、equipment_id、locked_slots、candidates、cost_shards、day；ReforgeRecord 携带 equipment_id、day、before、after、locked_slots、cost_shards、sequence。

要修的行为如下。一、slot_count 必须为正，max_locked 不得大于 slot_count，否则抛 ReforgeError，错误码 INVALID_CONFIG。二、锁定与解锁的槽位下标必须在 0 到 slot_count 减一之间，越界抛 INVALID_SLOT；重复锁定抛 LOCK_DUPLICATE，超过 max_locked 抛 LOCK_LIMIT，且既有锁定集合不变。三、locked_slots 按升序返回。四、单次费用为 base_cost 加 step_cost 乘当日已重铸次数，再加 lock_cost 乘锁定数量。五、日切按配置的本地时区计算，day_key 返回 local 日期字符串，跨日后 count 归零、费用回到底价。六、候选数量等于未锁定槽数量，按未锁定槽下标升序一一对应。七、候选必须排除锁定槽已有的词条类型：锁定两个暴击槽后重铸，候选里不得再出现暴击，只能在未锁定槽之间去重是不够的，否则装备出现两条同类型词条、属性叠加突破设计上限，这是本期最严重的线上问题。八、同一装备、同一 seed、同一锁定集合重复预览必须得到完全相同的候选序列，结果按令牌种子可复现。九、确认必须带令牌：未知令牌抛 TOKEN_UNKNOWN，令牌已经被用过抛 TOKEN_CONSUMED，令牌不能跨装备使用；令牌签发后只在当日有效，purge_tokens 清理过期令牌并返回条数，旧令牌不得反复取用同一结果。十、确认时材料不足抛 INSUFFICIENT_SHARDS，装备词条与锁定集合都不动。十一、确认成功后按候选写入未锁定槽，锁定槽原值保留，并记入 history，记录里带重铸前后词条、锁定集合、消耗与序号。十二、rollback 恢复最近一次确认前的词条并返回恢复结果，没有可回退记录时抛 NOTHING_TO_ROLLBACK。

硬约束：同一装备的预览与确认要串行，并发确认同一令牌只能成功一次，材料只能扣一次；日切按本地日判定，不能出现按 UTC 切日而费用表按本地日、跨时区玩家一天刷两轮低价重铸的口子。快照要能恢复词条、锁定集合、材料、当日计数、令牌与历史，恢复后继续重铸的结果与未中断时一致，非法结构抛 SNAPSHOT_INVALID 且不改原状态。验收按 python3 -m pytest -q tests 执行，15 条必须全过，不得改测试、跳过或按固定输入写死；并发确认与重启恢复自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 游戏、图形与多媒体
- sub: 游戏开发
- type: Bugfix
- module: stat_reforge_guard
- typeName: StatReforgeGuard
