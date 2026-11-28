# batch52-py-game-b-26

## 题面

语音房这两周一直在爆音：主播一开麦，部分机型上声音每几毫秒就咔一下，录音回放里能听到连续的噼啪声；抓下来的设备日志显示缓冲大小在 128 和 256 之间来回跳，CPU 占用也跟着一尖一尖。客服先按驱动问题处理，换了两个版本的声卡驱动、又调了系统电源计划，现象都没消失，最后把范围收窄到采集回调里的缓冲调度：每次回调都要重新决定下一块缓冲多大，这块逻辑既没有驻留窗口，也没有延迟上限的概念，欠载一发生就加、一稳定就减，设备于是每几毫秒重建一次缓冲。

范围是 gsb/batch52-py-game-b-26 的 audio_buffer_governor.py，类 AudioBufferGovernor 按回调稳定性调整设备缓冲，异常统一抛 AudioBufferError(code, detail)。

公开接口：AudioBufferGovernor(*, sample_rate=48000)；configure(ladder, target_ms, max_ms, dwell_callbacks)；allowed_ladder()；current_frames()；latency_ms()；on_callback(underrun)；is_degraded()；status()；warnings()；reset()；stats()；snapshot()；restore(state)。

要修的地方：①configure 的 ladder 必须是非空、严格递增的正整数序列，出现重复、非递增、非整数或 bool 一律报 BUF_INVALID_CONFIG，配置失败时原有档位与计数一个都不许动；②每个档位的延迟按 sample_rate 换算成毫秒，超过 max_ms 的档位要裁掉，裁掉时在 warnings() 里记一条 ladder-clipped，allowed_ladder() 只返回裁剪后的档位，同类告警只保留一条；③target_ms 大于 max_ms 时按 max_ms 处理并记一条 target-above-cap，不抛错；④配置完成后停在第一个延迟不小于目标延迟的档位，没有档位满足目标就取裁剪后的最高档；⑤on_callback 只接受 bool 类型的 underrun，其它类型报 BUF_CALLBACK_INVALID，返回值是下一次要用的缓冲帧数，还没 configure 就调用报 BUF_NOT_CONFIGURED；⑥欠载时升一档并把驻留进度清零，escalations 加一；⑦升档之后必须连续攒够 dwell_callbacks 次正常回调才允许降一档，正常回调本身要先把驻留进度加一，相邻两个回调之间不许出现升降来回跳；⑧已经处在允许阶梯的最高档时不得再加大缓冲，要转入降级状态并把 degraded_events 加一，之后每次欠载继续计数，降级状态只有 reset 或重新 configure 能清掉；⑨处在最低档时不再降档，deescalations 不动；⑩callbacks、underruns、escalations、deescalations、degraded_events 五个计数只增不减，重新 configure 也不清零；⑪status() 给出 tier、frames、latency_ms、dwell、dwell_target、degraded 六项，未配置时 tier 与 frames 为 0；⑫snapshot() 给深拷贝，restore(state) 结构不符报 BUF_SNAPSHOT_INVALID 且原状态不变；⑬reset() 把档位、驻留进度与降级标志清回初始值，五个计数一并归零。

硬约束：on_callback、configure、reset、restore 会被采集线程和配置面板两路并发调用，必须共用同一把锁，档位、驻留进度与五个计数不得出现半更新，任何时刻 current_frames() 都必须等于 allowed_ladder() 里的某一项；阶梯长度与采样率是硬顶，超限一律按配置错误报出，不许静默截断或扩容；重启后按 snapshot 恢复，档位、驻留进度、降级标志与五个计数逐项一致，恢复出来的缓冲仍要落在允许阶梯内。

验收：`python3 -m pytest -q tests` 的 15 条用例全过；不得改测试、跳过或按固定输入写死；并发与重启场景自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 游戏、图形与多媒体
- sub: 音视频处理
- type: Bugfix
- module: audio_buffer_governor
- typeName: AudioBufferGovernor
