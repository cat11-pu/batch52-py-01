# batch52-py-game-b-05

## 题面

资源浏览器里替换过一张贴图后，列表里还是显示旧缩略图，美术以为导入失败又重导了三次；快速上下滚动时同一个资源被反复排队渲染，任务面板里同一个文件名出现几十条；内存吃紧时缓存淘汰又很粗暴，正在屏幕上显示的那几张也被清掉，滚动回去要重新等；渲染失败的资源还会被无限重试，工作线程被几张贴图卡住出不来。范围是 gsb/batch52-py-game-b-05 的 thumbnail_render_scheduler.py，类 ThumbnailRenderScheduler，负责缩略图请求排队、在途去重、版本化缓存与字节预算淘汰。

公开接口：ThumbnailRenderScheduler(*, byte_budget=8388608, max_attempts=3)；request(asset_id, version, priority=0)；begin(request_id)；complete(request_id, payload)；fail(request_id, reason="error")；cancel(prefix)；get(asset_id, version)；set_budget(n)；pin(asset_id, version=None)；unpin(asset_id)；pending()；task(request_id)；stats()；reset_stats()；snapshot()；restore(state)。request 返回请求号，task 返回 RenderTask，字段 request_id、asset_id、version、priority、seq、state。拒绝抛 SchedulerError(code, detail)。

故障与边界：①asset_id 为空或全是空格、version 小于 1 报 SCHED_INVALID_REQUEST；byte_budget 非正报 SCHED_INVALID_BUDGET，max_attempts 小于 1 同样拒绝；②待渲染队列按 priority 降序、同优先级按入队序升序返回，begin 之后该请求不再出现在 pending 里，state 变为 running；③同一 asset 与 version 在途只保留一个渲染任务，其余请求共享同一结果，不能重复排队，请求号仍然各自唯一；④缓存键必须含版本，版本变化后旧图立即不可命中并重新排队，get 不得把旧版本的图当成新版本返回，旧版本已占的字节仍参与预算；⑤complete 未知请求号报 SCHED_UNKNOWN_REQUEST；完成后 get 命中返回原始 payload，state 变为 done，同一请求重复 complete 不得覆盖已有缓存；⑥fail 进入短负缓存，get 返回 None，重试次数达到 max_attempts 后再 request 报 SCHED_RETRY_EXHAUSTED，成功一次后负缓存清除；⑦cancel(prefix) 只撤销尚未开始的请求并按 asset_id 前缀匹配，返回撤销条数，已开始的请求与已完成的缓存不受影响，空前缀不得撤掉整张队列；⑧字节预算按最近最少使用淘汰，get 命中会刷新该条目的使用时刻，淘汰后总字节数不超过预算，单条 payload 超过预算时直接不入缓存；⑨被 pin 的条目即使最旧也不能淘汰，unpin 之后重新参与淘汰，pin 不存在的条目不影响预算，pin 的条目仍可被 get 命中；⑩stats 固定返回 requests、hits、misses、completions、failures、cancels、evictions 七个整数，reset_stats 归零，被拒绝的请求不计入 requests；⑪snapshot 返回 version、byte_budget、max_attempts、tasks、cache、negative、stats 七个键，深拷贝，恢复后队列顺序、缓存内容与负缓存都要在，结构非法报 SCHED_SNAPSHOT_INVALID 且原状态不变；⑫同一资源同版本并发二十次请求只生成一次渲染任务，complete 后所有等待方拿到同一份 payload，完成计数只加一次。

硬约束：request、complete、cancel、get 会被资源列表滚动线程与渲染工作线程同时调用，请求号必须唯一，计数不得少计；队列与缓存的操作要串行，不能出现一个请求既在 pending 又在 running；预算淘汰与快照恢复必须原子，恢复后不得丢已完成的缓存条目，也不能把正在渲染的请求恢复成已完成。

验收：python3 -m pytest -q tests 15 条必须全过；不得改测试、跳过、按固定输入写死；并发、在途去重与重启恢复自行验证；只做本地实现，不引入外部依赖。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- name: batch52-py-game-b-05
- domain: 游戏、图形与多媒体
- sub: 图形渲染
- type: Bugfix
- module: thumbnail_render_scheduler
- typeName: ThumbnailRenderScheduler
