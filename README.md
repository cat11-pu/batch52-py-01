# batch52-py-game-b-02

## 题面

烘焙机切到新图集后，场景里所有光照贴图的接缝都冒出一条黑缝，墙面转角尤其明显，美术只能把 padding 手工加倍再烘一遍；同一份工程重烘焙两次，图集里的摆放位置和占用率都不一样，美术没法比对两次结果；更怪的是把一张超大图撤掉再烘焙，工具仍然报图集已满，只能重启进程才能继续，整批已烘好的光照因此被丢弃。范围是 gsb/batch52-py-game-b-02 的 lightmap_chart_packer.py，类 LightmapChartPacker，负责把每张图表的尺寸、缩放与旋转装进固定大小的图集。

公开接口：LightmapChartPacker(*, padding=2, max_charts=256)；add_chart(chart_id, w, h, scale=1.0, rotatable=False)；remove_chart(chart_id)；charts()；pack(max_size)；repack(max_size)；occupancy()；assignments()；snapshot()；restore(state)；stats()；reset_stats()。max_size 传整数表示正方形图集，传 (宽, 高) 元组表示矩形图集；add_chart 返回 ChartSpec，字段为 chart_id、width、height、scale、rotatable，其中 width 与 height 是缩放后的像素尺寸；charts() 按 chart_id 升序返回 ChartSpec 列表，pack 返回 chart_id 到 ChartPlacement 的映射，ChartPlacement 字段为 chart_id、x、y、width、height、rotated；padding 与 max_charts 保留为实例属性。拒绝抛 PackError(code, detail)。

故障与边界：①chart_id 为空或全是空格、宽高非正、scale 非正报 CHART_INVALID；重复 chart_id 报 CHART_DUPLICATE，不允许静默覆盖已有图表；②已登记图表数超过 max_charts 报 CHART_LIMIT，上限在构造时固定，不允许运行中上调；③scale 小于 1 时按向上取整换算像素，宽度 125、scale 0.5 时占 63 像素而不是 62，四舍五入会少一列，最后一列采样越界变黑；④图集尺寸非正或元组任一维非正报 ATLAS_INVALID_SIZE，元组里的非整数同样拒绝；⑤装箱顺序按缩放后面积降序、面积相同按 chart_id 升序，比较的是换算后的像素面积，同一组图表不管登记先后，pack 结果必须完全一致；⑥padding 在矩形四周各预留一份，两个图表相邻时中间缝宽是两倍 padding，只在一侧留会让相邻图表互相串色；⑦rotatable 为真时允许旋转 90 度，只交换占位宽高，padding 不因旋转变化，旋转后仍按四周预留；⑧任一张图表装不下时整次 pack 报 PACK_FAILED，detail 带 chart_id；失败不得改动上一次成功留下的分配表与占用率，撤掉问题图表后重试必须能成功，不能因占用被污染继续报满；⑨pack 成功后 assignments 与返回值一致，occupancy 为已占面积除以图集面积，已占面积包含 padding 占位，空图集为 0.0；⑩remove_chart 删除不存在的条目返回 False，删除后 repack 不再包含该图表，删除已装箱的图表不影响其他图表当前分配；⑪repack 重新摆放当前全部图表，成功的 pack 与 repack 各计一次 packs，失败只计 failures；⑫snapshot 返回 version、padding、max_charts、charts、assignments、atlas、stats 七个键，atlas 为 [宽, 高]，深拷贝，结构非法报 PACK_SNAPSHOT_INVALID 且原状态不变。

硬约束：add_chart、remove_chart、pack、repack 会在烘焙线程与资源导入线程之间并发调用，登记与装箱必须串行，同一批图表并发登记后一次 pack 要全部落下，不得漏图或串号；失败必须整次回退，分配表、占用率与统计回到调用前，不能留下半套占位；同一输入重复 pack 逐字节一致，禁止依赖字典遍历顺序，排序比较器要把面积与 chart_id 都比到。

验收：python3 -m pytest -q tests 15 条必须全过；不得改测试、跳过、按固定输入写死；并发与重启恢复自行验证；只做本地实现，不引入外部依赖。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- name: batch52-py-game-b-02
- domain: 游戏、图形与多媒体
- sub: 图形渲染
- type: Bugfix
- module: lightmap_chart_packer
- typeName: LightmapChartPacker
