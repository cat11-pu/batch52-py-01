# batch52-py-game-b-20

## 题面

演唱会素材切出了上千个镜头，闪电和闪光灯都被当成切点，渐变的舞台灯光又被切成硬切，按镜头统计的指标全部对不上。这批素材是四个机位混剪的现场，闪光灯、追光和闪电都集中在同一段里，切点算错会让后面的选帧、封面和切片全部返工。范围是 gsb/batch52-py-game-b-20 的 shot_boundary_detector.py，类 ShotBoundaryDetector 按帧签名找镜头边界并给出场景号。

公开接口：ShotBoundaryDetector(*, window=8, coefficient=3.0, min_shot_frames=6)；configure(*, window, coefficient, min_shot_frames)；add_frame(frame_index, signature)；boundaries()；scene_count()；last_scene()；distances()；window_stats()；signature_distance(left, right)；reset()；stats()；max_boundaries()；window_size()；coefficient()；min_shot_frames()。Boundary(frame_index, scene, distance, kind) 由模块提供，kind 取 cut、gradual、reset。拒绝一律抛 ShotError(code, detail)。

要处理的现象与边界：①签名是三个分量组成的序列，长度不符、含字符串或非有限值一律报 SHOT_BAD_SIGNATURE；②帧间距离取三个分量绝对差的平均，signature_distance 对同样两个签名必须对称；③窗口取 2 到 64，系数取大于 0 且不超过 100，最短镜头取 1 到 1000，违者报 SHOT_BAD_CONFIG；④切点阈值等于窗口内距离均值加系数乘窗口标准差，标准差用总体标准差；⑤窗口填满之后才开始判切，前 window 个距离只入窗；距离严格大于阈值才算切点；⑥切点帧号是变化后第一帧的帧号，场景号从 1 起，切点处的场景号递增一；⑦判定切点后窗口清空，重新累计，避免长静止镜头把阈值抬高；⑧帧号必须严格递增，重复或倒退报 SHOT_BAD_ORDER；帧号跳空视为流中断，清空窗口并记一个 kind 为 reset、距离为 0 的边界；⑨单帧尖峰后立刻回到原签名视为闪光，要抑制掉，不能把一个镜头切成三段；⑩两个切点间隔小于最短镜头时长时只保留距离更大的一个，另一个被合并；⑪渐变转场用连续多帧距离单调上升判定，输出一个 kind 为 gradual 的边界，不能按单帧阈值切开；⑫边界保留上限 10000 条，超出淘汰最旧，distances 按帧顺序记录，stats 汇总 frames、cuts、gradual、resets。

第 ⑨ 条是切点暴增的主因：白闪只持续一帧，下一帧就回到原签名，检测器却在尖峰和回落各判一次，一个镜头被切成三段，按镜头统计的时长、景别、亮度全部失真。闪光要在尖峰之后回看一帧确认，回到原签名就整段抑制。第 ⑩ 条要求短于最短镜头时长的相邻切点只留一个，第 ⑪ 条要求渐变不能被单帧阈值切开，只能等连续多帧距离单调上升后落一个边界。

硬约束：窗口与边界列表都设上限，长时间运行内存不随帧数增长，边界超过上限时淘汰最旧的；reset 之后窗口、距离、边界与计数全部归零；签名与距离的计算不依赖随机性，同一帧序列重放两次结果必须完全一致；判切只读已入窗的历史距离，不回头修改已经发出的边界。

验收：python3 -m pytest -q tests 的 15 条用例必须全过；tests 不允许修改、跳过或写死；闪光与渐变自行再验；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 游戏、图形与多媒体
- sub: 音视频处理
- type: Bugfix
- module: shot_boundary_detector
- typeName: ShotBoundaryDetector
