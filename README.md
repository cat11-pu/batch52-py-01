# batch52-py-game-b-19

## 题面

录屏导出在电视盒子的硬件解码器上花屏、卡顿，同一码率的固定帧率片子却没事，差异只在录制端会掉帧、单帧显示时长忽长忽短。这批录屏要上客厅的盒子，硬解缓冲比桌面播放器小得多，配额一旦超发就是整段花屏，重传成本比重新导出还高。范围是 gsb/batch52-py-game-b-19 的 vbv_budget_planner.py，类 VbvBudgetPlanner 规划每帧可用比特，并向码率缓冲记账。

公开接口：VbvBudgetPlanner()；configure(*, buffer_bits, bitrate_bps, initial_fullness, low_watermark=0.1)；plan_frame(frame_index, duration_ms, wanted_bits)；begin_segment(segment_index)；buffer_level()；fullness_ratio()；capacity_bits()；bitrate_bps()；low_watermark_bits()；segment_index()；drain_for(duration_ms)；stats()。FramePlan(frame_index, granted_bits, wanted_bits, drained_bits, padding_bits, compressed, underflow, buffer_after) 由模块提供。拒绝一律抛 VbvError(code, detail)。

要处理的现象与边界：①缓冲比特数必须为正，码率必须为正，初始充满度落在 0 与 1 之间且不含 0，安全水位落在 0 与 0.5 之间，违者报 VBV_BAD_CONFIG；②初始充满度是比例，初始电平等于缓冲乘比例再四舍五入，不是满池；③排空量按该帧真实显示时长换算，等于码率乘毫秒再除以 1000，不能用标称帧率代替；④一帧最多只能发放到缓冲不溢出的上限，wanted_bits 超过上限时压缩到上限并置 compressed；⑤电平跌破 0 视为下溢，按 0 计并置 underflow，本帧预算仍按剩余空间正常发放；⑥本帧发放后电平低于安全水位、且发放量小于排空量时插入填充，padding_bits 等于安全水位与当前电平之差；⑦填充比特要计进下一帧的可用量，否则下一帧仍按满池发放；⑧duration_ms 取 1 到 10000，越界报 VBV_BAD_DURATION；wanted_bits 为负报 VBV_BAD_WANTED；⑨帧号必须严格递增，重复或倒退报 VBV_BAD_ORDER；⑩分段起点复位缓冲并按初始充满度重新计账，段内不得重复复位，分段号从 0 起、构造后即第 0 段，之后必须严格递增，否则 VBV_BAD_SEGMENT；⑪stats 汇总 frames、granted_bits、wanted_bits、compressed_frames、padding_bits；⑫configure 重置电平与全部计数。

第 ③ 条是这次花屏的根子：掉帧时单帧能占到两秒，按三十帧的标称节奏只排空六十几 kbit，缓冲看起来还很满，于是放行了远超容量的配额，硬解缓冲当场见底。排空必须跟着该帧的显示时长走，两秒的帧就按两秒排空，不能套用标称帧率。第 ⑦ 条要求填充也进账，补进去的比特不是凭空消失的，下一帧的可用量要把它们算进去。第 ⑩ 条要求每个分段自己起账，段与段之间的电平不互相继承。

硬约束：缓冲容量是硬顶，任何一帧发放后电平不得超过容量；同一实例的 plan_frame 会被采集线程与封装线程并发调用，电平更新与计数递增必须串行，不得出现半更新；分段号与帧号的账目按调用顺序单调推进，不允许回退；排空与发放都用整数比特记账，避免累计误差把缓冲算穿。

验收：python3 -m pytest -q tests 的 15 条用例必须全过；tests 不允许修改、跳过或写死；变帧率排空、填充记账与分段复位自行再验；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 游戏、图形与多媒体
- sub: 音视频处理
- type: Bugfix
- module: vbv_budget_planner
- typeName: VbvBudgetPlanner
