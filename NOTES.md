# 改动说明：PathTracerBudget（batch52-py-game-a-30）

文件：`path_tracer_sample_budget.py`，全部方法此前为 `NotImplementedError`，本次为完整实现。

## 症状对应的三处根因

- **间接光死黑（⑥）**：`trace_path` 在 `depth >= rr_start_depth` 时做轮盘判定，
  `roll >= survival` 标记 `terminated=True`，但路径权重按 `weight / survival` 补偿后保留，
  不再整条丢弃，深弹射的能量回到累积缓冲，夜景间接光不再整体偏暗。
- **高光白点（⑨）**：萤火虫钳制只在读出侧执行一次——`pixel()` 与 `accumulate()` 的返回值
  经 `_clamp_readout` 钳到 `firefly_threshold`，缓冲里永远存未钳制的原始加权平均，
  不会对已累积能量反复削减。
- **转镜回来自动变糊（⑩）**：`set_camera` / `set_scene` 只在编号真正变化时才清空缓冲并
  计入 `resets`，相同编号重复上报（轻微抖动）直接返回 `False`，静止画面可持续收敛。

## 其余各条落点

- ①② `allocate`：`samples = budget // (w*h)`，夹到 `[min_spp, max_spp]`，
  `clamped` 分别为 `"min"` / `"max"` / `"none"`；`total = samples * w * h`，先算后夹，不超发。
- ③ `seed_for_pixel`：splitmix64 混合 `x → y → frame`，同像素同帧稳定、换帧换像素必变。
- ④⑤ `trace_path`：`depth < rr_start_depth` 时权重原样、`roulette_at=None`；
  进入轮盘时 `roulette_at = depth`，`roll < survival` 继续、否则终止。
- ⑦⑧ `accumulate` / `pixel`：按权重做增量加权平均，样本数按权重累加；
  未采样像素读出 `PixelState(0.0, 0)`，像素间互不影响。
- ⑪ 参数校验：样本/权重/坐标/存活概率/roll/深度/阈值非法抛 `PATH_INVALID_ARGUMENT`；
  尺寸与预算非法抛 `PATH_INVALID_ALLOCATION`；构造参数在使用点惰性校验（与测试约定一致）。
- ⑫ `snapshot` / `restore`：快照含 `camera_id`、`scene_version`、`buffer`（JSON 可序列化的
  条目列表）与 `stats`（`samples`/`allocations`/`resets`/`traced`）；`restore` 先整体校验
  （含 `stats.samples` 与缓冲样本总和的一致性），任何结构非法抛 `PATH_SNAPSHOT_INVALID`
  且不触碰现有状态，校验通过后在锁内一次性换入。
- `reset(reason)` 要求非空原因字符串，空原因抛 `PATH_INVALID_ARGUMENT`，
  杜绝"每帧无脑清空"。

## 并发与持久化硬约束

- 所有缓冲/相机/场景/统计的读写都在同一把 `RLock` 内完成：同一像素写入串行，
  样本数单调不倒退；`set_camera`/`set_scene` 的清空与累积互斥，
  并发下读到的要么是完整旧场景、要么是完整新场景。
- 快照为纯 JSON 结构，进程重启后 `json.loads` + `restore` 即可恢复像素、样本数、
  相机与场景版本。

## 验证

- `pytest -q tests` → `15 passed in 0.01s`
- `python3 verify_runtime.py` →
  - 8 线程 × 500 次同像素累积，样本数精确等于 4000；
  - 4 写 + 2 读 + 1 相机来回切换（400 次重置）并发，无样本数倒退、缓冲与统计一致；
  - 快照经 JSON 序列化后恢复到新实例，像素/相机/场景/统计完全一致，
    且缓冲内 200.0 的萤火虫能量未被削减（仅读出时钳到 50.0）。
