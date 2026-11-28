# batch52-py-game-b-27

## 题面

降噪开关上线之后，用户的反馈反过来了：人声一变大就削顶，安静段又冒出一阵一阵的水声，像有人在拧水龙头；同一段素材在单声道机器上听不出问题，放到立体声机器上，左边明明是静音，右边的底噪却被一起抹平了。工程这边把整条链路拆开比对，问题都落在频域降噪这一步：噪声谱整条链路只估了一份、重叠相加的归一化被写成了固定常数、每个频点的增益也没有下限，安静段被压到零之后又被下一帧拉回来，于是成了断续的水声。

范围是 gsb/batch52-py-game-b-27 的 spectral_denoise_planner.py，类 SpectralDenoisePlanner 负责噪声谱估计、逐频点增益与重叠相加重建，异常统一抛 SpectralDenoiseError(code, detail)；同文件另有模块级函数 hann_window(size)，返回长度为 size 的周期 Hann 窗元组。

公开接口：SpectralDenoisePlanner(*, channels=2, smoothing=0.6)；configure(fft_size, hop, over_subtraction=2.0, gain_floor_db=-18.0)；config()；estimate_noise(quiet_frames)；noise_profile(channel)；process(block)；set_bypass(enabled)；is_bypass()；frame_count()；reset()；stats()；snapshot()；restore(state)；hann_window(size)。

要修的地方：①configure 要求 fft_size 是不小于 64 的 2 的幂，hop 整除 fft_size 且 fft_size 除以 hop 落在 2 到 8 之间，over_subtraction 大于 0，gain_floor_db 落在 -120 到 0 之间，任一不满足报 SD_INVALID_CONFIG，config() 回读 fft_size、hop、over_subtraction、gain_floor_db、channels、smoothing 六项；②estimate_noise 的入参必须是非空列表，每个元素是长度等于声道数的声道列表，每个声道长度等于 fft_size 且元素为数值，否则报 SD_INVALID_NOISE；③估计之后 noise_profile(channel) 返回该声道 fft_size 除以 2 再加 1 个幅度值，数值非负，声道越界或非整数报 SD_INVALID_CHANNEL，没有估计时报 SD_NOISE_PROFILE；④process 的入参是长度等于声道数的声道列表，各声道等长且不短于 fft_size，元素为数值，否则报 SD_INVALID_BLOCK，输出与输入同声道数、同长度；⑤没有噪声谱就调 process 报 SD_NOISE_PROFILE；⑥重叠相加的归一系数必须由当前窗函数的平方和与实际 hop 一起算出，不许写成固定常数，静音输入必须还原成静音；⑦每个频点的增益要有下限，不能被压到 0，否则残留噪声会变成断续的水声，增益同时不得超过 1；⑧噪声谱按声道独立估计，一个声道安静不能把另一个声道的底噪抹掉；⑨set_bypass 只接受 bool，其它类型报 SD_INVALID_REQUEST，旁路开启时 process 不做任何频域处理，返回与输入逐样本相同且互不共享的副本，也不要求先有噪声谱；⑩frame_count() 返回累计样本数除以 hop 的整数部分，reset() 与 configure() 都要把它归零并丢掉旧噪声谱；⑪stats() 给出 blocks、samples、bypassed 三个数，samples 按每声道样本数累加、不乘声道数，reset() 把三个计数清零而旁路开关保持不变；⑫snapshot() 给深拷贝，restore(state) 结构不符报 SD_SNAPSHOT_INVALID 且原状态不变。

硬约束：process、estimate_noise、reset、restore 会被实时处理线程和设置面板两路并发调用，必须共用同一把锁，噪声谱、累积样本与三个计数不得出现半更新；fft_size 上限 4096、单块每声道长度上限 1 << 20，超限按参数错误报出，不许截断也不许静默扩容；重启后按 snapshot 恢复，几何参数、噪声谱、累积样本与三个计数逐项一致。

验收：`python3 -m pytest -q tests` 的 15 条用例全过；不得改测试、跳过或按固定输入写死；并发与重启场景自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 游戏、图形与多媒体
- sub: 音视频处理
- type: Bugfix
- module: spectral_denoise_planner
- typeName: SpectralDenoisePlanner
