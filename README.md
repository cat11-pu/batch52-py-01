# batch52-py-game-b-30

## 题面

同一批素材压出来之后，红蓝边缘总有一像素宽的彩边：人物红披风的外轮廓上挂一条青边，蓝色字幕条下沿泛紫，逐帧放大看，彩边正好压在亮度边缘的右侧一整像素；奇数宽度的片子问题更明显，右边还缺一条窄边，最后一列直接没有内容，缩放窗口时这条缺失还会跟着窗口宽度变化。二次转码之后颜色又淡一层，同一段素材转三轮就能看出明显褪色。奇怪的是同一份工程在另一台机器上只换了个缩放模式就完全正常，说明问题出在色度与亮度的相位对齐上，而不是编码器本身。

范围是 gsb/batch52-py-game-b-30 的 chroma_siting_converter.py，类 ChromaSitingConverter 负责 4:4:4、4:2:2、4:2:0 之间的色度格式转换，异常统一抛 ChromaSitingError(code, detail)。

公开接口：ChromaSitingConverter()；configure(src_format, dst_format, siting, bit_depth=8)；convert(planes)；chroma_shape(width, height, fmt=None)；output_shape(width, height)；phase_offsets()；is_identity()；value_limits()；reset()；stats()；snapshot()；restore(state)。

要修的地方：①configure 的 src_format、dst_format 只认 4:4:4、4:2:2、4:2:0 三个字符串，siting 只认 left 与 center，bit_depth 只认 8、10、12，大小写与多余空格都不放过，任一不满足报 CS_INVALID_CONFIG，失败时原有配置不变；②chroma_shape 按格式的水平和垂直子采样倍数给出色度平面尺寸，output_shape 按目标格式给出 y、u、v 三个尺寸；③center 对齐的色度样本坐在两个亮度像素的正中间，降采样按半像素相位取相邻像素的平均值，不能直接拿偶数列；left 对齐的色度与亮度首像素重合，水平与垂直相位都是零；④phase_offsets 返回当前配置的水平与垂直相位；⑤4:2:0 与 4:2:2 升到 4:4:4 时按相位做插值，边缘不许越界取样本；⑥奇数宽高时色度平面按向上取整算尺寸，多出来的最后一列与最后一行复制边界像素，不许丢样本；⑦planes 必须同时带 y、u、v，各平面等宽等高的矩形，u、v 尺寸要等于源格式的色度尺寸，样本必须是落在该位深取值范围内的整数，浮点或越界一律报 CS_INVALID_PLANE；⑧convert 返回全新平面，不和入参共享任何行；⑨源格式与目标格式相同时直接逐样本拷贝，输出与输入逐字节相同；⑩中间结果按半上舍入，重复转换不许累积退色；⑪reset 把三个计数清零并保留配置；⑫stats 给出 frames、input_samples、output_samples，samples 按平面样本总数累计；⑬snapshot 给深拷贝，restore(state) 结构不符报 CS_SNAPSHOT_INVALID 且原状态不变。

硬约束：convert、configure、reset、restore 会被预览线程与导出线程两路并发调用，必须共用同一把锁，配置与三个计数不得出现半更新，同一帧在任意并发时序下都必须得到同一份平面；单帧宽度与高度上限 8192、位深只允许那三档，超限一律报 CS_INVALID_PLANE 而不是截断或按默认值兜底；重启后按 snapshot 恢复，格式、对齐方式、位深与三个计数逐项一致。

验收：`python3 -m pytest -q tests` 的 15 条用例全过；不得改测试、跳过或按固定输入写死；并发与重启场景自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 游戏、图形与多媒体
- sub: 音视频处理
- type: Bugfix
- module: chroma_siting_converter
- typeName: ChromaSitingConverter
