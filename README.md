# batch52-py-game-a-28

## 题面

石板路斜着看会拉出一层丝，站在墙角贴着地面看时帧率从六十掉到十几；远处的砖缝还会上下错位，像高度图贴反了。玩家把镜头压到接近平行地面时，画面边缘先出现一条条拉伸的纹理，随后整块地面开始闪。排查发现视差采样沿视线在高度图里步进，步进数直接按夹角的余弦放大，角度越斜越夸张，也完全没有理会屏幕导数和高低 mip。范围是 gsb/batch52-py-game-a-28 的 parallax_height_sampler.py，类 ParallaxHeightSampler，负责采样、mip 选择、缓存失效与状态快照。现在材质线程各自拿一份缓存，换图之后旧结果还在用，这也是边缘拉丝一直复现的原因之一。

公开方法：ParallaxHeightSampler(*, base_steps=8, max_steps=32, min_steps=4, grazing_fade_deg=12.0, height_scale=0.05, height_range=(0.0, 1.0), mip_levels=4, wrap_mode="wrap", cache_size=64)；step_count(cos_angle)；fade_for_angle(cos_angle)；sample(u, v, heights, width, height, view_dir=(0.0, 1.0), cos_angle=1.0)；wrap_uv(u, v)；mip_for(screen_derivative, distance)；set_height_range(low, high)；set_wrap_mode(mode)；invalidate_texture()；texture_version()；cache_key(u, v, mip)；cache_entries()；snapshot()；restore(state)；stats()。所有拒绝统一抛 ParallaxError(code)。sample 返回 SampleResult，含 u、v、hit、steps、faded、mip、cached；stats 至少给出 version、cache_hits、cache_misses、samples。

要修的点：① 步进数按 base_steps 除以视线与法线夹角的余弦向上取整，角度越斜步进越多，且不低于 min_steps；② 步进数有硬上限 max_steps，接近平行时不得把单像素步进放大到上百次，超出部分改用二分细化；③ 掠射角按 grazing_fade_deg 平滑淡出视差，角度越接近平行淡出越强，到零完全关闭；④ 光线从高度一向下步进，命中条件是纹理高度严格大于光线高度；⑤ 命中后返回偏移后的 UV，偏移量等于方向单位向量乘 height_scale 再乘步进比例；⑥ 高度偏移后的 UV 越界必须按 wrap 或 clamp 处理，不允许直接交给采样器，否则模型边缘拉丝；⑦ mip 选择要同时看屏幕导数与距离，不能只看距离，否则斜视角会采到高层 mip 导致高度错位；⑧ 高度范围下界不小于上界时抛 PARALLAX_INVALID_RANGE，步进参数、包裹模式与缓存配置非法抛 PARALLAX_INVALID_ARGUMENT；⑨ 高度图长度与宽高不符抛 PARALLAX_TEXTURE_MISMATCH，不得截断或补齐；⑩ 采样缓存以 UV、mip 与纹理版本为键，换图必须调用 invalidate_texture 使旧结果失效；⑪ 缓存条数受 cache_size 硬顶，超出按最旧淘汰；⑫ 快照要还原纹理版本、包裹模式、高度范围与统计，字段包含 version、wrap_mode、height_range 与统计，结构非法时抛 PARALLAX_SNAPSHOT_INVALID 且不改现有状态。

其中②⑥⑦是最容易漏的三处：掠射时的步进爆炸、偏移后越界不包裹、只看距离选 mip。其余各条也要落到具体分支，不能只在正对表面时看起来正常。

硬约束：采样会被多个材质线程并发调用，纹理版本推进与缓存读写必须一致，不能在换图过程中把新旧版本的结果混在同一个键下；进程重启后按快照恢复，版本号不能倒退，缓存与统计要与中断前对得上；单像素步进次数与缓存条数都是硬上限，任何视角下都不得超过。

验收：python3 -m pytest -q tests 15 条必须全过，不得改测试、跳过或按固定输入写死；并发采样与换图自行验证，把命令和结果留在交付里；只做本地实现，交付源码、测试输出与一页改动说明。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 游戏、图形与多媒体
- sub: 图形渲染
- type: Bugfix
- module: parallax_height_sampler
- typeName: ParallaxHeightSampler
