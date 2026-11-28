# batch52-py-game-b-17

## 题面

直播切到访谈场景后，主播的字尾和爆破音被削掉，安静时门又反复开合发出抽气声，同一套参数在 128 与 512 两种块大小下听感还不一样。这档节目是直播，出了事故不能靠后期修补，门的参数必须在开播前定死，所以门本身的行为要能被逐样本解释清楚。范围是 gsb/batch52-py-game-b-17 的 noise_gate_controller.py，类 NoiseGateController 是采样级噪声门，状态在 closed、attacking、open、holding、releasing 之间迁移。字尾被削是保持计时没走完就释放，抽气声是两个阈值贴得太近、门在开合之间反复横跳，块大小不一致则是增益斜坡按块推进而不是按样本推进。

公开接口：NoiseGateController()；configure(*, threshold_open_db, threshold_close_db, attack_ms, hold_ms, release_ms, lookahead_ms=0.0)；process(block)；state()；gain()；reset()；set_sample_rate(rate)；latency_samples()；stats()；state_history()；max_block()；threshold_gap()。拒绝一律抛 GateError(code, detail)。

要处理的现象与边界：①开启阈值必须严格高于关闭阈值，两者都在 -120 到 0 dBFS，顺序反了报 GATE_BAD_THRESHOLDS；②attack、hold、release 取 0 到 2000 毫秒，负值或超限报 GATE_BAD_TIMING；③前瞻取 0 到 200 毫秒，超出或为负报 GATE_LOOKAHEAD_TOO_LONG；④采样率取 1000 到 192000，越界报 GATE_BAD_RATE；⑤阈值比较用样本幅度换算的 dBFS，全零样本视为静音，电平高于或等于开启阈值才开门；⑥迟滞：门已开时，电平只要不低于关闭阈值就保持开启，不得因为落在两个阈值之间而开始释放；⑦跌破关闭阈值后先进入保持计时，hold_ms 走完才允许释放，hold_ms 为 0 表示不保持；⑧增益斜坡按样本推进，attack_ms 内从 0 线性升到 1，每样本步进 1/(attack_ms×采样率/1000)，第一个攻击样本就乘上步进后的增益，释放同理；⑨前瞻把检测提前，输出要延迟同样样本数保持对齐，输出样本数不得多出或少掉；⑩多声道块按各声道同一时刻的最大幅度做检测，同一块内所有声道共用一条增益；⑪块大小变化不改变逐样本结果，128 与 512 喂同一段音频的合并输出必须一致；⑫空块报 GATE_EMPTY_BLOCK，超过 max_block 的块报 GATE_BLOCK_TOO_LARGE；state_history 记录经历过的状态且不重复相邻同名状态。

第 ⑦ 条是这次尾音事故的根子：电平跌破关闭阈值十毫秒后又回到两个阈值之间，实现里一跌破就进了释放，保持计时形同虚设，尾音和爆破音被一起削掉。第 ⑨ 条要自己核对样本数，前瞻只应该把输出整体后移，不能在首尾多吐或少吐样本，否则对齐就散了。第 ⑪ 条要求在两种块大小下按样本合并后逐点相同，不能只看最终增益。

硬约束：同一实例的 process 会被音频线程与预览线程并发调用，状态机、保持计时与增益都要串行推进，统计计数不得丢失；单块样本数受 2 的 20 次方硬顶，超限当场拒绝；前瞻缓冲与保持计时都按毫秒换算成样本后保存，换算只在配置或采样率变化时做一次；reset 之后回到 closed、增益归零、历史只剩 closed。

验收：python3 -m pytest -q tests 的 15 条用例必须全过；tests 不允许修改、跳过或写死；保持计时、前瞻对齐与块大小一致性自行再验；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 游戏、图形与多媒体
- sub: 音视频处理
- type: Bugfix
- module: noise_gate_controller
- typeName: NoiseGateController
