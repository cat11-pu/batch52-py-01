# batch52-py-safety-c-10

## 题面

模糊测试流水线这周复盘时发现两件事：一次崩溃的复现样本在语料最小化之后找不到了，回归只能靠记忆重跑；另一个团队的两次最小化结果条数和顺序都不一样，前后没法对比。更糟的是崩溃样本被淘汰后，同一个缺陷在下一轮又被当成新发现，工时全花在重复定位上。范围是 gsb/batch52-py-safety-c-10 的 fuzz_corpus_minimizer.py，类 CorpusMinimizer，按覆盖边做贪心集合覆盖，保留崩溃与首发现样本，输出确定的结果集。

公开接口：CorpusMinimizer(*, max_samples=10000, max_edges_per_sample=4096)；add_sample(sha, edges, *, crash=False, first_seen=False)；remove_sample(sha)；samples()；coverage()；minimize(total_edges, *, max_selected=None)；result()；explain(sha)；snapshot()；restore(state)；stats()。sha 是 64 位十六进制，边是非负整数；拒绝时抛 FuzzError(code, detail)。

要修的行为：①add_sample 校验 sha 为 64 位十六进制、边为非负整数，重复 sha 报 FUZZ_DUPLICATE_SAMPLE，非法 sha 报 FUZZ_SAMPLE_INVALID，非法边报 FUZZ_EDGE_INVALID；样本数超 max_samples 报 FUZZ_CAPACITY_EXCEEDED，单样本去重后边数超 max_edges_per_sample 报 FUZZ_EDGE_LIMIT；边去重升序存进 Sample。②samples 按 sha 升序，coverage 返回全部边的升序并集，重复边只算一次；remove_sample 返回是否删到，未知编号返回假。③崩溃样本与首发现样本无条件进入结果集，即使它们的边已被别的样本完全覆盖也不能当成冗余淘汰。④覆盖边集合为空的新样本先保留一段宽限期，不能因为暂时不增加覆盖就立即丢弃。⑤贪心每轮取能新增最多未覆盖边的样本，覆盖数相同时按内容哈希升序取，直到全部覆盖或没有样本能新增；同覆盖数样本的顺序必须由内容哈希决定，不能依赖字典遍历顺序。⑥selected 与 result 都按 sha 升序；dropped 是未入选样本；uncovered 是 total_edges 中没被选中样本覆盖的边，total_edges 同样按非负整数校验、非法报 FUZZ_EDGE_INVALID；complete 只在 uncovered 为空且没被预算截断时为真；stopped_reason 取 DONE 或 BUDGET。⑦max_selected 是结果集条数硬预算，按先无条件保留再贪心的顺序取前几个，超出部分进 dropped，截断时 complete 为假、原因记 BUDGET；非整数或负数报 FUZZ_BUDGET_INVALID。⑧explain 按编号给理由：崩溃 SELECTED_CRASH、首发现 SELECTED_FIRST_SEEN、因覆盖入选 SELECTED_COVERAGE、被覆盖淘汰 DROPPED_COVERED、还没最小化 UNMINIMIZED、未知编号报 FUZZ_UNKNOWN_SAMPLE。⑨快照是 dict，含 version、samples、selected、dropped、stats，其中 samples、selected、dropped 是列表、stats 是 dict，就地清空或改写不影响运行状态；缺字段或 version 不是 1 报 FUZZ_SNAPSHOT_INVALID 且不动现存状态。⑩stats 返回 samples、minimizations、selected、dropped、coverage、restores 六项。⑪samples、coverage 与 result 都以元组返回，coverage 只统计仍在语料里的样本，删除后不得残留旧边，也不得因为调用方持有返回值而改动内部索引。

硬性约束：并发 add_sample 与 minimize 共享一份索引，加锁后样本数与结果不得丢；快照恢复后样本、结果集与统计一并还原，restores 加一；样本总数与单样本边数都是硬顶，超限直接拒绝不静默截断。

验收：`python3 -m pytest -q tests` 15 条全过；不得改测试、跳过或按固定输入写死；并发与重启自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 漏洞检测与攻防
- type: Bugfix
- module: fuzz_corpus_minimizer
- typeName: CorpusMinimizer
