# batch52-py-game-b-06

## 题面

开放世界的太空项目这周连着出单子：飞船从出生点往外飞过十几公里后，贴脸的船体开始高频抖动，远处的山谷却突然跳成最高精度的网格，内存和绘制调用跟着一起飙高；另一张单子里主相机路过一片地形时整块地面瞬间消失，玩家再往前推半米又原样出现，来回像有人在开关灯；还有一张是客户端断线重连之后，角色卡在半空，界面上的世界坐标整整偏了两倍距离，而服务端记录的位置完全正常。值班同学复现时发现，只要把相机往回开一段，抖动和空洞会同时消失，可见问题一直跟着渲染原点走，而不是某一层资源损坏。范围是 gsb/batch52-py-game-b-06 的 floating_origin_rebaser.py，类 FloatingOriginRebaser，负责维护渲染原点、实体局部坐标，以及依赖距离的裁剪与流送档位，是渲染、地形流送和网络同步共用的底座，一旦原点和局部坐标对不上，抖动、穿模和地形空洞会同时发生。

公开接口：FloatingOriginRebaser(*, threshold=8000.0, hysteresis=500.0, max_entities=1024)；register(entity, pos, *, radius=0.0, lod_bias=0)；unregister(entity)；maybe_rebase(camera_pos)；render_pos(entity)；world_pos(entity)；camera_render_pos(camera_pos)；bounds(entity)；visible(camera_pos, cull_distance)；lod_of(entity)；origin()；origin_epoch()；snapshot()；restore(state)。拒绝操作抛 RebaseError(code, detail)。

故障与边界：①同一实体重复登记必须拒绝，不能静默覆盖已有坐标；②渲染坐标等于世界坐标减原点，重定基把原点推进到相机所在的水平位置、相机局部坐标归零、垂直分量不动，全部实体一次性平移，读者不能在相邻两次查询里看到新旧原点混用；③world_pos 等于局部坐标加原点，原点只累加一次，符号写反会让世界坐标整体偏出两倍距离；④包围盒与依赖距离的档位缓存必须随实体一起换算，重定基之后同一块地形不能突然被判到几公里外；⑤重定基只看水平两轴，垂直方向再远也不触发；⑥触发条件是超过 threshold 加 hysteresis，回滞带内不得重复平移，相机停在阈值附近不能每帧产生一次偏移；⑦可见性按包围盒最近点到相机的距离判定，恰好等于裁剪距离算可见，结果按距离升序、同距按编号升序；⑧流送档位按到当前原点的距离分四档：小于 250 为 0、小于 1000 为 1、小于 4000 为 2、其余为 3，lod_bias 叠加后夹在零到三之间；⑨bounds 返回渲染空间的最小点与最大点两个三元组，坐标长度不对、出现非数值、半径为负时必须拒绝；⑩实体总数受 max_entities 硬顶，超出报容量错误且不能半条落库；⑪快照只含 version、origin、epoch、entities、counters 五个字段，entities 是实体字典列表，快照必须可 JSON 序列化且与实例不共享结构，恢复后原点、纪元、实体表与计数都要在，非法结构必须拒绝且不改动现有状态。错误码为 REBASE_INVALID_REQUEST、REBASE_DUPLICATE_ENTITY、REBASE_UNKNOWN_ENTITY、REBASE_CAPACITY_EXCEEDED、REBASE_SNAPSHOT_INVALID，每次拒绝都计入 rejected；stats 返回 entities、registered、unregistered、rebases、rejected、origin_epoch。

硬约束：登记、注销与重定基在同一把锁内完成，并发登记不得丢实体、不得串号；快照恢复后渲染坐标立刻可用，重启不得出现原点归零导致的世界跳变；对不存在实体的注销必须幂等返回零；并发读者不允许看到半个实体表已平移、另一半还停在旧原点的中间态。

验收：python3 -m pytest -q tests 15 条必须全过；不得改测试、跳过、按固定输入写死；并发与重启自行验证；只做本地实现，不引入外部依赖。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 游戏、图形与多媒体
- sub: 图形渲染
- type: Bugfix
- module: floating_origin_rebaser
- typeName: FloatingOriginRebaser
