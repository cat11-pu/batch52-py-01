# batch52-py-game-a-29

## 题面

湖边水面倒影整体左右颠倒，船桨划过去倒影里的桨从右侧出来；贴近水面并几乎平行看向对岸时，倒影还会碎成一条条锯齿，岸边的石头只剩半截。斜坡水面更糟，明明沉在水下的石头被当成水上物体画进了反射图，导致倒影里多出一层并不存在的景物。排查发现渲染器只用固定近裁剪值套了一层镜像矩阵，手性、斜裁剪面和平面上下判定都没有逐帧重算。范围是 gsb/batch52-py-game-a-29 的 planar_reflection_pass.py，类 PlanarReflectionPass，负责镜像、裁剪、降级与状态快照。只要相机的俯仰或水面高度变一点，镜像相机、裁剪面和物体筛选都必须整份跟着变，不能沿用上一帧的结果。

公开方法：PlanarReflectionPass(*, plane_point=(0.0, 0.0, 0.0), plane_normal=(0.0, 1.0, 0.0), quality="high", epsilon=0.02, max_width=1920, max_height=1080, blur_levels=4, mask_id=1, native_size=(1920, 1080))；set_plane(point, normal)；plane()；signed_distance(point)；mirror_camera(camera)；build_oblique_projection(camera)；should_render(camera)；objects_above(objects)；reflection_size()；set_quality(quality)；blur_passes_for(roughness)；mask_id()；snapshot()；restore(state)；stats()。所有拒绝统一抛 PlanarReflectionError(code)。Camera 由 position、forward、up 构成；镜像结果含 position、forward、up、winding、distance 五个字段；stats 至少给出 frames、rendered、skipped。

要修的点：① 镜像相机位置按平面法线做镜像；② 朝向与上向量一起反射，不能只反位置；③ 镜像后必须翻转手性并重算投影，否则倒影左右颠倒；④ 斜投影把近裁剪面贴到反射平面并留 epsilon，禁止用固定近裁剪值，否则相机贴近水面时近平面与反射平面相交，反射图出现锯齿状缺失；⑤ 相机在平面以下或视线背向平面时整段跳过，不产生反射目标；⑥ 平面以上物体按到平面的有符号距离筛选，并留 epsilon 余量，不允许只看世界 Y，否则斜坡水面误判；⑦ 反射目标按质量档降分辨率，high、medium、low 分别为原生的 1、0.75、0.5，并受 max_width、max_height 硬顶；⑧ 粗糙度映射到 0 到 blur_levels 次模糊，粗糙度零不模糊，超过一按一算；⑨ 模板遮罩使用配置的 mask_id，非法质量档抛 REFLECTION_INVALID_QUALITY；⑩ 零长度法线抛 REFLECTION_INVALID_PLANE，合法法线要归一化后保存；⑪ epsilon 非正、目标尺寸非正抛 REFLECTION_INVALID_ARGUMENT，相机朝向或上向量为零向量抛 REFLECTION_INVALID_CAMERA；⑫ 快照还原平面、质量档、尺寸与统计，字段包含 plane_point、plane_normal、quality、native_size 与统计，非法结构抛 REFLECTION_SNAPSHOT_INVALID 且状态不变。

其中③④⑥是最容易漏的三处：手性不翻会让倒影镜像，固定近裁剪会让贴水镜头破碎，只看世界 Y 会让斜坡误判。其余各条也要落到具体分支，不能只在水平水面和正对镜头下看起来正常。

硬约束：同一帧内 should_render、objects_above 与 reflection_size 会被渲染线程并发调用，平面与质量档切换必须整份生效，不能出现平面已换、裁剪面还按旧平面算的半套结果；进程重启后按快照恢复，平面、质量档、遮罩与统计要与中断前一致；反射目标尺寸是硬上限，任何档位都不得超过 max_width 与 max_height，也不许先建大目标再裁切。

验收：python3 -m pytest -q tests 15 条必须全过，不得改测试、跳过或按固定输入写死；并发查询与重启恢复自行验证，把命令和结果留在交付里；只做本地实现，交付源码、测试输出与一页改动说明。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 游戏、图形与多媒体
- sub: 图形渲染
- type: Bugfix
- module: planar_reflection_pass
- typeName: PlanarReflectionPass
