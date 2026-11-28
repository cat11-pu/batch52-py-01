# batch52-py-game-b-29

## 题面

拖进度条永远落在目标后面：用户拖到第 3 秒，画面跳到第 4 秒的关键帧，再往回拖一小格又直接跳到 2 秒；剪辑同事按时间码定位素材也总差一截，标好的入点全要手工挪。直播切片一路追加之后索引里的条目还会乱序，回拖时整段 miss，只能从头缓冲；更糟的是索引文件交给外部工具一读，字节偏移变成了 1.6e+07 这种科学计数法的浮点，seek 直接飞到文件末尾。

范围是 gsb/batch52-py-game-b-29 的 seek_index_builder.py，类 SeekIndexBuilder 维护可 seek 的关键帧表，条目类型 SeekEntry(time_ms, byte_offset, sample_no, is_keyframe)，异常统一抛 SeekIndexError(code, detail)。

公开接口：SeekIndexBuilder(*, max_entries=10000)；add_entry(time_ms, byte_offset, sample_no, is_keyframe=True)；append_live(entries)；locate(time_ms)；entries()；remove_range(start_ms, end_ms)；entry_count()；duration_ms()；serialize()；deserialize(text)；stats()；snapshot()；restore(state)。

要修的地方：①add_entry 的 time_ms、byte_offset、sample_no 都必须是非负整数且不能是 bool，is_keyframe 必须是 bool，浮点一律拒绝，任一项不符报 SI_INVALID_ENTRY，插入成功后返回该条目在有序表里的位置；②同一时间戳重复插入报 SI_DUPLICATE_TIME，原条目保留不动，表始终按时间升序；③locate(time_ms) 返回时间戳最大且不大于目标的关键帧条目，二分必须取上界，取成下界会让播放器落到目标之后，空索引给 None，非关键帧不参与定位；④locates、hits、misses 三个计数按次累加；⑤entries() 返回按时间升序的元组，非关键帧也留在表里，duration_ms() 返回最后一帧的时间戳；⑥byte_offset 是 64 位整数，序列化与反序列化都必须原样保留成整数，超过 2 的 31 次方也不许变成科学计数法的浮点；⑦serialize() 输出带 version 与 entries 的 JSON 文本，deserialize(text) 读回同一张表，版本不符、JSON 非法、字段缺失或类型不符报 SI_SERIALIZE_INVALID 且原索引不变；⑧append_live(entries) 供直播切片增量追加，按时间升序追加并返回追加条数，追加条目时间戳不大于当前最后一帧时报 SI_LIVE_OUT_OF_ORDER，整批不生效、索引保持原样；⑨remove_range(start_ms, end_ms) 删除时间戳落在半开区间内的条目并返回条数；⑩max_entries 是硬顶，达到上限后再插入要淘汰最旧的一条但永远保留首帧，max_entries 小于 2 时新插入直接报 SI_INDEX_FULL，淘汰次数记在 evicted；⑪snapshot() 给深拷贝并带上 max_entries，restore(state) 结构不符报 SI_SNAPSHOT_INVALID 且原状态不变；⑫stats() 给出 inserts、appends、locates、hits、misses、evicted 六个数。

硬约束：add_entry、append_live、remove_range、locate、restore 会被播放器线程与切片下载线程两路并发调用，必须共用同一把锁，表与六个计数不得出现半更新，二分过程中只能看到插入前或插入后的完整表，不许读到条目数与排序前提对不上的中间态；max_entries 与条目时间跨度上限是硬顶，超限一律报错而不是截断、覆盖或静默扩容；重启后按 snapshot 恢复，条目、容量与六个计数逐项一致，恢复出来的表必须仍然满足二分前提。

验收：`python3 -m pytest -q tests` 的 15 条用例全过；不得改测试、跳过或按固定输入写死；并发与重启场景自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 游戏、图形与多媒体
- sub: 音视频处理
- type: Bugfix
- module: seek_index_builder
- typeName: SeekIndexBuilder
