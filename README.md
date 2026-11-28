# batch52-py-game-b-01

## 题面

编辑器面板一滚动就出问题：上半屏内容被清成一片底色，下半屏却把滚动前的内容原样留着，列表像被撕开了一条缝；同一个面板连续拖动时，重绘区域越算越多，最后每帧都在清整屏，帧率从 60 掉到 20 出头；换一台机器做同样的操作，两次录到的重绘矩形顺序还不一样，回放对不上；值班同学只能把面板整块隐藏再恢复来绕过，用户投诉滚动一卡一卡。范围是 gsb/batch52-py-game-b-01 的 dirty_region_tracker.py，类 DirtyRegionTracker，负责把各控件报上来的 damage 矩形记账、合并，再按帧预算交给渲染端。

公开接口：DirtyRegionTracker(viewport_w, viewport_h, *, full_redraw_ratio=0.6)；set_viewport(w, h)；add_rect(key, rect)；add_scroll(dx, dy)；flush()；coverage()；set_budget(n)；budget()；pending_count()；snapshot()；restore(state)；stats()；reset_stats()。Rect 为不可变矩形，字段 x、y、w、h，另有 right、bottom、area()。拒绝抛 DirtyRegionError(code, detail)。

故障与边界：①同一 key 重复登记以最后一次为准，后一次的 damage 覆盖前一次，key 是控件的稳定标识，不能把两次的矩形都留在待绘表里；②两个矩形相交时按最小外接矩形合并，包含关系也按外层吸收，内层矩形不再单独返回，重叠部分只计一次面积；③边缘相接的矩形也要吸收，沿 x 轴与 y 轴分别判断，斜对角相接不算相邻；④互不相交的矩形保持分开，flush 输出按 (y, x) 升序，同一 y 再按 x 升序，不能依赖字典或集合的遍历顺序；⑤coverage 用并集面积除以视口面积，重叠区域不得重复计入，结果封顶 1.0，不是各矩形面积相加；⑥add_scroll(dx, dy) 表示内容位移，此刻之前登记的脏区要跟着位移，坐标允许为负并原样返回，不做裁剪，之后登记的坐标已经在新视口，不得再补一次位移；⑦多次滚动位移累加，先登记后滚动与先滚动后登记的补偿对象不同，两次滚动之间登记的矩形只吃最后一次之后的位移；⑧flush 返回本次要清的矩形后必须清空待绘区与滚动位移，第二次 flush 返回空列表，清空动作不能把旧矩形带进下一帧；⑨set_budget(n) 限制单帧矩形数，n 小于 1 报 DIRTY_INVALID_BUDGET；超出预算时优先合并并集浪费最小的一对矩形，结果只由输入决定，不能按插入顺序随意丢弃；⑩视口宽高非正报 DIRTY_INVALID_VIEWPORT，key 为空报 DIRTY_INVALID_KEY，矩形宽高非正报 DIRTY_INVALID_RECT；切换视口后待绘区清空，避免旧坐标落在新视口；⑪合并后的覆盖率越过 full_redraw_ratio 时改发一个覆盖整个视口的矩形，低于阈值仍逐个返回，两种结果不能同时出现，整屏矩形同样占一个预算位；⑫stats 固定返回 frames、rects_added、rects_returned、merges、full_redraws 五个整数，reset_stats 归零，被拒绝的登记不计入 rects_added。

硬约束：add_rect、add_scroll、flush、coverage 会被渲染线程与输入线程同时调用，登记不能丢、计数不能串号，多个线程各登记一条后 pending_count 必须等于条数；snapshot 是深拷贝，version 为 1，viewport 为 [w, h]，scroll 为 [dx, dy]，pending 为 [{"key": str, "rect": [x, y, w, h]}] 列表，恢复后待绘区、累计滚动、预算与统计都要在且不与实例共享结构，结构非法报 DIRTY_SNAPSHOT_INVALID 且原状态不变；flush 的输出顺序与预算合并结果只由输入决定，同一组登记重复执行得到同一份矩形列表。

验收：python3 -m pytest -q tests 15 条必须全过；不得改测试、跳过、按固定输入写死；并发与重启恢复自行验证；只做本地实现，不引入外部依赖。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- name: batch52-py-game-b-01
- domain: 游戏、图形与多媒体
- sub: 图形渲染
- type: Bugfix
- module: dirty_region_tracker
- typeName: DirtyRegionTracker
