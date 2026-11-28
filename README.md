# batch52-py-game-b-14

## 题面

镜面地板交付前最后一轮验收，镜子里整个世界是倒的：天花板出现在脚下，地面上的柱子反而从上方插下来；同一块地板上两面镜子在画面里互相覆盖，预算紧的那一帧左边亮、右边黑。负责验收的同事把三个房间逐个走了一遍，倒置只出现在水平地板，倾斜的展示台反而正常，说明问题不在采样而在相机与平面本身；另一间展厅里两块镜子共用一块地板，镜头一转就能看到接缝处的亮度差。范围是 gsb/batch52-py-game-b-14 的 planar_reflection_scheduler.py，类 PlanarReflectionScheduler 管理平面镜的注册、镜像相机、共享渲染目标与本帧更新预算，异常统一抛 ReflectionError(code, detail)。

公开接口：MirrorCamera(position, forward, up, oblique_clip, visible)；PlanarReflectionScheduler(*, max_targets=8)；register(plane_id, normal, offset, priority=0)；unregister(plane_id)；plane_of(plane_id)；plane_count()；distance_to_plane(plane_id, point)；camera_for(plane_id, camera)；render_target(plane_id)；begin_frame(budget)；state_of(plane_id)；target_owners()；stats()；snapshot()；restore(state)。

要修的地方：①register 把法线归一化后连同 offset、priority 一起记下，返回该平面独占的渲染目标号，法线为零、offset 非数值或 plane_id 为空报 PR_INVALID_PLANE；②plane_id 重复报 PR_DUPLICATE_PLANE，平面数量超过 max_targets 报 PR_TARGET_EXHAUSTED，超限不许覆盖已有平面；③unregister 撤销平面并归还目标号，未知平面报 PR_UNKNOWN_PLANE，归还后的目标号可以被下一个平面复用；④distance_to_plane 返回点乘法线再减 offset 的有符号距离，用来判断相机在镜前还是镜后；⑤camera_for 的输入是 position、forward、up 三个向量的字典，镜像位置按位置减两倍有符号距离乘法线计算，镜像朝向按朝向减两倍（法线与朝向点积）乘法线计算，上方向必须一并镜像，只翻位置和朝向会让反射图上下颠倒；⑥返回的 MirrorCamera 带世界空间的斜裁剪平面（法线三分量与负 offset），近平面要贴合镜面，镜面以下的几何不得进入反射；⑦相机落在镜面背后（有符号距离小于等于零）时不报错，visible 置假、state_of 给 hidden，本帧不许为它开渲染；⑧render_target 对同一平面每次返回同一个号，不同平面不得共用目标，同一几何平面上的多面镜子只渲染一次并整组共用一张目标；⑨begin_frame 按 priority 降序、同优先级按 plane_id 升序挑出可见平面，数量不超过 budget，返回本帧刷新的平面号列表，未选中的可见平面状态记成 stale 并沿用上一帧目标，不许清空；⑩budget 为负报 PR_INVALID_BUDGET，为零时什么都不刷新；⑪state_of 只返回 idle、visible、hidden、rendered、stale 五种；⑫snapshot 保存平面、目标号与计数，restore 结构不符或法线为零报 PR_SNAPSHOT_INVALID 且原状态不变，target_owners 返回平面到目标号的映射，stats 给出 planes、targets、rendered 三个计数。

硬约束：register、unregister、camera_for、begin_frame 会被主渲染线程与阴影线程并发调用，平面表、目标号池与计数必须共用同一把 threading.Lock；目标号是硬顶，超限报错，不许静默回收正在使用的目标；同一帧的预算决策要原子，不能出现两个平面拿到同一个目标，也不能出现某帧一半用新目标、一半用旧目标；重启后按 snapshot 恢复，平面、目标号与状态逐项一致。

验收：`python3 -m pytest -q tests` 的 15 条用例必须全过；不得改测试、跳过或按固定输入写死；同平面共享、斜裁剪与并发预算自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 游戏、图形与多媒体
- sub: 图形渲染
- type: Bugfix
- module: planar_reflection_scheduler
- typeName: PlanarReflectionScheduler
