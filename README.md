# batch52-py-game-b-04

## 题面

美术从 DCC 导进来的模型顶点数比编辑器里多出将近一倍，角色肩部的缝合线待机时看不出来，一做抬臂动画就裂开一条缝；同一份模型连续焊接两次，第二次的顶点数和第一次不一样，导出的包围盒也跟着变；蒙皮权重里还留着五根以上骨骼，个别顶点权重和大于 1，动画一混就抖；外包交来的网格里还混着三角形索引重复的退化面，导入器直接崩在索引越界上，每次都要手工删面再重导。范围是 gsb/batch52-py-game-b-04 的 mesh_weld_deduper.py，类 MeshWeldDeduper，负责按位置容差合并顶点、重映射三角形并整理蒙皮权重。

公开接口：MeshWeldDeduper(*, max_influences=4, uv_threshold=1e-4, normal_threshold=1e-3)；weld(vertices, indices, epsilon)；bounds(vertices)；normalize_weights(weights)；grid_cell(pos, epsilon)；set_max_influences(n)；config()；stats()；reset_stats()；snapshot()；restore(state)。顶点为字典，键 pos 必填，uv、normal、weights、seam 可选，weights 为 [(骨骼名, 权重)] 列表，normalize_weights 返回同格式；weld 返回 vertices、indices、welded、removed_triangles、bounds 五个键。拒绝抛 WeldError(code, detail)。

故障与边界：①位置距离在 epsilon 以内只保留一个代表，epsilon 非正报 WELD_INVALID_EPSILON，比较的是三维欧氏距离；②容差查找要覆盖相邻哈希格，格宽取 epsilon 时跨格的近邻也必须能合并，只查本格会把缝合处的双份顶点留下；③新顶点按首次出现顺序编号，重复 weld 同一结果不再变化，第二次 welded 为 0，welded 为被合并掉的顶点数；④三角形索引随映射压缩，退化三角形即焊后三个索引相同的情形从索引表删除，removed_triangles 为删除的退化三角形个数，剩余三角形顺序保持稳定；⑤索引为负或越界报 WELD_INVALID_INDEX，索引条数不是 3 的倍数报 WELD_INVALID_INDEX_MESH；⑥顶点缺 pos、pos 不是三个数或整体不是列表报 WELD_INVALID_MESH，数值类型不接受字符串；⑦同一位置但 seam 标记不同的顶点不得合并，UV 或法线差异超过阈值时也按接缝处理，不能为了减少顶点数破坏 UV 接缝；⑧蒙皮权重按权重和归一，归一后每个顶点的权重和为 1，误差只允许浮点末位，超过 max_influences 时按权重降序截断，权重并列按骨骼名升序，非正权重丢弃后再归一；⑨全部权重非正报 WELD_INVALID_WEIGHTS，max_influences 小于 1 报 WELD_INVALID_INFLUENCES，重复骨骼名先合并权重再截断；⑩bounds 按焊接后的顶点重算，返回 ((minx, miny, minz), (maxx, maxy, maxz))，空顶点表报 WELD_INVALID_MESH，结果里的 bounds 与单独调用 bounds 一致；⑪config 返回 max_influences、uv_threshold、normal_threshold 三项；snapshot 返回 version、max_influences、uv_threshold、normal_threshold、stats 五个键，深拷贝，结构非法报 WELD_SNAPSHOT_INVALID；⑫stats 固定返回 welds、vertices_in、vertices_out、removed 四个整数，reset_stats 归零，被拒绝的输入不计入任何计数。

硬约束：weld、normalize_weights、snapshot 会在导入线程与动画预处理线程之间并发调用，同一批网格并行焊接的结果必须与串行一致，统计不得少计或串号；快照恢复后的配置与计数必须回到保存时刻，且不与实例共享结构；焊接过程不得原地修改传入的顶点与索引列表，调用方后续还要用原始数据做回滚。

验收：python3 -m pytest -q tests 15 条必须全过；不得改测试、跳过、按固定输入写死；容差邻域、幂等与并发自行验证；只做本地实现，不引入外部依赖。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- name: batch52-py-game-b-04
- domain: 游戏、图形与多媒体
- sub: 图形渲染
- type: Bugfix
- module: mesh_weld_deduper
- typeName: MeshWeldDeduper
