# batch52-py-game-a-01

## 题面

农场活动上线后的第一周，客服台同时压了两类工单：一批玩家说自己挂机三天回来，地里的作物还在，收成还翻了一倍；另一批玩家说自己辛苦种的一片地，一夜之间被同一个人偷得只剩空地，产量只剩平时的零头。工单里还提到一个共性：同一块地在活动期内会被反复复用，上一季残留的浇水次数与偷取记录直接串到了新播的作物上。范围是 gsb/batch52-py-game-a-01 的 crop_plot_cycle_guard.py，类 CropPlotCycle，按地块维护空闲、生长、成熟、枯萎四种状态，并以服务器时间记账。地块数量、浇水次数、访客偷取次数都有硬上限，参数不合法或越界一律抛 CropPlotError(code, detail)。公开接口：CropPlotCycle(*, max_plots=8, grow_seconds=120, water_boost_seconds=30, max_waterings=3, min_grow_seconds=10, wither_window_seconds=180, base_yield=10, steal_amount=3, max_steals_per_day=2)；plant(plot_id, crop, *, owner, now)；water(plot_id, *, now)；status(plot_id, *, now)；harvest(plot_id, *, now)；steal(plot_id, visitor, *, now)；clear_withered(plot_id, *, now)；offline_advance(account, *, now)；plots(owner=None)；snapshot()；restore(state)；stats()。要修的地方：①播种后地块进入生长态，成熟时刻一次记死为播种时刻加 grow_seconds，此后不随查询时间漂移；②浇水每次把成熟时刻提前 water_boost_seconds，次数上限 max_waterings，超出抛 CROP_WATER_LIMIT；加速后成熟时刻不得早于播种时刻加 min_grow_seconds，否则连浇三次会把成熟时刻推到播种之前；③成熟后超过 wither_window_seconds 判枯萎、剩余产量归零，枯萎窗口从成熟时刻起算，不能从玩家最后一次上下线的时刻起算；④收获取走该地块全部剩余产量并把地块回到空闲，未成熟抛 CROP_PLOT_NOT_MATURE，枯萎抛 CROP_PLOT_WITHERED；⑤访客偷取按固定份量扣减，剩余不足则取剩余，偷取额度按访客加地块加自然日三者记账，同一访客换一块地必须重新计额度，不能全服共用一个计数器，超限抛 CROP_STEAL_LIMIT；⑥剩余产量被偷到 0 后地块回到空闲，主人再收获按未成熟处理；⑦clear_withered 清掉枯萎地块返回 True，对非枯萎地块返回 False；⑧plant 校验地块号、作物名、owner 与时间，非法抛 CROP_INVALID_REQUEST，在册地块数超过 max_plots 抛 CROP_PLOT_LIMIT；⑨offline_advance 按服务器时间补算某账号名下所有地块并返回地块号到状态的映射，补算本身不产生产量；⑩snapshot 返回含 version、plots、steals、stats 的深拷贝，restore 遇到结构不对抛 CROP_SNAPSHOT_INVALID 且现网状态一条不改；⑪stats 固定返回 planted、watered、harvested、stolen、cleared 五个计数。硬约束：同一地块上的收获、偷取与枯萎清理必须在同一把地块锁内结算，主人收获与访客偷取并发时，两边拿到的产量之和不得超过一次成熟的产量，不允许各自按满产量结算；快照恢复后各地块的状态、剩余产量、浇水次数与访客额度必须与中断前一致。客服把复现路径写得很清楚：播种、连浇三次、隔一天上线、再换一个账号连偷两次，这四步必须都能得到与口径一致的结果。验收：python3 -m pytest -q tests 的 15 条用例必须全过；不得改测试、跳过或按固定输入写死；并发与重启恢复自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 游戏、图形与多媒体
- sub: 游戏开发
- type: Bugfix
- module: crop_plot_cycle_guard
- typeName: CropPlotCycle
- file: crop_plot_cycle_guard.py
