# batch52-py-game-b-12

## 题面

竖直管道整段消失、路面虚线在长段上被拉成一条模糊的带子，这两张单子这两天一直挂在渲染组：美术把一根立管拖进场景，模型在视口里直接不见，包围盒打印出来是 nan；另一条赛道的贴图在直道上被拉长，短弯道却又密得看不清。范围是 gsb/batch52-py-game-b-12 的 spline_mesh_builder.py，类 SplineMeshBuilder 负责沿样条挤出截面并把顶点、法线、UV 与三角形索引交给渲染层，异常统一抛 SplineError(code, detail)。

公开接口：SplineMeshBuilder(*, up=(0.0, 1.0, 0.0))；set_spline(points, closed=False)；set_profile(profile)；control_count()；segment_count()；profile_count()；arc_lengths()；ring_frames(segments)；build(segments, uv_scale=1.0)；bounds(mesh)；snapshot()；restore(state)。

要修的地方：①set_spline 接受三维控制点序列，连续重复点按零长度段跳过并返回保留条数，少于两点、非数值或含 nan、inf 报 SE_INVALID_SPLINE；②closed 为真时首尾重合的重复控制点要去掉并按闭合环处理，闭合至少三点，segment_count 把回环那一段算进去；③set_profile 只接受至少三个二维点组成的闭合截面，点序即环序，不足三点或非有限值报 SE_INVALID_PROFILE；④arc_lengths 返回各控制点处的累计弦长，首项为 0，闭合样条末尾再接回起点的弦长；⑤ring_frames 每段等参数细分 segments 次，首段之前与末段之后各补一个镜像虚拟控制点，切线取相邻控制点差分，输出环的序号、原点、切线、法线、副法线与累计弧长；⑥标架用平行传输从上一环推进，切线方向突变时把上一环的法线投影到新切线的垂直平面再归一化，不许交出零向量、nan，也不许让整段顶点因为坐标非法被裁剪；⑦build 输出 positions、normals、uvs、indices、rings、profile，开放样条环数为段数乘 segments 再加一，三角形按每对相邻环、每条截面边两个计；⑧u 坐标按截面点序号除以截面点数，v 坐标按累计真实弧长除以 uv_scale，长段与短段的贴图密度必须一致，uv_scale 非正报 SE_INVALID_UV_SCALE；⑨闭合样条最后一环复用第一环的顶点，重复面去掉，接缝处不出现反向三角形；⑩segments 非正整数报 SE_INVALID_SEGMENTS，样条或截面缺失报 SE_NOT_READY；⑪bounds 返回构建结果的最小与最大角点，空结果或索引越界报 SE_MESH_INVALID；⑫snapshot 保存控制点、闭合标志、截面与上方向，restore 结构不符报 SE_SNAPSHOT_INVALID 且原状态不变，同一输入重复构建的结果逐项一致。

硬约束：同一个构建器会被编辑器预览线程与后台烘焙线程同时调用，样条、截面与输出缓存的读写必须共用一把 threading.Lock，读方不许看到半套控制点或半张网格；闭合焊接与标架推进要一次成型，不许先把重复环写进结果再事后删除；输出缓存按份数硬顶，同一组 segments 与 uv_scale 只保留一份，缓存键要带输入版本号，改过控制点后旧缓存必须立刻失效。

验收：`python3 -m pytest -q tests` 的 15 条用例必须全过；不得改测试、跳过或按固定输入写死；竖直切线、闭合接缝、并发与缓存复用自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 游戏、图形与多媒体
- sub: 图形渲染
- type: Bugfix
- module: spline_mesh_builder
- typeName: SplineMeshBuilder
