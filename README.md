# batch52-py-safety-c-12

## 题面

靠布尔盲注判定给客户做黑盒评估的小组这周被投诉了两次：一次是对一个带随机广告位的搜索页，工具把整站所有参数都标成存在盲注，人工复核全是误报；另一次正好相反，一个真实的延时注入点因为服务端高峰本身慢，被工具判成无注入。范围是 gsb/batch52-py-safety-c-12 的 blind_injection_oracle.py，类 BlindInjectionOracle，负责基线采样、探测记账、阈值判定与结论快照。

公开接口：BlindInjectionOracle(*, baseline_samples=9, requests_per_target=60, cooldown_rounds=2, max_retries=3, min_threshold=24.0, threshold_factor=3.0)；sample_baseline(target, samples)；baseline(target)；probe(target, payload, *, round_index=0, length, elapsed_ms=0.0, status=200)；decide(true_stats, false_stats, *, target=None, mode="length")；budget(target)；verdicts(*, target=None)；targets()；reset_target(target)；snapshot()；restore(state)；stats()。拒绝一律抛 OracleError(code, detail)。

要修的地方：①基线采样只接受长度非负整数列表，空列表、负数、非整数一律报 ORACLE_SAMPLE_INVALID 且不落库，单次采样条数超过 baseline_samples 报 ORACLE_SAMPLE_LIMIT；②基线报告带样本、中位数、中位绝对偏差与阈值，阈值取离散度乘 threshold_factor 后与 min_threshold 的较大值，基线采样单独计数、不占探测预算；③探测必须给出 target、payload、轮次与观测值，缺失或负数报 ORACLE_PROBE_INVALID，失败不扣预算；④每个目标有请求预算 requests_per_target，用尽后再探测报 ORACLE_BUDGET_EXHAUSTED；⑤同一目标相邻轮次之间要有 cooldown_rounds 的间隔，退回到冷却期内的轮次报 ORACLE_COOLDOWN，同一目标同一轮次同一载荷最多重试 max_retries 次，超出报 ORACLE_RETRY_LIMIT；⑥判定只接受非空数值列表，两组类型不一致或为空报 ORACLE_STATS_INVALID，mode 只接受 length 与 time，其它报 ORACLE_MODE_INVALID；⑦长度模式比较两组中位数之差与阈值：达到阈值判 INJECTED，反向达到阈值判 INCONCLUSIVE，其余判 NOT_INJECTED，判定分数取差值绝对值并保留三位小数；⑧目标页面含随机广告位时，响应长度基线会在正负八十字节内抖动，阈值必须按基线离散度自适应放大（例如三倍中位绝对偏差并设下限），不能拿固定正负十字节去比，否则两组噪声会被判成显著不同、整站误报为存在注入；⑨时间模式必须先减去同一轮的基线时延再比较差值，直接用绝对时延会把高峰期的慢响应当成注入；⑩自带基线的目标调用 decide 时用该目标的阈值，没采过基线报 ORACLE_NO_BASELINE，预算耗尽的结论必须是未判定而不是无注入；⑪snapshot 是深拷贝，含 version、baselines、probes、decisions、budgets、counters 六项，restore 遇到缺字段或类型不对报 ORACLE_SNAPSHOT_INVALID 且不动现存状态；⑫stats 固定返回 baselines、probes、decisions、injected、not_injected、inconclusive、undetermined、budget_denied、cooldown_denied、restores。

硬性约束：同一目标的连续探测必须串行，不同目标可以并行；探测与判定共享预算和统计，用一把锁保护，八路并发下 probes 与各计数不得丢；快照恢复后基线、已用预算、最近轮次与历史结论都要与中断前一致，并从恢复处继续。

验收：python3 -m pytest -q tests 15 条全过；不得改测试、跳过或按固定输入写死；并发与重启自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 漏洞检测与攻防
- type: Bugfix
- module: blind_injection_oracle
- typeName: BlindInjectionOracle
