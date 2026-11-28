# batch52-py-game-b-28

## 题面

并行分块跑两遍编码之后，成片在块边界上画质忽高忽低，切镜的那一帧后面还拖出一大段残影；把各块产出的分析文件拼起来又对不上帧，第二遍读到中段就报帧号错位。运维翻了三天的日志才确认：块是按完成顺序回传的，回传得晚的块覆盖了前一块同一帧的场景切换标记，中间缺的帧又被整段跳过，全局统计表于是整体错了一格，后面的码率分配全部跟着偏。

范围是 gsb/batch52-py-game-b-28 的 two_pass_stats_merger.py，类 TwoPassStatsMerger 负责把各块的逐帧统计合成一张全局表，条目类型 FrameStat，异常统一抛 TwoPassStatsError(code, detail)。

公开接口：TwoPassStatsMerger(*, max_entries=100000, max_gap=4096)；add_chunk(chunk_id, start_frame, entries)；pending_chunks()；drop_chunk(chunk_id)；merge()；merged_ranges()；entry_count()；frame_at(frame)；interpolated_count()；stats()；snapshot()；restore(state)。

要修的地方：①add_chunk 的 chunk_id 必须是非空字符串且同一次运行内不可重复，重复报 TP_DUPLICATE_CHUNK，start_frame 是非负整数且不能是 bool，entries 是非空列表，每项是只含 qscale、bits、complexity、weight、scene_cut 五个键的字典，qscale 为正整数、bits 为非负整数、complexity 为非负数、weight 为正数、scene_cut 为 bool，任一不满足报 TP_INVALID_CHUNK，校验失败时一个块都不登记，成功时返回登记的条目数；②全局帧号等于块起始帧加局部序号，不能按到达顺序或提交顺序拼接；③同一帧被相邻块重复编码时按 weight 加权合并复杂度，合并后的 weight 是两者之和，qscale 取较小值，bits 取较大值，duplicates 加一；④同一帧的场景切换标志必须取或，只要有一块标记为真合并结果就是真，不能被后提交的块覆盖成假；⑤帧号出现缺口时用前一条统计外推补齐并把该条标记为 interpolated，不许静默跳过，单段缺口超过 max_gap 报 TP_GAP_TOO_LARGE；⑥merge 输出按全局帧号升序，元素是 FrameStat(frame, qscale, bits, complexity, weight, scene_cut, interpolated)，结果只由全局帧号决定，块以任意顺序提交都得到同一份表；⑦merge 可重复调用，重复调用结果相同且计数不翻倍，merges 每次加一；⑧合并后条目总数超过 max_entries 时报 TP_STATS_OVERFLOW，不能截断，失败时 entry_count 与 merged_ranges 保持上一次的取值；⑨merged_ranges 返回块覆盖的半开区间，重叠或相邻区间要合并，按起点升序；⑩entry_count 返回上次 merge 的条目数，frame_at(frame) 返回该帧条目，没有则给 None；⑪snapshot 给深拷贝，restore(state) 结构不符报 TP_SNAPSHOT_INVALID 且原状态不变，drop_chunk 返回被移除的条目数；⑫stats 给出 chunks、merges、merged、duplicates、interpolated 五个数。

硬约束：add_chunk、drop_chunk、merge、restore 会被多个编码 worker 并发调用，必须共用同一把锁，块表、区间表与五个计数不得出现半更新，merge 期间登记的新块只能落到下一次合并里；块完成顺序与帧号顺序无关，任何提交顺序都必须还原出同一张逐帧表；max_entries 与 max_gap 是硬顶，超限一律报错而不是截断或静默扩容；重启后按 snapshot 恢复，块表、已合并区间与五个计数逐项一致。

验收：`python3 -m pytest -q tests` 的 15 条用例全过；不得改测试、跳过或按固定输入写死；并发与重启场景自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 游戏、图形与多媒体
- sub: 音视频处理
- type: Bugfix
- module: two_pass_stats_merger
- typeName: TwoPassStatsMerger
