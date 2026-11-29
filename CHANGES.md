# FurShellLodBuilder 改动说明

范围：`fur_shell_lod_builder.py`（类 `FurShellLodBuilder`），公开 API 与数据类
`ShellLayer` / `ShellBuild` 结构不变，全部拒绝路径统一抛 `FurShellError(code)`。

## 核心修复

- **LOD 阶梯**：`shell_count_for_lod` 按 `shell_count >> lod` 逐档减半，下限
  `min_shells`、上限 `max_shells`；非法 LOD（越界、非 int、bool）抛
  `FUR_INVALID_LOD`。
- **壳层排布**：`spacing = shell_length / count`，第 i 层高度 `(i+1)*spacing`，
  最外层恰好等于 `shell_length`，沿毛长均匀分布。
- **密度归一化**：权重 `base_density * (count - i)` 线性前置，全层总和恒为 1。
- **alpha 收敛**：`alpha_i = 1 - i/(count-1)`，最内层 1.0 逐层严格递减，最外层
  精确收敛到 0——远处只剩两层时不再出现硬壳边。`should_discard` 按
  `alpha < alpha_threshold` 标记可丢弃层供渲染端裁剪。
- **阴影壳独立预算**：`shadow_shells = clamp(int(count * shadow_budget_ratio),
  1, min(max_shadow_shells, count))`，不再复用主 pass 壳数。
- **风偏移弯曲**：按层高平方加权（根部为 0、梢部最大），每层相位
  `wind_phase + layer * π/8` 逐层推进，壳堆弯曲而非整体平移；方向向量内部
  归一化，偏移幅值不超过风强。
- **过绘制硬上限**：`overdraw_cost = count * 4`（每壳 4 次全屏采样），构建时
  超过 `overdraw_budget` 直接抛 `FUR_OVERDRAW_BUDGET`，不截断、不摊帧；
  失败的构建不计入 `builds`。
- **参数校验**：构造时即校验。壳层数/间距/阈值/阴影/预算非法抛
  `FUR_INVALID_SHELLS`，风强为负或风向为零向量抛 `FUR_INVALID_WIND`。
- **换档幂等**：`set_lod` 重复设置同一档不累加 `lod_switches`。
- **快照/恢复**：`snapshot()` 含 `lod`、`shell_count`、`shell_length`、
  `alpha_threshold`、`wind_strength`、`wind_direction`（JSON 安全的列表）与
  `stats`（`lod_switches`/`builds`/`overdraw_peak`）。`restore` 先整体校验再
  原子落盘：结构缺字段、类型或取值非法一律抛 `FUR_SNAPSHOT_INVALID` 且
  不触碰现有状态。

## 并发一致性

所有公开方法共用一把 `threading.RLock`：换档、构建、查阴影、快照、统计都在
锁内完成。`build_shells` 在锁内一次性读取 LOD 与壳层参数并构建，调用方只会
看到完整的旧档或完整的新档，不会出现壳数按旧档、间距按新档的半套结果。

## 验证

```
$ PYTHONPATH=/home/cat/.local/lib/python3.14/site-packages python3 -m pytest -q tests
...............                                                          [100%]
15 passed in 0.01s

$ python3 scripts/verify_runtime.py
concurrent build/switch: OK (731618 builds, 38984991 switches, no mixed state)
restart restore: OK (shell sequence, wind and counters field-identical after JSON round-trip)
invalid snapshot: OK (FUR_SNAPSHOT_INVALID, state untouched)
overdraw budget: OK (lod0 refused, lod1 within budget, no truncation)
all runtime checks passed
```

- 并发：2 线程换档 + 4 线程构建/查阴影/读统计，约 73 万次构建无一例
  LOD/壳数/间距不一致。
- 重启恢复：快照经 JSON 序列化后恢复到新实例，壳层序列（含两种风相位下的
  偏移）、风向风强、阈值与计数逐字段一致。
