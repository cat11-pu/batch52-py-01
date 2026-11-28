# batch52-py-game-b-09

## 题面

副本导航这周收到三张体验单：玩家在斜向跑图时小地图上的任务箭头总是顶在右下角，明明目标在北偏东，箭头却像在正东南，客服只能让玩家去看大地图；另一张是二十人团本里队友图标挤成一小团，点开也分不出谁是谁，团灭之后才发现有两支队伍在完全不同的方向；还有一张是队长标记一路都在刷新，帧率一掉标记就停在几秒前的坐标，队友走到跟前才发现人已经跑开。范围是 gsb/batch52-py-game-b-09 的 minimap_renderer.py，类 MinimapRenderer，把世界坐标投影到圆形或方形小地图，负责朝向、聚合、出界压缩与刷新节流，是任务指引、队伍图标和标记同步的共同数据源。

公开接口：MinimapRenderer(*, radius=100.0, shape='circle', cluster_px=6.0, cluster_zoom=0.5, max_markers=512, refresh_hz=10.0)；set_view(center, zoom, *, rotation_mode='north', rotation_deg=0.0)；project(world_pos)；add_marker(marker_id, pos, kind='unit', layer=0)；move_marker(marker_id, pos)；remove_marker(marker_id)；markers()；set_layer_visible(layer, visible)；refresh(batch, now)；snapshot()；restore(state)。拒绝操作抛 MinimapError(code, detail)。

故障与边界：①投影先求世界坐标与视野中心的差再乘缩放，旋转只作用在这个差上，朝向角按最终地图方向换算到零到三百六十度；②超出边界的地图点必须沿中心到标记的连线与边界求交，两个轴各自截断会把它放到错误角落；③低缩放时屏幕距离小于阈值的标记聚成一簇，代表取簇内编号最小的标记，簇里的数量要一并带出去；④聚合阈值按缩放后的屏幕距离判断，相机朝上模式下也不能拿世界距离代替；⑤刷新有频率上限，节流期间被丢弃的帧只保留最后一次位置，恢复时必须用最新坐标而不是把标记停在旧位置；⑥图层不可见的标记不参与投影也不参与聚合；⑦同一编号重复登记必须拒绝，编号为空或坐标长度不对必须拒绝；⑧缩放为零或负数、形状与朝向模式不在允许集合内时必须拒绝，被拒绝的视图切换不能改掉当前视野；⑨标记总数受 max_markers 硬顶，超出报容量错误；⑩快照只含 version、view、markers、layers、counters，markers 是标记字典列表，必须可 JSON 序列化且与实例不共享结构，恢复后视野、标记、图层与计数都要在，非法结构必须拒绝且不改动现有状态；⑪删除不存在的标记必须报未知标记，不能静默当作成功。错误码为 MINIMAP_INVALID_REQUEST、MINIMAP_DUPLICATE_MARKER、MINIMAP_UNKNOWN_MARKER、MINIMAP_CAPACITY_EXCEEDED、MINIMAP_SNAPSHOT_INVALID；stats 返回 markers、added、removed、moved、refreshes、rejected；view 返回 center、zoom、rotation_mode、rotation_deg、radius、shape 六个字段；markers 按编号升序返回；refresh 返回本次实际应用的标记数并计入 refreshes。

硬约束：视野切换、标记增删改与刷新在同一把锁内完成，八路并发登记与投影不能串号也不能丢标记；快照恢复后的第一次投影必须与恢复前一致，重启不能出现视野回到原点导致箭头乱指；同一位置的重复刷新必须幂等，重试不能把计数打花；每帧聚合对全部可见标记只扫一次，不能为每个标记重算整张表。

验收：python3 -m pytest -q tests 15 条必须全过；不得改测试、跳过、按固定输入写死；并发与重启自行验证；只做本地实现，不引入外部依赖。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 游戏、图形与多媒体
- sub: 图形渲染
- type: Bugfix
- module: minimap_renderer
- typeName: MinimapRenderer
