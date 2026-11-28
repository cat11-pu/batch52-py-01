# batch52-py-game-b-23

## 题面

老胶片转数字之后，画面每隔几帧就整体亮一下，剪辑师在调色台上看得眼睛疼；片头淡入本来该从黑慢慢亮起来，却被修正器一把抹平成灰，导演直接退了片；夜景镜头又被提亮成白天，暗部细节全丢。值班同学试过把平滑系数调大，闪烁是小了一些，可每换一段素材开头仍然要暗两帧再缓过来；调色台也反馈夜景被抬到中间调，天空蓝不回去。范围是 gsb/batch52-py-game-b-23 的 deflicker_gain_tracker.py，类 DeflickerGainTracker，负责按帧均值亮度算出修正增益，交给调色节点逐帧乘上去，既要压掉灯管和快门造成的曝光抖动，又不能动导演刻意做出来的曝光变化。

公开接口：DeflickerGainTracker(ema_alpha=0.2, min_gain=0.5, max_gain=4.0, fade_window=3, min_pixels=64, black_luma=8.0)；configure(*, ema_alpha=None, min_gain=None, max_gain=None, fade_window=None, min_pixels=None, black_luma=None)；add_frame(frame_index, mean_luma, pixel_count)；target_luma()；set_target(value)；clear_target()；gain_for_frame(frame_index)；is_fade(frame_index)；frame_count()；samples()；stats()；snapshot()；restore(state)；reset()。参数非法抛 DeflickerError(code)，每帧决策用 FrameGain(frame_index, gain, ratio, fade, skipped) 记录。

故障与边界：①首帧增益必须直接取目标与当前均值之比，不能从 0 开始做指数平滑，否则每段素材开头都会先黑一下再亮起来；②目标亮度取参与统计帧的中位数，偶数个取中间两个的平均，外部用 set_target 指定后以指定值为准，clear_target 之后恢复按中位数取值；③增益按 ema_alpha 做指数平滑，平滑结果还要夹在 min_gain 与 max_gain 之间；④增益上下限要拦住过度修正，夜景不能被提亮成白天，过曝也不能被压成灰；⑤连续 fade_window 个帧间变化同为正或同为负时视为主动淡变，这一段暂停修正并返回 1.0；⑥黑场帧，也就是均值不超过 black_luma 的帧，不参与中位数与平滑，直接返回 1.0；⑦像素数少于 min_pixels 的帧同样剔除，不能把缩略图或遮幅帧算进统计；⑧淡变与黑场帧要分别计数，stats 的键名为 frames、corrected、skipped_fade、skipped_dark、skipped_small、median，samples 返回参与统计的均值列表，frame_count 返回已接收帧数，gain_for_frame 取回已记录的增益；⑨帧号为负、均值非有限数或小于 0、像素数为负都要报错，错误码要能区分帧参数非法、配置越界与快照损坏；ema_alpha 超出 0 到 1、min_gain 大于 max_gain、fade_window 或 min_pixels 小于 1 都算配置非法；⑩reset 清空样本、增益状态与统计，但保留配置；⑪快照可序列化，恢复后样本、平滑状态、外部目标与统计都在；⑫同一批帧重复回放得到逐帧相同的增益序列。

硬约束：add_frame 会被解码协程并发调用，样本追加、中位数更新与统计计数必须在同一把锁内完成，不能出现半更新的中位数；快照恢复后继续喂帧，增益要与未中断时逐帧一致；中位数计算不能每次全量排序到卡顿，单帧处理要有常数级上界。

验收：python3 -m pytest -q tests 15 条必须全过；不得改测试、跳过或按固定输入写死；首帧与淡变自行验证；只做本地实现，不引入外部依赖。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 游戏、图形与多媒体
- sub: 音视频处理
- type: Bugfix
- module: deflicker_gain_tracker
- typeName: DeflickerGainTracker
