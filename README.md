# batch52-py-game-b-24

## 题面

把播放头往回拖的时候，预览画面卡在右边不动，越往回拖越对不上；来回拖几次之后进程内存一路涨，最后被系统的内存告警杀掉；换了一个素材源之后，时间线上还能看到上一版素材的帧，剪辑师以为剪错了。后台日志里能看到同一段时间戳被反复解码，缓存里的帧数只涨不降，一次长拖动就多占几十兆。范围是 gsb/batch52-py-game-b-24 的 scrub_frame_cache.py，类 ScrubFrameCache，负责管理解码帧缓存：按流、版本和时间索引帧，拖动时选一个不晚于目标的关键帧重新解码，缓存按字节预算做 LRU 淘汰，在途请求可以撤销。

公开接口：ScrubFrameCache(budget_bytes=8000000)；request(stream_id, version, time_ms, direction=0)；keyframe_before(stream_id, version, time_ms)；put_frame(stream_id, version, time_ms, is_keyframe, data)；frame_at(stream_id, version, time_ms)；set_budget(budget_bytes)；cancel(request_id)；complete(request_id, data)；pending_count()；pinned_count()；cache_size()；stats()；snapshot()；restore(state)；reset()。请求返回 ScrubResult(request_id, status, time_ms, keyframe_ms, data)，非法参数抛 ScrubCacheError(code)。

故障与边界：①缓存键必须含流标识与版本，换源或版本变化后旧帧不能再命中，不能只看时间戳；②keyframe_before 选不大于目标时间的最近关键帧，缓存里只有更晚的关键帧时要继续往前找，不能把目标钳到后面；③目标时间早于缓存里最近关键帧时，请求要报出更早的关键帧位置，解码从那里开始而不是从后面倒推；④精确命中某帧时直接返回 ready 并带上帧数据，未命中时 frame_at 返回 None，不能又排一次解码；⑤未命中时返回 pending 并生成从 1 起递增的请求号，pending_count 给出排队数，pinned_count 给出被 pin 的帧数，cache_size 给出缓存总字节数；⑥complete 把在途请求转成 ready 并把帧写进缓存，未知请求号要报错；⑦cancel 撤掉在途请求并返回是否真的撤到，取消后结果再到达不得写入缓存，也不得回调；⑧set_budget 与写入都要保证未被 pin 的帧总量不超过预算，超出按最近最少使用淘汰；⑨当前解码路径上的帧，也就是从关键帧到当前目标之间的帧，即使最旧也要 pin 住，不能被淘汰；⑩版本变化后缓存整体失效，旧版本的帧不能再被返回；⑪流标识为空、版本为负、时间戳为负、direction 不在负一到一之间都要报错；⑫快照可序列化，恢复后缓存、pin 标记、预算与请求计数都在。

硬约束：request、complete 与 set_budget 会被播放器线程和后台解码线程并发调用，缓存表与淘汰队列在同一把锁内更新，读方不能看到半更新的缓存；快照必须是深拷贝，重启恢复后同一时间点的画面与中断前一致；LRU 顺序与 pin 标记必须一起迁移，淘汰结果稳定可复现。

验收：python3 -m pytest -q tests 15 条必须全过；不得改测试、跳过或按固定输入写死；回溯与撤销自行验证；只做本地实现，不引入外部依赖。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 游戏、图形与多媒体
- sub: 音视频处理
- type: Bugfix
- module: scrub_frame_cache
- typeName: ScrubFrameCache
