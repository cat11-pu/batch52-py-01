# batch52-py-game-a-27

## 题面

窗口化玩家把游戏从 4K 拖到 1080p 后，画质明显比全屏糊一档，帧率却没有变好；另一批发现在加载关卡和编译着色器的那几秒里，游戏会直接掉到最低分辨率，之后再也不肯升回来。动态分辨率这套逻辑按 GPU 帧时间反馈调缩放，但升降档、输出尺寸和时域历史各算各的。范围是 gsb/batch52-py-game-a-27 的 dynamic_resolution_governor.py，类 DynamicResolutionGovernor，负责预算更新、缩放查询、输出尺寸变更与状态快照。玩家改窗口、插拔显示器、切全屏都走同一条输出尺寸变更入口，任何一次变化都要让后续帧按新原生尺寸重新判定。

公开方法：DynamicResolutionGovernor(*, native_width=3840, native_height=2160, scales=(1.0, 0.9, 0.8, 0.7, 0.6, 0.5), target_frame_ms=16.7, downgrade_frames=3, upgrade_frames=8)；submit_frame(gpu_ms, is_loading=False)；current_scale()；current_level()；render_size()；ui_size()；history_frames()；set_output_size(width, height)；set_target_frame_ms(ms)；snapshot()；restore(state)；stats()。所有拒绝统一抛 DynamicResolutionError(code)。submit_frame 返回 GovernorDecision，含 scale、level、width、height、changed、history_reset、sample_used；stats 至少给出 native_width、native_height、level、scale、samples、downgrades、upgrades、resets。

要修的点：① 只有连续 downgrade_frames 帧超出目标预算才降一档，单帧尖峰不动档位；② 连续 upgrade_frames 帧在预算内才升一档，升档比降档保守；③ 方向切换时连续计数清零，不能两帧超预算、一帧正常、再两帧超预算就降档；④ 缩放只能取 scales 表里的值，禁止按乘法连续缩放到表外，长时间运行不能漂到非设计分辨率；⑤ 缩放始终夹在最大档与最小档之间，档位表至少两档且从大到小排列；⑥ 渲染尺寸等于原生尺寸乘当前缩放并向下取整，至少一像素；⑦ UI 层按原生分辨率出图，不跟着缩放；⑧ 输出尺寸变化后按新原生尺寸重算渲染尺寸，并重置连续帧计数，否则窗口化玩家会长期停在低档；⑨ 加载与着色器编译阶段的卡顿样本要标记为忽略，不参与降档判定，避免启动就被压到最低档；⑩ 目标帧时间、档位表、连续帧数非法时抛 DR_INVALID_CONFIG，非法帧样本抛 DR_INVALID_SAMPLE，输出尺寸非法抛 DR_INVALID_SIZE；⑪ 缩放真正变化时清空时域效果历史，history_frames 从零重新计；⑫ stats 给出样本数、升降档次数、历史重置次数与当前档位；快照字段包含 level、over_run、under_run、history、native_width、native_height、target_frame_ms 与统计，结构非法抛 DR_SNAPSHOT_INVALID 且不改现有状态。

其中④⑧⑨是现场最难查的三处：倍数缩放会让档位慢慢漂移，窗口变化后计数不清会导致一直升不回去，启动样本会把整局压在最底档。其余各条也要落到具体分支。

硬约束：submit_frame 会被多路渲染统计线程并发调用，档位、连续计数与历史帧数必须原子推进，任何一次查询都不能看到半次升降档；进程重启后按快照恢复，恢复出的档位、连续计数、原生尺寸、目标帧时间与历史帧数要与中断前逐字段一致；档位表是硬边界，任何时刻都不允许出现表外缩放，也不允许越过最高档或最低档。

验收：python3 -m pytest -q tests 15 条必须全过，不得改测试、跳过或按固定输入写死；并发提交与重启恢复自行验证，把命令和结果留在交付里；只做本地实现，交付源码、测试输出与一页改动说明。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 游戏、图形与多媒体
- sub: 图形渲染
- type: Bugfix
- module: dynamic_resolution_governor
- typeName: DynamicResolutionGovernor
