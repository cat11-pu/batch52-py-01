# batch52-py-game-b-03

## 题面

玩家在墙边挖开一格以后，区块接缝处出现两层贴面，远处来回闪烁；性能面板里同一片地形的四边形数量比预期多一倍，绘制调用也跟着翻倍；把视距拉远时偶尔还会看到半块地形凭空消失，下一帧又回来；联机时两名玩家站在区块边界两侧，看到的地形面数还不一样。范围是 gsb/batch52-py-game-b-03 的 voxel_greedy_mesher.py，类 VoxelGreedyMesher，负责把 16 立方体素与材质压成贪心合并后的面网格。

公开接口：VoxelGreedyMesher(*, chunk_size=16, quad_budget=1024)；set_voxel(x, y, z, material, ao=0)；get_voxel(x, y, z)；clear_voxel(x, y, z)；neighbor_chunk(direction, provider)；mark_dirty(chunk_pos)；dirty()；build(chunk_pos)；set_quad_budget(n)；stats()；reset_stats()；snapshot()；restore(state)。build 返回字典，含 chunk、quads、vertices、completed、remaining 五个键；Quad 为不可变记录，字段 axis、sign、plane、u0、v0、u1、v1、material、ao，area() 给面积。拒绝抛 MeshError(code, detail)。

故障与边界：①坐标必须落在 0 到 chunk_size 减 1 之间，越界报 VOXEL_OUT_OF_RANGE，读取与写入都要判，clear 不存在的格子也要先做范围检查；②material 为负报 VOXEL_INVALID_MATERIAL，ao 为负报 VOXEL_INVALID_AO，material 为 0 表示空格，get_voxel 返回材质；③单个实心体素在邻块为空时发 6 个面，每个面一个四边形，顶点数等于四边形数乘 4，法线朝向由 axis 与 sign 决定；plane 是面所在平面，负向面取体素自身坐标，正向面取体素坐标加 1；axis 为 x 的面用 y 作 u、z 作 v，axis 为 y 的面用 x 作 u、z 作 v，axis 为 z 的面用 x 作 u、y 作 v；④同块内两个相邻实心体素的公共面必须剔除，2×1×1 的长条应得到 6 个四边形而不是 10 个；⑤贪心合并沿面的两个轴进行，2×1×1 长条的顶面必须合成一个 area 为 2 的四边形，u 跨度 0 到 2；⑥合并只在同材质同 AO 的面之间发生，材质边界不得被合并吃掉，材质编号要沿用体素上的值；⑦跨块边界必须查询相邻块，neighbor_chunk 按方向登记 provider，provider 签名为 (chunk_pos, x, y, z) 返回材质，0 表示空；邻居块坐标等于本块坐标加方向偏移，跨出去的那一维回绕到 chunk_size 减 1；邻居实心时本块不发该面，两侧都实心时接缝处不得留下共面四边形；⑧build 输出顺序固定为 x、y、z 三轴依次处理，每轴负向面先于正向面，同一朝向按 plane、u0、v0 升序，同一体素集合两次构建结果完全一致；⑨dirty 队列去重并按 chunk_pos 升序返回，build 完成后只移除本次构建的块，其余脏块保留，未登记的块构建时不得报错；⑩quad_budget 小于 1 报 BUDGET_INVALID；预算耗尽时返回已产出的部分并把未处理体素留在脏队列，completed 为 False，下一帧继续，不得截断半个块或静默丢弃；⑪stats 固定返回 builds、quads_emitted、budget_exhausted、quad_budget 四个整数，reset_stats 归零，预算耗尽的构建只计一次 budget_exhausted；⑫snapshot 返回 version、chunk_size、quad_budget、voxels、dirty 五个键，voxels 为 [x, y, z, material, ao] 列表，dirty 为块坐标列表，结构非法报 MESH_SNAPSHOT_INVALID 且原状态不变。

硬约束：set_voxel、clear_voxel、build、snapshot 会被区块重建线程与玩家编辑线程同时调用，体素表与脏队列必须加锁，十六个线程各写一格后读取到的实心体素必须是十六个；构建过程不得原地修改体素表，异常路径下脏队列不能丢块；预算与快照恢复后的重建结果必须与中断前一致，恢复后继续 build 的四边形列表要和中断前逐条相同。

验收：python3 -m pytest -q tests 15 条必须全过；不得改测试、跳过、按固定输入写死；跨块边界、预算与并发自行验证；只做本地实现，不引入外部依赖。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- name: batch52-py-game-b-03
- domain: 游戏、图形与多媒体
- sub: 图形渲染
- type: Bugfix
- module: voxel_greedy_mesher
- typeName: VoxelGreedyMesher
