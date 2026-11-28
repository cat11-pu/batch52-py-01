# batch52-py-game-b-16

## 题面

母带导出的 16bit 文件在安静段有一层细碎颗粒噪，缓冲边界处还夹着周期性的哒声，客户用两套监听反复对比，认定问题出在降位环节。这批母带要在流媒体和电台两条线上同时交付，返工一次就是整张专辑重新导出，降位这一步必须一次做对。范围是 gsb/batch52-py-game-b-16 的 audio_bit_depth_shaper.py，类 AudioBitDepthShaper 负责把浮点样本降到目标位深，按声道返回整型样本，并在多次调用之间维护噪声整形的误差状态。颗粒噪多半是抖动方式不对，哒声来自误差状态在每个缓冲块开头被清掉，安静段的底噪则是静音输入没有拿到应有的抖动。

公开接口：AudioBitDepthShaper(*, bits=16, dither="tpdf", shaping=0.0, seed=None)；configure(*, bits, dither="tpdf", shaping=0.0)；process(samples, channels=1)；reset()；set_seed(seed)；clip_count()；lsb()；max_amplitude()；min_amplitude()；error_state(channel)；report()；config()；latency()。拒绝一律抛 AudioShapeError(code, detail)。

要处理的故障与边界：①位深只接受 8 到 24 的整数，否则 SHAPER_BAD_BITS；②dither 只认 none、rect、tpdf 三种，其余 SHAPER_BAD_DITHER；③shaping 取 0 到 0.95，越界 SHAPER_BAD_SHAPING；④声道数取 1 到 8，样本总数必须是声道数的整数倍且不超过 2 的 20 次方，违者分别报 SHAPER_BAD_CHANNELS 与 SHAPER_BAD_BLOCK；⑤非有限值的样本直接报 SHAPER_BAD_SAMPLE；⑥量化按四舍五入取最近整数，恰好落在两个整数中间时远离零，不做截断；⑦抖动以 1 个 LSB 为基准，tpdf 用两个均匀分布之差构成三角分布，rect 是半个 LSB 的均匀分布，none 不加抖动，构造参数里的 seed 与 set_seed 都要让抖动序列可复现；⑧shaping 把上一拍的量化残差乘以系数加回下一拍的目标值，残差等于目标值减量化输出；⑨process 收到的是交织排列的样本，第 c 个声道取下标 c、c+channels 依次往下，返回每个声道一条整型列表；⑩误差状态按声道跨调用保留，同一段音频一次处理与切成若干块处理，输出必须逐样本一致；⑪静音输入在开抖动时要给出非零抖动，关抖动时必须全为零；⑫饱和样本逐个计数并由 clip_count 汇总，输出钳在满量程，不能回绕成反相爆音。

第 ⑩ 条是这次返工的重点：误差状态一旦按调用清零，块与块之间就接不上，块边界会出现台阶，频谱上多出周期峰，听感上就是那声哒。导出链路会按几百个样本一块流式处理，也会整段一次处理，两种切法必须给出同一份样本。第 ⑫ 条同样要用负峰和正峰各试一次，饱和样本不能互相抵消，也不能靠回绕凑出响度。

硬约束：同一实例的 process 会被多个混音线程并发调用，误差状态、饱和计数与统计计数都要在锁内更新，并发下不得丢计数、不得串声道；单次处理的样本数受 2 的 20 次方上限约束，超出报错而不是悄悄分批；实例只保留每个声道一个残差值，内存不随音频长度增长；reset 之后误差状态、饱和计数与块统计全部归零，实例可以接着处理另一段素材。

验收：python3 -m pytest -q tests 的 15 条用例必须全过；tests 不允许修改、跳过或按固定输入写死结果；并发与 reset 复用自行再验；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 游戏、图形与多媒体
- sub: 音视频处理
- type: Bugfix
- module: audio_bit_depth_shaper
- typeName: AudioBitDepthShaper
