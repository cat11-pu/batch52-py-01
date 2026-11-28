# batch52-py-game-b-25

## 题面

整轨专辑上线之后，每首歌之间都多出半秒左右的静音，切歌的位置还有一声轻响；客服收到一堆反馈说随机播放时节奏全乱；重新导出时又发现每首歌比源文件短了一截，越靠后的曲目短得越多。发行同事拿三个播放器各放了一遍，只有支持无缝播放的那个能对上，另外两个在曲间都留缝，说明裁剪计划本身就已经短了；容器声明的延迟和实际编码器对不上时，缝隙还会更明显。范围是 gsb/batch52-py-game-b-25 的 gapless_trim_planner.py，类 GaplessTrimPlanner，负责按编码器延迟与尾部填充算出每首歌的起止样本、输出时长与重基后的时间戳，交给播放器做无缝拼接。

公开接口：GaplessTrimPlanner(encoder_delay=0, padding=0, sample_rate=44100)；configure(*, encoder_delay=None, padding=None, sample_rate=None)；plan(decoded_samples, trim=None)；trim_bounds(decoded_samples, trim=None)；apply_trim(decoded_samples, trim=None)；rebase(timestamps)；declared_delay(container_value)；split_frames(sample_count, frame_size)；chain(decoded_list, trims=None)；stats()；snapshot()；restore(state)；reset()。计划用 TrimPlan(start_sample, end_sample, output_samples, first_timestamp, duration_ms) 返回，非法参数抛 GaplessError(code)。

故障与边界：①编码器延迟只在起点扣一次，尾部填充只在终点扣一次，不能先按填充截尾再拿裁剪后的长度去减延迟，否则每首歌都会短掉一整段填充；②显式裁剪区间落在可用区间内时按原样使用，起点早于编码器延迟要把起点抬到延迟位置，终点越过填充边界要收到填充之前，可用区间为空时输出 0 样本而不是负数；③裁剪后不足一帧的尾巴按样本保留，不能整帧丢弃；④媒体时长或延迟未知时只用容器声明的值，容器没声明就按 0 处理，不自行猜测，容器声明了已知值要原样返回；⑤重基后首样本时间为 0，后续时间戳严格单调，不能保留原始绝对时间，输入时间戳不是严格递增或为空列表时直接报错；⑥链式流每段各自扣一次延迟与填充，段间时间戳首尾相接，不能留空隙也不能重叠；⑦frame 拆分按 frame_size 切，最后不足一帧的部分单独保留，样本数为负或 frame_size 小于 1 都要报错；⑧采样率为 0 或负数、延迟为负、填充为负都要报错；⑨decoded_samples 为负、trim 起点大于终点、trim 超出解码长度都要报错；⑩duration_ms 按输出样本数与采样率换算，保留小数；⑪stats 给出计划次数、输入样本总数与输出样本总数，键名为 plans、samples_in、samples_out；⑫快照可序列化，恢复后配置与统计都在，同一批参数重算出的计划逐字段一致。

硬约束：plan 与 configure 共用同一把锁，并发规划时不能读到改到一半的延迟或采样率；快照必须是深拷贝，重启后同一批参数算出的计划与中断前一致；同一输入重复规划结果稳定，不依赖浮点累积顺序。单段解码样本上限一亿，超出报错而不是截断成半份计划。

验收：python3 -m pytest -q tests 15 条必须全过；不得改测试、跳过或按固定输入写死；边界样本与重基自行验证；只做本地实现，不引入外部依赖。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 游戏、图形与多媒体
- sub: 音视频处理
- type: Bugfix
- module: gapless_trim_planner
- typeName: GaplessTrimPlanner
