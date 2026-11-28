# batch52-py-game-a-26

## 题面

上线后美术发现远处狼群的毛皮像裹了一层硬塑料，近看还是绒的，退到十几米就变成一条条硬边，阴影里还多出一层灰壳。更奇怪的是同一只狼在近处换风向后整片毛一起平移，根部不动、梢部也不弯，像一块贴图在滑动。排查发现毛皮是用同心壳层近似，壳层数和 alpha 都按固定表给，LOD 降档时没有跟着重算，阴影 pass 又直接复用了主 pass 的壳层集合。范围是 gsb/batch52-py-game-a-26 的 fur_shell_lod_builder.py，类 FurShellLodBuilder，负责壳层构建、LOD 切换、阴影壳查询与状态快照。现在这套逻辑只按默认档跑，换档、改风、查阴影都拿不到一致结果，美术只能在编辑器里手工改表，运行时完全对不上。

公开方法：FurShellLodBuilder(*, shell_count=16, min_shells=2, max_shells=32, shell_length=0.08, base_density=1.0, alpha_threshold=0.35, max_shadow_shells=4, shadow_budget_ratio=0.25, overdraw_budget=96, wind_strength=0.0, wind_direction=(1.0, 0.0))；shell_count_for_lod(lod)；build_shells(lod=None, wind_phase=0.0)；density_for_layer(layer, count)；alpha_for_layer(layer, count)；should_discard(alpha)；wind_offset(layer, count, wind_phase=0.0)；shadow_shells(lod)；overdraw_cost(lod)；set_lod(lod)；set_wind(strength, direction)；snapshot()；restore(state)；stats()。所有拒绝统一抛 FurShellError(code)。build_shells 返回 ShellBuild，含 lod、shell_count、spacing、shell_length、shells、overdraw；每层 ShellLayer 含 index、height、density、alpha、offset。stats 至少给出 lod、shell_count、lod_switches、builds、overdraw_peak。

要修的点：① LOD 每降一档壳层数减半，最低不低于 min_shells；② 壳层沿毛长均匀排布，最外层高度等于 shell_length；③ 每层密度按层归一化，总和为 1；④ alpha 从最内层的不透明开始逐层递减，最外层必须收敛到 0，否则远处只剩两层时毛皮看着像硬壳；⑤ alpha 低于阈值的层标记为可丢弃，渲染端据此裁剪；⑥ 阴影 pass 的壳层数单独受 max_shadow_shells 与 shadow_budget_ratio 约束，不能和主 pass 一样多；⑦ 风偏移按层高加权，每层相位随层号递增，形成弯曲而不是整体平移；⑧ 过绘制成本超过 overdraw_budget 时构建直接报 FUR_OVERDRAW_BUDGET；⑨ 非法 LOD 抛 FUR_INVALID_LOD，壳层数、间距、阈值与阴影参数非法抛 FUR_INVALID_SHELLS，风向风强非法抛 FUR_INVALID_WIND；⑩ 重复设置同一 LOD 不累加切换计数，stats 要能对上每次构建；⑪ 快照完整还原 LOD、风向风强、阈值与计数，字段包含 lod、shell_count、shell_length、alpha_threshold、wind_strength、wind_direction 与统计，结构非法报 FUR_SNAPSHOT_INVALID 且不动现有状态。

其中④⑥⑦是现场反复出现的三处：远处只剩两层时外层 alpha 必须收住，阴影壳数不能跟主 pass 一样多，风的相位要逐层推进。其余各条也要落到具体分支，不能只在近处满档下看起来正常。

硬约束：构建与换档会被渲染线程、资源线程同时调用，读到的 LOD、壳层参数与统计必须来自同一时刻，不能出现壳层数按旧 LOD、间距按新 LOD 的半套结果；换档与构建并发时，调用方要么看到完整的旧档，要么看到完整的新档。进程重启后按快照恢复，恢复出的壳层序列、风向风强与计数要与中断前逐字段一致，不能出现快照里 LOD 是新的、壳层还是旧的。单帧过绘制预算是硬上限，超限必须报错，不许截断壳层凑数，也不许把预算摊到下一帧。

验收：python3 -m pytest -q tests 15 条必须全过，不得改测试、跳过或按固定输入写死；并发构建与重启恢复自行验证，把命令和结果留在交付里；只做本地实现，交付源码、测试输出与一页改动说明。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 游戏、图形与多媒体
- sub: 图形渲染
- type: Bugfix
- module: fur_shell_lod_builder
- typeName: FurShellLodBuilder
