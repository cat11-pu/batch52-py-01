# batch52-py-game-r-03

## 题面

晚高峰这周连出三起同类事故：线路一抖，观众端先卡两秒，接着缓冲被打空，恢复播放时时间轴还往回跳；有观众手动切清晰度，画面从切换点开始花屏，要等下一个关键帧才恢复；运维翻记录发现，缓冲只剩几百毫秒时播放器还在升码率，切完没两秒又卡死，切换失败的请求没有回退痕迹，同一请求还被重复提交多次。范围是 gsb/batch52-py-game-r-03 的 abr_switch_guard.py，类 AbrSwitchGuard，负责维护码率档位、按带宽与水位决策切换、把切换点对齐到关键帧。现有逻辑只按带宽挑档，水位、关键帧位置与各档时间基准都没参与，线上观感与录播回看都对不上。

公开接口：AbrSwitchGuard(*, buffer_floor_ms=1200.0, bandwidth_safety=0.85, keyframe_retention=128)；register_rendition(rendition_id, *, bitrate_kbps, width, height, fps=30.0, time_base=0)；renditions()；set_active(rendition_id)；active()；plan_switch(bandwidth_kbps, *, buffer_ms=None)；observe_keyframe(rendition_id, *, pts)；keyframe_index(rendition_id)；request_switch(rendition_id, *, at_pts)；pending_switch()；cancel_switch(*, reason="timeout")；on_frame(rendition_id, *, pts, duration_ms=40.0, keyframe=False)；on_render(played_ms)；buffered_ms()；stats()；snapshot()、restore(state)。拒绝统一抛 AbrError(code, detail)。

故障与边界：①档位编号须为非空字符串（空白视同空），码率与宽高为正整数，fps 为正有限数，time_base 为非负整数，否则报 ABR_INVALID_RENDITION；重复编号报 ABR_DUPLICATE_RENDITION；renditions 按码率升序、同码率按编号升序；未设当前档时 active 返回 None。②关键帧索引只由 observe_keyframe 写入，同一时刻只留一份且升序，超过 keyframe_retention 淘汰最早的，每次成功调用计入 keyframes，返回索引副本。③决策返回含 target、reason、upgrade、budget_kbps、buffer_ms 的 SwitchPlan，预算为 bandwidth_safety 乘带宽向下取整，取码率不超过预算的最高档；预算低于最低档取最低档、reason 记 floor；候选等于当前档 reason 记 hold；决策只给建议，不改当前档。④候选高于当前档时，水位不低于 buffer_floor_ms 才允许升档，reason 记 upgrade；水位低于下限保持当前档、reason 记 buffer_low；降档不受水位限制，reason 记 downgrade；upgrade 只在真正升档时为真。⑤带宽非正、非有限、非数值，或水位为负、非有限，一律报 ABR_INVALID_PLAN；一个档都没登记报 ABR_EMPTY_LADDER；成功决策计入 plans，失败不计。⑥request_switch 先校验档位再校验时刻，时刻须为非负整数；在目标档关键帧索引里取不晚于 at_pts 的最后一个关键帧作为切换点；at_pts 早于该档首个关键帧报 ABR_NO_KEYFRAME；目标等于当前档返回 current 且不建待切换；同目标同刻重复请求幂等返回、不重复计入 requests，换别的目标报 ABR_SWITCH_IN_PROGRESS。⑦切换点落在两个关键帧之间时必须回退到上一个关键帧，回退区间内的帧丢弃并计入 discarded，不许把切换点放在非关键帧上。⑧on_frame 只接受当前档或待切换目标的帧，其余报 ABR_NOT_ACTIVE；pts 须为非负整数、时长须为正有限数，同一档 pts 严格递增，任一条不满足报 ABR_INVALID_FRAME；返回含 accepted、switched、rendition、pts、out_pts。⑨首帧输出时间等于原始 pts 减该档 time_base；切换点上的关键帧到达即完成切换，active 更新、待切换清空、switches 加一；两档时间基准不同，跨档须按锚点重算输出时间戳，不许直接拼原始 PTS。⑩接受的帧把时长累进缓冲，on_render 按播放时长扣减且水位不为负；cancel_switch 清空待切换、保持旧档、cancels 加一，没有待切换报 ABR_NO_PENDING_SWITCH。⑪快照含 version、renditions、active、pending、keyframes、buffer_ms、timeline、last_raw、counters 九项，为深拷贝；恢复前逐项校验，结构不对报 ABR_SNAPSHOT_INVALID 且原状态不动；stats 固定返回 plans、requests、switches、cancels、discarded、keyframes、frames、restores 八个整数。

硬约束：on_frame、observe_keyframe、plan_switch 会被播放、列表解析与 ABR 线程同时调用，校验、计数与更新须在锁内完成，并发下 frames 与 keyframes 累计须与成功调用次数严格相等，快照不得读到半更新状态；同一目标同一时刻的切换请求重放多次只留一条记录；关键帧索引与缓冲计数都有硬上限，长播不得无界增长；重启后从快照恢复，当前档、待切换、索引、水位与计数必须一致，恢复后第一帧接上时间轴。

验收：python3 -m pytest -q tests 的 15 条用例必须全过，不得改测试、跳过或按固定输入写死；并发与重启恢复自行验证；只做本地实现，交付源码与测试输出。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 游戏、图形与多媒体
- sub: 音视频处理
- type: Bugfix
- module: abr_switch_guard
- typeName: AbrSwitchGuard
