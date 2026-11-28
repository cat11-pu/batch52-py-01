# batch52-py-safety-c-05

## 题面

渗透组的报告交上来以后我们才发现，站内搜索的参数早在半年前就被人用 XPath 注入了：注入点落在数值比较里，工具却一直报不可注入，因为那套载荷是给字符串上下文准备的，带引号的表达式塞到数值位置直接语法错误，真假两次响应一模一样；反过来另一个字符串注入点又因为两次响应只差几个字符，被判成噪声漏掉。请把落点在 gsb/batch52-py-safety-c-05 的 xpath_probe_sequencer.py、类 XPathProbeSequencer 的探测编排补完整，从基线采样到真假条件判定都走这一条链路。

公开接口：XPathProbeSequencer(*, budget_per_target=8, baseline_samples=3, max_targets=32, clock=None)；detect_context(sample)；build_ladder(context)；evaluate(true_resp, false_resp, baseline)；probe(target, param, sample, send)；probe_batch(jobs)；budget_left(target)；conclusion(target, param)；conclusions_for(target)；stats()；snapshot()；restore(state)。参数不合规抛 XPathError(code, detail)，载荷条目用 Probe(name, payload, expect_true)，结论用 Conclusion(target, param, verdict, requests)。

要修的地方：①detect_context 按注入点右侧的写法判上下文，等号紧跟引号判字符串上下文，等号紧跟数字判数值上下文，空样例抛 XPATH_SAMPLE_INVALID，判不出来抛 XPATH_CONTEXT_UNKNOWN；②build_ladder 对字符串上下文返回真条件在前、假条件在后的两条载荷，名字分别是 string-true 与 string-false，未知上下文抛 XPATH_CONTEXT_UNKNOWN；③evaluate 先用基线样本算均值与总体标准差，阈值取 1 与三倍标准差中的较大者；④真响应与假响应相对基线的偏移都超过阈值且方向相反时判 injectable，两者都在阈值内判 clean，其余判 inconclusive；⑤探针固定先发 baseline_samples 次空载荷采样基线，再按阶梯顺序发真条件与假条件，send 的调用顺序必须可复现；⑥每次 probe 消耗的预算等于基线采样数加阶梯条数，预算不足抛 XPATH_BUDGET_EXHAUSTED 且不发出任何请求；⑦budget_left 对没见过的目标返回整个预算，已消耗的按目标单独记账；⑧conclusion 在探测前返回 None、探测后返回结论，conclusions_for 按参数名给出该目标的全部结论；⑨probe 的 send 回调由调用方传入并返回整数响应特征值，模块不自己发网络请求；⑩stats 固定返回 probes、requests、injectable、clean、inconclusive、targets 六个键，不多不少；⑪probe_batch 用线程池处理多个目标，返回顺序与输入一致。

硬约束：同一目标的探测必须串行，不同目标之间必须真正并行，一个目标卡住不能拖住其他目标；快照是深拷贝，恢复后每个目标的剩余预算与已判定结论都要在；每目标请求预算与已登记目标数都是硬上限，超限是拒绝而不是扩容。

还有三处要单独点名：同一套载荷不能同时适用于字符串上下文与数值上下文，注入点落在数值比较里而载荷仍带引号时，表达式在数值位置语法错误、真假两组响应完全相同，会被判成不可注入，必须先按样例特征判定上下文再选对应阶梯；真假条件响应只差一个字符长度时，固定阈值会把真条件当噪声，要用基线多次采样的离散度估自适应阈值；同一参数重复探测要命中已有结论，不能每次重发整条阶梯把预算烧光。

验收：`python3 -m pytest -q tests` 的 15 条用例全过；不得改测试、跳过或按固定输入写死；并发探测与重启恢复自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 漏洞检测与攻防
- type: Bugfix
- module: xpath_probe_sequencer
- typeName: XPathProbeSequencer
