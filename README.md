# batch52-py-safety-c-16

## 题面

勒索事件复盘时发现行为链在检测台上是空的：终端采集到的"创建文件—写入文件—删除文件"三段调用都在，规则也没配错，可一条告警都没出。核对后才发现三段调用不是同一批上报，前两段在前一批，第三段在下一批才到。范围是 gsb/batch52-py-safety-c-16 的 api_sequence_detector.py，类 ApiSequenceDetector，负责按进程维护接口调用事件窗口，用滑动窗口匹配带通配与顺序约束的规则，命中后给出规则编号与证据序列。

公开接口：ApiSequenceDetector(*, max_events_per_pid=64, max_rule_len=8, max_stale_skew=1000)；add_rule(rule) 返回该规则的注册下标；rules() 按注册顺序返回规则编号；feed(event) 推进窗口并返回本次触发的命中；window(pid) 返回该进程当前窗口事件；match(rule, events) 只做判定不改状态；flush(pid) 结束该进程当前批次；hits(pid=None) 返回已上报的命中；retire(pid) 回收该进程全部状态；stats()；snapshot()；restore(state)。拒绝类异常统一为 SequenceError(code, detail)。

故障与边界：①规则为空、模式元素不是非空字符串抛 SEQ_RULE_INVALID，模式长度超过 max_rule_len 抛 SEQ_RULE_TOO_LONG；②规则编号重复抛 SEQ_RULE_DUPLICATE，且不影响已注册规则；③匹配必须是同一进程窗口内的连续子序列，顺序颠倒不算命中；④模式元素为 "*" 时匹配任意单个接口，元素以 "*" 结尾时按前缀族匹配，write* 命中 write_file 但不命中 read_file；⑤不同进程的事件绝不能拼进同一条规则；⑥窗口按事件时间戳升序排列，只保留最近 max_events_per_pid 条，淘汰最旧的；⑦命中里的 evidence 必须按模式顺序给出事件标识，first_ts 取该次拼接首个事件的时间戳；⑧同一（进程, 规则, 首事件时间）只上报一次，后续重复拼接不再产生新命中；⑨批次之间必须保留足够的窗口尾部，前一批末尾的调用与后一批开头的调用要能拼成完整链条再判定命中；⑩同一事件因采集端重传重复到达时，按事件标识幂等，窗口不能被推进两次；⑪时间戳比窗口最旧事件还早超过 max_stale_skew 的事件要丢弃并计入统计，不得插进当前窗口造成错配；⑫快照必须是固定五个键 version/rules/windows/ledger/stats 的结构，结构不合法抛 SEQ_SNAPSHOT_INVALID 且不改动在线状态。

硬约束：feed 会被多条采集线程并发调用，同一进程的窗口推进、去重台账与统计必须在锁内完成，不得丢更新也不得让窗口出现半推进；快照要能深拷贝落盘用于重启恢复，恢复后窗口事件顺序、去重台账与已报命中都要在；单进程事件数与规则长度是硬上限，超限报错而不是静默截断。

验收：python3 -m pytest -q tests 15 条全过；不得修改测试、跳过或用固定输入写死；并发与重启恢复自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 漏洞检测与攻防
- type: Bugfix
- module: api_sequence_detector
- typeName: ApiSequenceDetector
