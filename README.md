# batch52-py-safety-c-29

## 题面

合规巡检这周给出一份自相矛盾的报告：一批本该判不通过的宿主被判成合规，租户随后被调度到仍开着同时多线程的机器上；另一批机器的微码落后该型号要求的版本三个版次，报告里照样写着已缓解。安全同事把报告和主机自己的状态条目逐行比对，发现结论几乎都来自对状态前缀的粗读。范围是 gsb/batch52-py-safety-c-29 的 side_channel_mitigation_guard.py，类 SideChannelMitigationGuard 负责读取主机暴露的漏洞缓解状态条目，按处理器型号与微码版本确定必需缓解集，逐项核对实际状态并给出合规结论，异常一律抛 MitigationError(code, detail)。

公开接口：SideChannelMitigationGuard(*, max_status_entries=4096)；normalize_state(text)；parse_status(text)；required_for(cpu_model)；smt_sensitive()；evaluate(entries, *, cpu_model=None, microcode=None)；record_baseline(cpu_model, microcode, entries)；baseline()；drift(baseline)；snapshot()；restore(state)；stats()。entries 是 parse_status 的返回值，即名称到 {state, smt} 的字典，state 取 mitigated、vulnerable、not_affected、unknown 四类，模块常量 STATES 与 SMT_SENSITIVE 保持现有取值。

要修的地方：①normalize_state 把一段状态文本归成四类：含 Mitigation 前缀判 mitigated，含 Vulnerable 判 vulnerable，含 Not affected 判 not_affected，其余一律 unknown，不做异常抛出；②parse_status 按行解析“名称: 详情”，名称去空白后作键，返回名称到 {state, smt} 的字典，空文本、全空白或没有冒号的行报 MITIGATION_STATUS_INVALID，一次解析超过 max_status_entries 行报 MITIGATION_STATUS_TOO_LARGE；③详情里出现 SMT Host state unknown 时该条 smt 记 unknown，出现 SMT disabled 记 off，出现 SMT Host state on 记 on，没有提到记 None；④状态为已缓解但同时多线程宿主状态未知时不能直接判合规，对同时多线程敏感项（l1tf、mds 一类）要叠加线程状态判为待确认并要求关掉同时多线程，否则存在残余风险的主机会被标成合规；⑤required_for 返回 cpu_model、min_microcode、requirements 三项，intel-xeon-v3 的必需项为 l1tf、mds、meltdown 且最低微码 0x43，intel-core-v2 为 meltdown、spectre_v2 且最低微码 0x2a，amd-epyc-v1 没有必需项，必需项按名称升序返回，未知型号报 MITIGATION_MODEL_UNKNOWN；⑥微码版本低于该型号必需的版本时，即使状态显示已缓解也要判为待确认，版本必须纳入判定；⑦evaluate 对每个必需项给出 compliant、pending、vulnerable 三档，整体取最差，条目按名称升序排进 items，blocking 列出不满足项，missing 列出条目里缺失的必需项；⑧状态为不受影响的条目判 compliant；不受影响与未知不能合并，未知要按待确认输出而不是合规；⑨必需项在条目里缺失时按待确认计入并进 missing；⑩entries 为空报 MITIGATION_EMPTY_INPUT；⑪record_baseline 记录型号、微码与逐项状态，baseline() 返回副本，drift(baseline) 与给定基线比对，返回变化的（名称、旧状态、新状态）元组，没有变化返回空元组，微码或型号变化也要报出来；⑫snapshot() 含 baseline 与 stats 两项，stats 里是 parsed、evaluated、drifts、baselines 四个计数，restore(state) 结构不符报 MITIGATION_SNAPSHOT_INVALID 且原状态不变。

硬约束：多核状态是并发采集的，解析与评估共用同一把 threading.Lock，评估过程中不得读到半份条目；单次解析条目数有硬顶；重启后按快照恢复基线，drift 要能把重启前后的差异报出来。报告要发给租户和外部审计，结论一旦判错，后续的整改与赔付都跟着错。

验收：`python3 -m pytest -q tests` 的 15 条用例必须全过；不得改测试、跳过或按固定输入写死；并发与重启场景自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 系统安全
- type: Bugfix
- module: side_channel_mitigation_guard
- typeName: SideChannelMitigationGuard
- file: side_channel_mitigation_guard.py
