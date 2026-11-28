# batch52-py-game-a-21

## 题面

远征派遣上线后，运营连着收到两类单子：有联盟把队伍派出去一分钟就点召回，奖励照拿，等任务原定时间到了又收到一份结算，同一趟远征被记了两笔收益；另一类是有玩家把疲劳值堆得很高，成功率面板依旧显示满格，任务次次成功，排行榜上一天刷出十几趟。范围是 gsb/batch52-py-game-a-21 的 expedition_dispatch_ledger.py，类 ExpeditionDispatchLedger，负责派遣登记、疲劳累积与恢复、按种子判定的任务结果、召回结算与快照恢复。

公开接口：ExpeditionDispatchLedger(*, seed=4174, max_active=3, recall_tokens=2, max_fatigue=50)；mission_roll(mission_id)；preview_chance(party)；success_chance(mission_id)；dispatch(mission_id, party, duration_seconds, reward, now)；mission(mission_id)；active_missions()；hero_busy(hero)；fatigue(hero)；rest(hero, minutes)；complete(mission_id, now)；recall(mission_id, now)；snapshot()；restore(state)；stats()。拒绝一律抛 ExpeditionError(code, detail)，时间参数是带时区的 ISO 字符串。

要修的行为：①同一 mission_id 只能登记一次，重复派遣报 EXPEDITION_DUPLICATE；空标识、空队伍、队伍内重名、时长不在 1 到 7200 秒、奖励非正报 EXPEDITION_INVALID。②正在执行任务的英雄不能被另一趟任务占用，重复占用报 EXPEDITION_HERO_BUSY；同时进行中的任务数受 max_active 硬顶，超出报 EXPEDITION_CAPACITY。③成功率为 80 减去队伍中疲劳最高者的疲劳乘 2，下限 5、上限 95；疲劳堆到高位时成功率必须继续下降，不能恒定成功。④mission_roll 只由种子与任务标识决定，公式为 (seed*31 + 标识长度*17 + 标识字符码之和) % 100，同种子同标识恒定，不同标识不得同值。⑤派遣时按 3 加时长整除 600 增加每位队员疲劳，疲劳不超过 max_fatigue；疲劳只在休息时下降，任务进行中不得因为时间流逝而自行回落。⑥complete 只在该任务到点后结算，未到点报 EXPEDITION_NOT_DUE 且不改动任何状态；已结算任务重复调用返回原结果并带 duplicate 标记，奖励不得二次发放。⑦结算按冻结的成功率与 roll 判定，roll 小于成功率记 succeeded 并发放奖励，否则记 failed 且一分不发，两种情况下队员都要立即释放。⑧召回按已进行时长给部分奖励，金额为奖励乘已进行秒数整除总时长；对已结束或已召回的任务再召回报 EXPEDITION_NOT_ACTIVE；每次召回消耗一张召回令，没有召回令报 EXPEDITION_NO_TOKEN；召回即终止任务，任务状态转为 cancelled，队员立即释放，到期后不得再结算一次。⑨rest 每点分钟降一点疲劳，最低到 0，负数分钟报 EXPEDITION_INVALID，忙碌英雄不能休息并报 EXPEDITION_HERO_BUSY。⑩active_missions 按完成时刻与任务标识升序返回运行中的任务；未知任务在 mission、success_chance、complete、recall 一律报 EXPEDITION_UNKNOWN。⑪stats 返回 dispatched、succeeded、failed、recalled、reward_paid、recall_reward_paid、rest_points 七项，被拒的调用不计入。

硬约束：派遣、结算、召回共用一把锁，同一 mission_id 在多路网络协程并发派遣时只能成功一次，英雄占位与疲劳累加不能重复生效；快照是深拷贝，含 version、missions、fatigue、tokens_left、stats，恢复后任务状态、疲劳、召回令余量与计数与中断前一致，缺字段或 version 不是 1 报 EXPEDITION_SNAPSHOT_INVALID 且不动现有数据；每实例召回令与在途任务数都是硬上限，拒绝时不得留下半条记录。

还有两处容易做偏的地方单独点名：召回发生在任务剩余最后一分钟时，已经按比例发过部分奖励的任务必须立刻作废，原定完成时刻到达后 complete 只能返回作废状态，不能再发一笔；英雄在任务进行中不进入疲劳恢复计时，只有明确调用 rest 才降疲劳。

验收：python3 -m pytest -q tests 的 15 条用例全过；不得改测试、跳过或按固定输入写死；并发派遣与重启恢复自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 游戏、图形与多媒体
- sub: 游戏开发
- type: Bugfix
- module: expedition_dispatch_ledger
- typeName: ExpeditionDispatchLedger
