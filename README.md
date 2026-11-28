# batch52-py-game-a-04

## 题面

坐骑耐力系统上线一周，竞速榜前十名的成绩比旧纪录快了近四成，赛马场里还出现了同一位玩家在一天之内刷了十几轮训练的情况。喂养冷却也被绕过，有玩家在同一个时间戳上连喂十几包饲料。范围是 gsb/batch52-py-game-a-04 的 steed_stable_ledger.py，类 SteedStableLedger，坐骑按骑行秒数扣耐力，耐力耗尽强制下马，喂养有按服务器时间的冷却并按饲料品质恢复耐力，训练按次给经验但有每日上限且逐次递减。坐骑栏位是硬上限，放生返还部分培养资源，状态需要快照恢复。公开接口：SteedStableLedger(*, max_steeds=6, max_stamina=100, feed_cooldown_seconds=60, daily_train_cap=5, release_refund_ratio=0.5)；acquire(steed_id, *, quality=1, stamina=None, now)；mount(steed_id, *, now)；dismount(steed_id)；ride_tick(steed_id, seconds, *, now)；feed(steed_id, fodder_quality, *, now)；train(steed_id, *, now)；release(steed_id)；steed_view(steed_id)；stable()；snapshot()；restore(state)；stats()。要修的地方：①骑行位移按秒折算，速度为品质乘 5，耐力消耗等于秒数，返回位移、剩余耐力与是否仍在骑乘；②本次 tick 所需耐力超过当前剩余时，本 tick 只按剩余耐力折算可移动距离并立刻下马，不得先把耐力扣到 0 再按满速发完整个 tick 的位移、留到下一 tick 才下马；③耐力为 0 上马抛 STEED_EXHAUSTED，未上马骑行抛 STEED_NOT_MOUNTED，重复上马抛 STEED_ALREADY_MOUNTED；④喂养按服务器时间冷却，冷却内抛 STEED_FEED_COOLDOWN，饲料品质 1、2、3 分别恢复 10、20、30 点，恢复后不得超过 max_stamina；⑤训练每次给经验，当日第 1 到第 5 次依次为 20、16、12、8、4，超每日上限抛 STEED_TRAIN_CAP；⑥训练日切按 UTC 自然日，不得用本地时区判断，否则跨时区玩家一天能刷出两轮训练；⑦放生返还按实际投入折算，返还的饲料与经验都不得超过总投入，骑乘中放生抛 STEED_MOUNTED，放生后档案清除并腾出栏位；⑧栏位超过 max_steeds 抛 STEED_STABLE_FULL，重复登记抛 STEED_ALREADY_EXISTS，品质、耐力、编号非法抛 STEED_INVALID_REQUEST；⑨steed_view 返回坐骑编号、品质、耐力、上限耐力、累计经验、是否骑乘、下次可喂养时刻与当日训练次数，stable 按编号升序返回全部坐骑，未知坐骑抛 STEED_UNKNOWN；⑩快照含 version、steeds、mounted、training、stats，非法结构抛 STEED_SNAPSHOT_INVALID 且现网不动，stats 固定返回 acquired、mounted、dismounted、ridden_seconds、feed、train、released、restores；⑪喂养与训练共用一把锁，同一次冷却窗口内只能成功喂养一次。硬约束：同一坐骑的训练并发进不来，八路并发训练最多只有每日上限那么多次成功，其余全部按上限拒绝，经验总额不许多记；重启恢复后耐力、骑乘状态、当日训练次数与冷却截止都要与中断前一致，恢复后不能凭空多出一次训练。赛事运营的复测方式是把一匹满耐力坐骑与一匹只剩几点耐力的坐骑放在同一段直道上各跑一次，两段位移必须与各自耐力对得上。验收：python3 -m pytest -q tests 的 15 条用例必须全过；不得改测试、跳过或按固定输入写死；并发与重启恢复自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 游戏、图形与多媒体
- sub: 游戏开发
- type: Bugfix
- module: steed_stable_ledger
- typeName: SteedStableLedger
- file: steed_stable_ledger.py
