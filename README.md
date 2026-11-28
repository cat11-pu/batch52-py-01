# batch52-py-game-a-30

## 题面

夜景的间接光一片死黑，灯罩背面完全看不出漫反射，而高光附近又炸出一团白点，帧数越低越明显；玩家转动镜头再转回来，画面会从已经收敛的状态重新变糊，噪点像刚开帧一样。排查发现路径追踪按固定样本数分预算，深弹射被轮盘终止后整条路径直接丢掉，萤火虫钳制又对已经累积的缓冲反复执行，相机每次上报朝向都当作场景变化清空历史。范围是 gsb/batch52-py-game-a-30 的 path_tracer_sample_budget.py，类 PathTracerBudget，负责分配、累积、重置、钳制与状态快照。累积缓冲按样本数加权，任何一次重置都必须有明确原因，不能靠每帧清空来掩盖收敛问题。

公开方法：PathTracerBudget(*, frame_budget=1000000, min_spp=1, max_spp=1024, max_depth=8, rr_start_depth=3, firefly_threshold=50.0, camera_id=0, scene_version=0)；allocate(width, height, budget=None)；seed_for_pixel(x, y, frame)；trace_path(depth=8, survival=0.25, roll=0.0, weight=1.0)；accumulate(x, y, value, weight=1)；pixel(x, y)；clamp_firefly(value)；set_camera(camera_id)；set_scene(scene_version)；reset(reason)；current_camera()；current_scene()；snapshot()；restore(state)；stats()。所有拒绝统一抛 PathTracerError(code)。accumulate 与 pixel 返回 PixelState，含 value、samples 两个字段；stats 至少给出 samples、allocations、resets。

要修的点：① 每像素样本数等于帧预算除以像素数并向下取整，夹在 min_spp 与 max_spp 之间；② 预算只够最小样本时 Allocation.clamped 为 min，超过最大样本时为 max，正常为 none；③ 样本种子由像素坐标与帧序号混合，同一像素同一帧必须稳定，换帧必须变化；④ 弹射深度小于 rr_start_depth 不做轮盘，权重原样保留；⑤ 达到 rr_start_depth 后按存活概率判定，roll 小于存活概率继续，否则终止，roulette_at 记录应用轮盘的弹射序号，未进入轮盘为 None；⑥ 轮盘终止的路径要按存活概率的倒数补偿权重，不许把路径直接丢掉，否则间接光能量丢失、画面整体偏暗；⑦ 累积缓冲按权重做加权平均，样本数按权重累加，像素之间互不影响；⑧ 未采样过的像素读出来是零值与零样本；⑨ 萤火虫按亮度阈值钳制，只在最终读出时执行一次，不能对已累积的缓冲反复削减能量；⑩ 相机编号变化或场景版本变化要清空累积缓冲并计数，同一相机的轻微抖动不许触发重置，否则静止画面永远收敛不了；⑪ 样本数、存活概率、弹射深度、阈值非法时抛 PATH_INVALID_ARGUMENT，分配参数非法抛 PATH_INVALID_ALLOCATION；⑫ 快照要还原缓冲、相机、场景版本与统计，字段包含 camera_id、scene_version、buffer 与统计，结构非法时抛 PATH_SNAPSHOT_INVALID 且不改现有状态。

其中⑥⑨⑩是最容易漏的三处：终止补偿写成丢弃、钳制写成每帧都削、抖动写成重置。其余各条也要落到具体分支，不能只在静止正面镜头下看起来正常。

硬约束：累积与相机切换会被多路渲染协程并发调用，同一像素的写入必须串行，读到的样本数不能倒退，切换与累积并发时缓冲要么是完整旧场景、要么是完整新场景；进程重启后按快照恢复，已累积像素、样本数、相机与场景版本继续可用；每帧样本总数受 frame_budget 硬顶，单像素样本数受 max_spp 硬顶，都不许先超发再截断。

验收：python3 -m pytest -q tests 15 条必须全过，不得改测试、跳过或按固定输入写死；并发累积与重启恢复自行验证，把命令和结果留在交付里；只做本地实现，交付源码、测试输出与一页改动说明。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 游戏、图形与多媒体
- sub: 图形渲染
- type: Bugfix
- module: path_tracer_sample_budget
- typeName: PathTracerBudget
