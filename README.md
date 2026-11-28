# batch52-py-game-b-13

## 题面

角色脸上沿 UV 缝有一条硬黑线，改一个道具整张地图又从头烘一遍，这两件事同时压在这周的渲染清单上：美术把头部模型的 UV 切开之后，缝两侧一边亮一边暗，怎么调都调不平；策划只挪了一个路灯，烘焙队列把整张地图的顶点全部重算，一个下午就这么没了。版本评审会上两张截图摆在一起，一张缝上的黑线能被玩家一眼看到，一张烘焙耗时曲线直接顶满，负责人要求这周内给出结论，不能再靠调采样数掩盖。范围是 gsb/batch52-py-game-b-13 的 vertex_ao_baker.py，类 VertexAoBaker 负责逐顶点烘环境光遮蔽、维护脏队列与快照，异常统一抛 AoError(code, detail)。

公开接口：Mesh(positions, indices)；VertexAoBaker(*, samples=64, radius=1.0, budget=None)；set_mesh(mesh)；set_occluders(occluders)；occluded(origin, direction, max_dist)；sample_directions(normal)；build(mesh=None, budget=None)；ao_for(vertex_id)；dirty(vertex_ids)；pending()；baked_count()；seam_groups()；results()；stats()；snapshot()；restore(state)。

要修的地方：①set_mesh 只接受三角网格，索引个数必须是三的倍数且全部落在顶点范围内，位置为空或含 nan 报 AO_INVALID_MESH，换网格后所有顶点重新入队；②set_occluders 接受（球心, 半径）列表，半径非正报 AO_INVALID_OCCLUDER，遮挡体挪动之后受影响的顶点连同半径内的邻居都要重新入队，否则阴影会残留在原地；③occluded 把射线方向归一化后与每个球求交，方向为零报 AO_INVALID_DIRECTION，只算 max_dist 以内的命中；④sample_directions 按固定低差异序列给出半球内的单位方向，同一个法线每次调用结果一致，不许用随机数；⑤build 按顶点序号烘队列里的顶点，budget 缺省用构造时的上限，返回本次真正烘了几个，预算耗尽要把剩余顶点留在队列里等下一帧，没有网格报 AO_NOT_READY；⑥每个顶点按余弦加权的可见比例归一化到 0 到 1，没有被遮挡的顶点必须是 1.0，完全包在遮挡体里的必须是 0.0；⑦同一位置因 UV 缝复制出来的多个顶点必须共享同一个 AO 值，键用位置量化到三位小数而不是顶点索引；⑧ao_for 对未烘过的顶点报 AO_NOT_BAKED，越界或非整数报 AO_INVALID_VERTEX；⑨dirty 只接受已知顶点，返回本次新入队的条数，已在队列里的重复标记不计数；⑩重复烘焙只处理队列里的顶点，已烘过且没标脏的顶点不许重算，bakes 按实际烘过的顶点累加；⑪seam_groups 按量化位置分组返回顶点号升序元组，results 返回结果表的副本；⑫snapshot 保存位置、索引、结果、队列、遮挡体与计数，restore 结构不符或 AO 值超出 0 到 1 报 AO_SNAPSHOT_INVALID 且原状态不变，stats 给出 vertices、baked、pending、samples、bakes、dirty 六项。

硬约束：build、dirty、ao_for 会被烘焙线程与查询线程同时调用，网格、结果、队列与计数必须共用同一把 threading.Lock，读方不许看到只写了一半的结果表；单帧预算与队列长度都是硬顶，预算耗尽只暂停不丢进度，队列不许随着编辑次数无限增长；重启后按 snapshot 恢复，结果、队列与计数逐项都在，已烘过的顶点不重新采样。

验收：`python3 -m pytest -q tests` 的 15 条用例必须全过；不得改测试、跳过或按固定输入写死；接缝共享、增量重烘与并发自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 游戏、图形与多媒体
- sub: 图形渲染
- type: Bugfix
- module: vertex_ao_baker
- typeName: VertexAoBaker
