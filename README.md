# batch52-py-game-a-11

## 题面

排位服这两周最能收到的客诉就是连段打不出来：玩家录屏里明明在收招前按出了下一段，角色却停手回站，第三段重击直接打空；同一套连招在 20ms 延迟的机器上很稳，一到 120ms 就大面积失败，赛后统计里高延迟分段的连段完成率只剩低延迟的一半。客服已经把三段连招的录屏和按键时间戳打包给了我们，帧号都在，能逐帧对上。问题出在 gsb/batch52-py-game-a-11 的 combo_chain_guard.py，对外类是 ComboChainGuard，它按帧序号驱动整套连段状态机。

连段配置用 ComboSegment(stage, name, startup, active, recovery, cancel_open, cancel_close, damage) 描述，单段总帧数等于 startup、active、recovery 之和；取消窗口是相对段起点的闭区间 [cancel_open, cancel_close]。输入由 BufferEntry(frame, intent) 承载，frame 是玩家按下那一帧的序号，不是到达服务端的帧号，这个区别是整套判定的基础。

公开接口保持现有签名：ComboChainGuard(segments, *, buffer_capacity=8, buffer_max_age=12, max_multiplier=250, multiplier_step=25, cooldown_frames=30)；push_input(frame, intent="attack") 返回 BufferEntry；advance(frames=1)；current_frame()；try_chain(input_frame) 返回 ChainResult(success, stage, reason, consumed_frame, multiplier)；in_cancel_window(frame=None)；current_stage()；current_segment()；segment_frame()；multiplier()；break_chain()；in_cooldown()；cooldown_remaining()；register_hit(frame=None)；settle_damage()；buffer_snapshot()；snapshot() 与 restore(state)。

要修的行为如下。一、输入帧必须落在 0 到当前帧之间，否则抛 ComboError，错误码 INPUT_FRAME_INVALID。二、空闲且不在冷却时以输入帧作为段起点开段，reason 为 started；段内成功接续 reason 为 chained，consumed_frame 等于输入帧。三、取消窗口按段起点加 cancel_open 到段起点加 cancel_close 计算，窗口外接续返回 outside_cancel_window 且当前段不变；已在最后一段再要接续返回 no_next_stage。四、倍率为 100 加上 multiplier_step 乘以段数减一，超过 max_multiplier 就取上限。五、断连清回空闲、按 cooldown_frames 进入按帧计的冷却并返回剩余帧数，冷却期间 try_chain 返回 cooldown。六、缓冲容量固定，满时淘汰最旧一项；advance 还要清掉帧龄超过 buffer_max_age 的条目。七、接续判定必须按输入携带的帧序号回溯：玩家在取消窗口最后一帧按下、因网络延迟晚一帧才到，仍要算作窗口内接续并成功，不能按到达帧或当前帧判断，否则高延迟玩家连段成功率显著偏低，这正是本次事故的主因。八、命中以服务端确认为准，register_hit 只在段的 [startup, startup+active) 帧窗内结算，单次伤害为 damage 乘以当前倍率再除以 100 向下取整，窗口外返回 0。九、结算倍率必须使用封顶后的值，倍率上限不能只作用在展示上，否则高段数伤害继续增长，数值组已经预警。十、缓冲满时不得丢掉仍在窗口内的起手键，淘汰依据是帧龄而不是插入顺序。十一、advance 把段推进到总帧数后自动回空闲，倍率归零。十二、buffer_snapshot 按帧序号升序返回缓冲内容，恢复之后的顺序也要一致，方便逐帧比对录屏。

硬约束：advance、try_chain、push_input 会被网络线程与渲染线程并发调用，同一帧输入只能生效一次，状态推进必须原子；快照要能在重连后完整恢复段数、帧号、缓冲内容与已结算伤害，恢复后继续推进的结果与未中断时一致，非法结构抛 SNAPSHOT_INVALID 且不改原状态；缓冲容量与冷却帧数是硬上限，任何路径都不得突破。验收按 python3 -m pytest -q tests 跑，15 条必须全过，不得改测试、跳过或用固定输入写死；并发与重连恢复自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 游戏、图形与多媒体
- sub: 游戏开发
- type: Bugfix
- module: combo_chain_guard
- typeName: ComboChainGuard
