# batch52-py-game-a-17

## 题面

公会频道的宴席投诉从周一排到周五。有玩家在宴席结束前几分钟入席，第二天上线发现增益还在，白拿了一整晚；有厨师连续交了三份同名菜，结算谢礼按三份发，账对不上；还有公会同时点了取消和到期结算，公会资金被退了两遍。范围是 gsb/batch52-py-game-a-17 的 banquet_feast_planner.py，类 BanquetFeastPlanner，管理宴席开席、菜位、全桌增益与到期结算。

公开接口：BanquetFeastPlanner(*, slot_count=6, duration_seconds=1800.0, base_cost=1200, refund_per_minute=20, gift_per_dish=30)；set_guild_funds(guild_id, amount)；guild_funds(guild_id)；open_banquet(*, guild_id, host_id, now)；banquet(guild_id)；add_dish(*, guild_id, slot_index, dish_name, quality, contributor, now)；slot_view(guild_id)；buff_table(guild_id)；join(*, guild_id, player_id, buff_seconds, now)；buff_grant(guild_id, player_id)；buff_remaining(guild_id, player_id, *, now)；cancel(*, guild_id, now)；settle(*, guild_id, now)；contributor_gifts(guild_id, contributor)；snapshot()；restore(state)；stats()。拒绝一律抛 BanquetError(code, detail)。

要修的地方：①开席先扣公会资金，余额不足报 BANQUET_INSUFFICIENT_FUNDS，存续期间重复开席报 BANQUET_ALREADY_OPEN，且不得二次扣款，开席结果要带回宴席编号、主办人、起止时刻、成本与菜位总数；②菜位数量固定，槽位越界、品质不在 1 到 5、菜名或贡献者为空都报 BANQUET_INVALID_DISH，被拒的菜不得占用任何槽位；③同一菜位已有菜时报 BANQUET_SLOT_TAKEN，并发加菜同一菜位只能成功一次，其余请求必须收到明确拒绝而不是覆盖前一道菜；④同名菜品只按最高品质进入全桌增益表，低品质那份不得覆盖高品质，增益表按菜名去重后返回；⑤入席时按当前增益表求和给 power，增益截止取个人时长与宴席结束时刻的较小值，宴席只剩一分钟时入席不能把增益写到宴席结束之后；⑥同一玩家重复入席报 BANQUET_ALREADY_JOINED，宴席结束、取消或结算后入席报 BANQUET_CLOSED，失败不得留下增益记录；⑦取消按剩余整分钟乘以 refund_per_minute 退公会资金，退款不得超过开席成本，重复取消返回零且不得重复入账；⑧到期结算按去重后的菜名发放谢礼，同名的多份贡献只算一次，贡献者礼物计数不得按提交份数累加，结算结果要带回去重菜名数与礼物总量；⑨结算与取消必须互斥，状态与资金在锁内一次判定，同一条宴席的资金只能退一次，谢礼也只能发一次；⑩结算幂等，重复调用返回同一份结算结果且不再记账，未到期结算报 BANQUET_NOT_DUE，宴席不存在报 BANQUET_UNKNOWN；⑪buff_remaining 到期或宴席取消后返回零，不能出现负数或继续增长；⑫快照深拷贝，含 version、banquets、funds、sequence、stats，恢复非法结构报 BANQUET_SNAPSHOT_INVALID 且现网状态不动。

硬性约束：开席、加菜、入席、取消与结算可能并发，菜位占用、资金余额、状态迁移和贡献表必须持同一把锁，八路并发下资金与菜位不得错乱；进程重启后未结算宴席的菜位、入席记录、资金与统计要从快照原样恢复，并能继续加菜或结算；菜位数量与退款上限都是硬约束，任何路径都不得把资金退成负数或超发，重复提交也不能让同一道菜占两个位置。

验收：python3 -m pytest -q tests 的 15 条测试必须全过；不得修改测试、跳过用例或针对固定输入写死；并发与重启场景自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 游戏、图形与多媒体
- sub: 游戏开发
- type: Bugfix
- module: banquet_feast_planner
- typeName: BanquetFeastPlanner
