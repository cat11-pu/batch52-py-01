# batch52-py-game-a-06

## 题面

商队护送玩法上线三天，客服单子堆起来了：有玩家把货拉到耐久归零还能在终点顺利交单、押金一分不少退回，运营看到结算单上却记成完成；也有护卫结算时拿到的分成比自己战斗统计里的伤害占比还低，几个常驻队伍直接退了队。财务对账时又发现一批工单里押金去向与赔付金额对不上，只能整批退回重算。范围是 gsb/batch52-py-game-a-06 的 caravan_escort_ledger.py，类 CaravanEscortLedger，负责商队状态、劫掠波次、护卫贡献与终点结算。

公开接口：CaravanEscortLedger(*, seed=20260101, deposit=100, grace_seconds=300, overtime_limit_seconds=1800, max_caravans=64)；wave_damage(segment_index)；create_caravan(caravan_id, owner, route, cargo_durability, now)；add_member(caravan_id, member)；mark_member_offline、mark_member_online(caravan_id, member, now)；advance(caravan_id, now)；record_damage(caravan_id, guard_id, amount, now)；resolve_wave(caravan_id, now)；contributions(caravan_id)；caravan(caravan_id)；deliver(caravan_id, now)；record_pause(start, end)；snapshot、restore、stats。拒绝一律抛 CaravanError(code, detail)，时间参数是带时区的 ISO 字符串。

要修的地方：①波次伤害只由种子和路段序号决定，公式为 ((seed * 17 + segment_index * 31) % 9 + 2) * 5，同种子同路段必须恒定，负序号拒绝；②创建商队扣押金，重复 ID、空路线、非正耐久分别拒，超出商队上限也要拒；③每段推进打开一波劫掠，劫掠者总血量是该路段伤害的三倍；④已有一波未结算时再次推进必须拒绝，不得叠加第二波；⑤无人防守时结算扣除该段货物伤害，耐久最低到 0；⑥护卫伤害累计到该波总血量即击退，货物不受损，repelled 标记置位；⑦contributions 按伤害降序、同伤害按护卫 ID 升序返回二元组序列；⑧终点结算毛额等于路长乘 100 再乘剩余耐久比向下取整；⑨超时按超出时限后每满 60 秒扣 2%，上限 50%，penalty_percent 取整数；⑩护卫分成按贡献占比向下取整，余数归商队所有者，分成加所有者份额必须等于实付；⑪全员离线超过宽限拒绝推进，成员重新上线后恢复；⑫同一商队重复交付只结算一次，返回原结果并带 duplicate 标记，托管余额不得二次变动，重复交付次数单独计数。

硬约束：推进、记录伤害、结算共用一把锁，并发推进同一商队只能有一个成功，另一个必须拿到明确错误码；快照是深拷贝，恢复后商队状态、贡献表、波次、暂停区间、结算记录与计数都要与中断前一致，非法结构抛 CARAVAN_SNAPSHOT_INVALID 且不动现存数据；交付幂等，重复调用不得二次记入交付数或改动托管余额；每实例商队数量有硬顶。stats 固定返回 caravans_created、waves、repelled、damage_applied、deliveries、failed、duplicate_deliveries、escrow_total 八个键，不多不少，其中 deliveries 与 failed 只计首次结算，duplicate_deliveries 单独计重复交付。

还有三处容易做偏的边界单独点名：耐久为 0 时抵达终点不能按“比例算出 0 报酬”继续走成功分支退还全额押金，而要按货物全损判失败并扣罚押金；超时折减要扣掉服务器停机维护的暂停区间，暂停时长不得计入 elapsed_seconds；护卫贡献要按命中存活目标的实际伤害累计，打在已倒下目标上的过量伤害不能算进分成。

验收：`python3 -m pytest -q tests` 的 15 条用例全过；不得改测试、跳过或按固定输入写死；并发与重启恢复自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 游戏、图形与多媒体
- sub: 游戏开发
- type: Bugfix
- module: caravan_escort_ledger
- typeName: CaravanEscortLedger
