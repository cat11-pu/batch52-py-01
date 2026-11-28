# batch52-py-safety-b-06

## 题面

容器平台这周的时间命名空间单子集中爆发：某个业务容器把 CLOCK_BOOTTIME 偏移从 +500 秒改成 -200 秒之后，容器里所有基于单调时钟的超时、重试和缓存 TTL 一起提前触发，长连接成片断开；紧接着又是两台容器之间的时差恒差一个固定量，回滚偏移以后容器里读到的启动时间反而比改动之前更早。范围是 gsb/batch52-py-safety-b-06 的 time_namespace_offset_guard.py，类 TimeNamespaceGuard，负责每个时间命名空间的偏移设定、时钟读数、跨命名空间换算、冻结与快照。

公开接口：TimeNamespaceGuard(*, max_namespaces=64)；create_namespace(ns_id)；remove_namespace(ns_id)；namespace(ns_id)；namespaces()；set_offset(ns_id, *, monotonic_offset_ns=None, boottime_offset_ns=None)；freeze(ns_id)；thaw(ns_id)；read_clock(ns_id, clock, host_ns)；to_host(ns_id, ns_value, *, clock="MONOTONIC")；convert_between(src_ns_id, dst_ns_id, value_ns, *, clock="MONOTONIC")；snapshot()；restore(state)；stats()。偏移一律用纳秒整数，时钟名只接受 MONOTONIC、BOOTTIME、REALTIME；create_namespace、freeze、thaw、remove_namespace、namespace 都返回 NamespaceState，namespaces 按 id 升序返回全部状态，设定结果用 OffsetChange 表示；拒绝时抛 TimeNamespaceError(code, detail)。

要修的行为：①新建命名空间的代次从 0 起、两个偏移都是 0、未冻结；命名空间 id 只允许字母数字与 . _ -，长度 1 到 64，空串、带空白、带斜杠一律报 TNS_NAMESPACE_INVALID，重复创建报 TNS_NAMESPACE_EXISTS，数量超出 max_namespaces 报 TNS_CAPACITY_EXCEEDED；②每次成功设定偏移代次加一，返回 OffsetChange 记录两个旧偏移、两个新偏移与 drift_ns，只给一个时钟时另一个时钟的偏移与旧值都不许动；③两个偏移都不给报 TNS_NO_OFFSET，非整数报 TNS_OFFSET_INVALID，非整数的 host_ns 报 TNS_READ_INVALID，被拒绝的设定不得改动代次与偏移；④偏移必须落在 -2^31 秒到 2^31 秒之间，越界报 TNS_OFFSET_OUT_OF_RANGE，不能取模回绕成一个看似合法的小值；⑤单调类时钟只进不退，把某命名空间的偏移从 +500 秒改成 -200 秒时不能让容器内的单调读数一次回退 700 秒，这种回退型设定要按 TNS_OFFSET_REWIND 拒绝，700 秒记进 drift_ns 供审计，两个偏移与原代次都不动，而 REALTIME 永远不受命名空间偏移影响；⑥read_clock 用 host_ns 加对应偏移算出命名空间读数，返回 ClockReading 带 host_ns、value_ns 与该读数的代次；⑦跨命名空间换算必须用两侧各自那一代的偏移做先减后加，不能拿主机当前偏移或某一侧的偏移顶替另一侧，否则两台容器的时差会出现系统性偏差；⑧冻结只拦设定不拦读数，冻结期间 set_offset 报 TNS_NAMESPACE_FROZEN，解冻后从冻结前的代次继续加一；⑨未知命名空间报 TNS_UNKNOWN_NAMESPACE、未知时钟名报 TNS_UNKNOWN_CLOCK，这两类拒绝不计入读数；⑩快照是 dict 深拷贝，含 version、namespaces（每个命名空间的代次、两个偏移、drift_ns、冻结位）与 stats，调用方就地清空或改写快照不得影响运行中的状态，缺字段、类型不对或代次为负都报 TNS_SNAPSHOT_INVALID 且不动现存状态；⑪remove_namespace 返回被删状态并把该命名空间从列表里去掉，之后对它的读写按未知命名空间拒绝；⑫stats 返回 namespaces、sets、rejected、reads、conversions、restores 六项，rejected 只统计被拒的设定请求，restores 统计成功恢复快照的次数。

硬性约束：设定与读数并发时，读者只能看到完整的一代，读到的偏移必须与同一代次匹配，不能出现新偏移旧代次或旧偏移新代次；快照恢复后各命名空间的偏移、代次、drift_ns 与冻结位一并还原，并从恢复的代次继续累加；同一组设定重复执行得到相同的代次序列，不依赖字典遍历顺序；命名空间总数受 max_namespaces 硬性限制，超限报错不静默扩容。

验收：`python3 -m pytest -q tests` 15 条用例全过；测试不许改、不许跳过、不许按固定输入写死；并发与重启自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 系统安全
- type: Bugfix
- module: time_namespace_offset_guard
- typeName: TimeNamespaceGuard
