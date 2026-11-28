# batch52-py-game-b-15

## 题面

瓦片墙的接缝漏光，A 队的灯把 B 队的隐身单位照了出来，这两条在测试服都能稳定复现：走廊两侧的墙由一段段等长瓦片拼成，灯放在接缝正后方时，光会从一条细缝里漏进房间；另一张图里两队各带一盏灯，隐身的侦察兵站在对面灯的范围内，却被照得清清楚楚，回放录像里那道亮边只有一两个像素宽，谁都没能在编辑器里一眼看出来。关卡组试过把墙加厚、把灯调暗，漏光点只换了个位置，说明拼接处才是根因。范围是 gsb/batch52-py-game-b-15 的 sprite_light_compositor.py，类 SpriteLightCompositor 负责 2D 光照合成、遮挡多边形与光组掩码，异常统一抛 LightError(code, detail)。

公开接口：SpriteLightCompositor(*, max_lights_per_sprite=4, shadow_far=1000.0)；add_light(light_id, pos, radius, group, intensity)；remove_light(light_id)；light_of(light_id)；light_count()；set_occluders(segments)；segment_count()；shadow_polygon(light_id)；contribution(light_id, point)；cull_lights(bounds)；composite(sprite)；stats()；snapshot()；restore(state)。

要修的地方：①add_light 接受灯号、二维位置、半径、光组与强度，半径与强度必须为正，灯号非空且不重复，重号报 SL_DUPLICATE_LIGHT、参数非法报 SL_INVALID_LIGHT；②remove_light 返回是否真的删掉，light_of 返回灯参数的副本，改副本不影响内部状态；③set_occluders 接受墙段列表，某段两端点重合（零长度）报 SL_INVALID_SEGMENT，换遮挡体后所有阴影多边形缓存立即失效；④contribution 用 intensity 乘（1 减 距离除半径）做线性衰减，距离达到或超过半径记 0，未知灯号报 SL_UNKNOWN_LIGHT；⑤cull_lights 用圆与矩形求交剔除远处灯，矩形下界大于上界报 SL_INVALID_BOUNDS，结果按灯号升序；⑥shadow_polygon 为半径范围内每段挡住光的墙各给一个四边形，顺序固定为 A、B、B 的延长点、A 的延长点，两个延长点分别沿灯到端点的方向延伸 shadow_far；⑦两段共线且共享端点的墙必须先在接缝处合并，端点偏移统一处理，接缝处不许留出零点几像素的缺口，否则光会顺着墙缝漏进房间；⑧光组掩码不匹配的灯即使强度更高也不参与该精灵的合成；⑨composite 按贡献降序取前 max_lights_per_sprite 个，贡献相同的按灯号升序，不许随字典遍历顺序变化，贡献为 0 的灯不进结果；⑩阴影多边形按灯号与遮挡体版本缓存，同一遮挡体重复查询不重建，换遮挡体只重建受影响的灯，未被波及的灯直接复用旧结果；⑪stats 给出 lights、segments、polygon_builds、composites 四个计数；⑫snapshot 保存灯、遮挡体与计数，restore 结构不符、半径非正或存在零长度墙段报 SL_SNAPSHOT_INVALID 且原状态不变。

硬约束：add_light、remove_light、set_occluders 会被布怪流程与渲染线程同时调用，灯表、遮挡体与阴影缓存必须共用同一把 threading.Lock，composite 不许读到只换了一半的墙段；灯数上限 256、每个灯的阴影缓存只留一份，超限一律报错不静默淘汰；同一帧内 composite 对同一精灵必须给出稳定结果，不许因为字典遍历顺序改变光序；重启后按 snapshot 恢复，灯、墙段与计数逐项一致。

验收：`python3 -m pytest -q tests` 的 15 条用例必须全过；不得改测试、跳过或按固定输入写死；接缝合并、光组掩码、并发与缓存自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 游戏、图形与多媒体
- sub: 图形渲染
- type: Bugfix
- module: sprite_light_compositor
- typeName: SpriteLightCompositor
