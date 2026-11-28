# batch52-py-game-b-22

## 题面

同一集内容两次导出对不上，QA 的逐帧对比工具满屏红框，正片重播两遍颗粒走向完全不同；暗场镜头里颗粒被统一压成一层灰雾，亮部又完全看不到颗粒；4K 画面放大后，平铺块之间出现一条条细网格。范围是 gsb/batch52-py-game-b-22 的 grain_synthesis_scheduler.py，类 GrainSynthesisScheduler，负责按帧生成确定性的胶片颗粒层，交给合成器叠加到画面上；同一素材无论正放、倒放、拖动进度条重算还是分码率转码，同一帧号的颗粒都必须对得上，否则 ABR 各档的颗粒会错位，成片也没法复现。

公开接口：GrainSynthesisScheduler(seed=0, tile=64, intensity=0.15, chroma=0.5)；configure(*, seed=None, tile=None, intensity=None, chroma=None)；seed_for(stream_id, frame_index)；frame_grain(stream_id, frame_index, width, height, luma=None)；luma_weight(mean_luma)；modulate(grain, mean_luma)；chroma_grain(stream_id, frame_index, width, height)；tile_offsets(width, height)；blend_overlap(left, right, overlap)；stats()；snapshot()；restore(state)；reset()。参数与尺寸非法一律抛 GrainError(code)，错误码要能区分配置非法、尺寸越界与快照损坏。

故障与边界：①颗粒种子只由调度器种子、流标识与绝对帧号决定，不能用内部调用计数器、当前时间或进程随机源，seed_for 返回由这三者混出的无符号 64 位整数；播放到第 1000 帧再 seek 回来重算，两次颗粒图必须逐像素一致；②同一流不同帧号、不同流的同一帧号都要给出不同图案，避免整段画面复读同一块纹理；③颗粒值必须是浮点数并落在强度范围内，整帧均值接近 0，不能整体偏亮或偏暗；④传了亮度平面时按像素亮度逐点调制，暗部权重高、高光收敛，不能拿整帧平均亮度套一个统一系数；⑤亮度权重在亮度 0 时取 1.5、255 时取 1.0，中间线性递减，超出范围的亮度值要夹紧；⑥色度颗粒单独一层，强度由 chroma 控制，chroma 为 0 时整层为零，不能与亮度层共用同一份随机数；⑦平铺起点按 tile 的整数倍铺满画面，最后一列与最后一行允许越界由合成阶段裁掉，不能少铺一块；⑧重叠区按线性权重归一，常数输入拼接后仍是同一常数，接缝处方差不能塌陷；⑨宽或高小于 1、帧号为负、流标识为空都要报错，亮度平面长度与宽高不一致也要报错；⑩强度为负、tile 小于 1、色度超出 0 到 1、种子为负都要报错；⑪stats 给出渲染次数、覆盖像素数与平铺块数，键名为 renders、pixels、tiles，reset 只清统计不重置配置；⑫快照可序列化，恢复后配置与统计都在且不与原实例共享结构。

硬约束：渲染路径不持有全局可变随机状态，多线程并发渲染不同帧不得互相污染，统计计数要原子递增；同一帧的重算只依赖配置与帧号，seek、倒放与重复渲染不得引入额外状态；单帧像素数上限 6400 万，超出直接报错，不允许先生成再截断。

验收：python3 -m pytest -q tests 15 条必须全过；不得改测试、跳过或按固定输入写死；重算一致性与平铺自行验证；只做本地实现，不引入外部依赖。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 游戏、图形与多媒体
- sub: 音视频处理
- type: Bugfix
- module: grain_synthesis_scheduler
- typeName: GrainSynthesisScheduler
