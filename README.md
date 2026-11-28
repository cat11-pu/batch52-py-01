# batch52-py-game-b-21

## 题面

直播打包器这两天整段整段地拒收编码器输出，日志里只有一句 DTS 非单调，B 帧密集的分段成片被退回，值班同学临时把 B 帧数量压到 0 才勉强推流，画质和码率一起塌了。回放抓包能看到三段 B 帧连着排在一起时，后两帧拿到了同一个解码时间戳，打包器直接判整段非法；切到开放 GOP 之后，段首那几个还没有参考帧的 B 帧也没被标记成可丢弃，播放器在接缝处花屏。范围是 gsb/batch52-py-game-b-21 的 gop_structure_planner.py，类 GopStructurePlanner，负责把一条帧序列规划成 GOP、标出每帧的类型与层级并给出解码时间戳偏移，供打包器排序、切片和丢帧使用。

公开接口：GopStructurePlanner(keyframe_interval=60, max_b=0, pyramid_depth=1, ref_frames=2, closed_gop=True)；configure(*, keyframe_interval=None, max_b=None, pyramid_depth=None, ref_frames=None, closed_gop=None)；effective_depth()；gop_starts(frame_count, segment_starts=())；gop_bounds(frame_count, segment_starts=())；gop_index(index, frame_count, segment_starts=())；frame_type(index, frame_count, segment_starts=())；frame_types(frame_count, segment_starts=())；reorder_level(index, frame_count, segment_starts=())；dts_offset(index, frame_count, segment_starts=())；plan(frame_count, segment_starts=()) 返回 FramePlan(index, frame_type, level, dts, gop, disposable)；stats()；snapshot()；restore(state)；reset()。参数非法一律抛 GopStructureError(code)，错误码要能区分配置非法、参数越界与快照损坏。

故障与边界：①每个分段起点必须是 IDR，并在该帧处立刻关闭上一个 GOP，紧跟其后的帧要按新 GOP 重新排布，不能沿用上一段的 B 帧层级与计数；②没有场景切换时也要按 keyframe_interval 插 IDR，GOP 时长到点即断开，任何一段都不允许超过配置的帧数；③GOP 内 I 帧之后按 max_b 个 B 帧接一个 P 帧循环排布，max_b 为 0 时只排 I 与 P，帧类型取 I、B、P 三个字母，不能凭空补 B；④B 帧层级从 1 起逐级加深，深层 B 帧需要的参考帧超过 ref_frames 时必须降层级，宁可少一层也不能静默超限；⑤DTS 偏移从 0 起逐帧推进，I 帧与 P 帧每帧推进 1，层级为 L 的 B 帧推进 1 加 L，任何相邻两帧都不得得到同一个偏移；⑥开放 GOP 中位于首个 P 帧之前、还没有可用参考的 leading B 帧要标记 disposable，封闭 GOP 则一帧都不能丢；⑦分段起点重复要去重并按升序处理，乱序或重复传入都不得改变最终帧类型；⑧frame_count 为 0 返回空计划而不是报错，为负数必须报错；⑨索引越界、分段起点为负或不小于 frame_count 都要报错，不能悄悄夹到边界，keyframe_interval 小于 1、max_b 为负、pyramid_depth 或 ref_frames 小于 1 都算配置非法；⑩计划要逐帧覆盖 0 到 frame_count 减 1，索引连续不缺项，同一帧重复规划结果一致；⑪stats 给出帧数、GOP 数、B 帧数、IDR 数与最大 DTS，键名为 frames、gops、b_frames、idr_frames、max_dts，重配置后旧统计清零；⑫快照可序列化，恢复后同一输入重放出的帧计划与统计逐字段一致。

硬约束：规划与重配置共用同一把锁，并发调用时任何一方只能看到一份完整配置，不能读到改到一半的参数，也不能让两次规划共用同一份中间状态；快照必须是深拷贝，恢复后配置、上一次计划与计数都在，且不与原实例共享可变结构，进程重启后靠它接着出片；同一配置同一输入的规划结果必须稳定可重放，不得依赖字典遍历顺序、内存地址或当前时间。单次规划帧数上限十万，超出直接报错，不允许截断成半份计划后继续下发。

验收：python3 -m pytest -q tests 15 条必须全过；不得改测试、跳过或按固定输入写死；并发与重启自行验证；只做本地实现，不引入外部依赖。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 游戏、图形与多媒体
- sub: 音视频处理
- type: Bugfix
- module: gop_structure_planner
- typeName: GopStructurePlanner
