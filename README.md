# batch52-py-game-b-07

## 题面

竞技场项目的选取这周被玩家投诉了三次：团战里鼠标点地面让角色移动，十次里有一两次完全没反应，重新点一下又好了；另一次是鼠标划过一整排单位时帧率掉到十几帧，点选单位却要点两下才生效；最奇怪的一张单子是镜头拉远再拉近之后，点到的单位变成了几百米外的另一个模型，回放里能看到光标位置和实际选中的单位对不上。我们把鼠标事件和回读日志按帧对齐后发现，丢掉的那几次点击根本没有进入当帧的回读队列，而选错的那一次用的是上一帧留下来的一小块像素。范围是 gsb/batch52-py-game-b-07 的 picking_readback_scheduler.py，类 PickingReadbackScheduler，负责把屏幕坐标的拾取请求排进 GPU 回读队列，再把读回的像素换算成实体编号，是战斗指令、选中框与悬停高亮的共同入口，任何一次错位都会变成玩家眼里点不中、点错人。

公开接口：PickingReadbackScheduler(*, pool_size=4, max_queue=32)；request(x, y, kind='click', *, camera_version=0)；flush_frame()；resolve(token_id, picks)；cancel_stale(camera_version)；release(token_id)；pending()；in_flight()；pool_used()；camera_version()；snapshot()；restore(state)。拒绝操作抛 PickingError(code, detail)。

故障与边界：①请求编号必须单调递增，同一帧内的请求按编号排定回读顺序，回读结果按编号对位；②click 一律不能合并或丢弃，同帧多个 hover 只保留编号最大的那个，被合并掉的计入 merged；③回读区域是本次派发请求坐标的最小外接矩形，四个边界都要包含在内，没有可派发请求时 flush 返回空；④像素里距离请求点最近的实体胜出，距离相同时取实体编号小的，保证同一批像素每次得到同一个答案；⑤像素值为零表示该点没有实体，必须按未命中返回，不能选中编号零；⑥相机版本落后于当前版本的请求在回读前已经作废，迟到结果不能被当成旧实体返回；⑦回读池固定 pool_size 个缓冲，在途请求占满时新请求留到下一帧，不能覆盖尚未映射的缓冲；⑧排队超过 max_queue 时新请求报池耗尽，绝不覆盖在途缓冲；⑨同一请求只能解析一次，重复解析报已消费；⑩坐标必须是非负整数，kind 只接受 click 与 hover，版本号不得为负，release 归还缓冲并返回是否释放成功；⑪快照只含 version、frame、camera_version、next_token、pending、in_flight、cancelled、counters，其中 pending 与 in_flight 是请求字典列表，必须可 JSON 序列化且与实例不共享结构，恢复后编号、帧号与计数都要接得上，非法结构必须拒绝且不改动现有状态。错误码为 PICKING_INVALID_REQUEST、PICKING_POOL_EXHAUSTED、PICKING_UNKNOWN_TOKEN、PICKING_TOKEN_CONSUMED、PICKING_SNAPSHOT_INVALID；stats 返回 frames、requested、dispatched、resolved、hits、misses、merged、cancelled、rejected。

硬约束：请求、派发、解析与作废在同一把锁内完成，八路并发请求的编号不得重复也不得跳号；快照恢复后未完成的请求仍可按原编号解析，重启不得出现编号从零开始导致结果整体错位；同一请求重复解析、重复释放必须幂等，重试风暴不能把计数打花；每帧派发量受缓冲池硬顶，单帧回读区域不得超出本次派发的请求集合。

验收：python3 -m pytest -q tests 15 条必须全过；不得改测试、跳过、按固定输入写死；并发与重启自行验证；只做本地实现，不引入外部依赖。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 游戏、图形与多媒体
- sub: 图形渲染
- type: Bugfix
- module: picking_readback_scheduler
- typeName: PickingReadbackScheduler
