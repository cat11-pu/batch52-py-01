# batch52-py-safety-c-11

## 题面

协议网关的模糊测试平台最近连着出问题：一次常规回归跑完，覆盖率报表显示状态机边几乎全覆盖，可同一个网关在人工复测里一按就出协议违例；另一次是测试进程把被测服务拖到连接数打满，值班同事重启服务才恢复。范围是 gsb/batch52-py-safety-c-11 的 protocol_fuzz_sequencer.py，类 ProtocolFuzzSequencer，负责按状态转移表生成报文、按响应码推进或重置会话，并把多会话的记账汇总到一份统计里。

公开接口：ProtocolFuzzSequencer(*, max_messages_per_session=48, max_reconnects=2, max_sessions=16)；load_model(states, transitions, *, version=1)；model()；open_session(session_id, *, now=None)；close_session(session_id)；reconnect(session_id)；next_message(session_id, state=None)；apply_response(session_id, state, code, *, outcome="response")；violation(session_id=None)；session_budget(session_id)；coverage()；fingerprint(sequence)；record_sequence(sequence, *, verdict)；snapshot()；restore(state)；stats()。拒绝一律抛 SequencerError(code, detail)。

要修的地方：①load_model 里 states 必须是非空、互不重复的非空字符串，第一个是起始状态；transitions 是「状态→报文→目标状态」的两层映射，出现未声明状态或空白报文整份模型拒绝，报 SEQ_MODEL_INVALID，失败时不得破坏已有模型；②同一状态下的报文按字典序轮转，走完一轮回到第一个，next_message 只登记待发报文、不推进状态，未知状态或未知会话分别报 SEQ_UNKNOWN_STATE、SEQ_SESSION_UNKNOWN；③apply_response 必须有一条待发报文，否则报 SEQ_NO_PENDING；2xx 与 3xx 按登记的那条边推进到目标状态并记该边已覆盖；其它 4xx 视为状态未推进，会话与连接都保留；5xx 记一条服务端错误违例并断开，违例记录带会话、序号、种类 SERVER_ERROR、状态、响应码与报文；④响应码只接受 100 到 599 的整数，类型或范围不对报 SEQ_RESPONSE_INVALID；outcome 只接受 response、timeout、disconnect；⑤服务端返回 421 表示连接将被关闭：必须按响应码表映射成会话重置，关掉当前连接、回到起始状态，并允许 reconnect 在新连接上重放剩余序列；把它当普通 4xx 继续在同一条连接上发报文，后续报文会全部无效却仍被算成已覆盖；⑥响应超时与连接断开要分开记账，超时只累加超时计数、不记违例也不推进状态，连接断开累加断开计数并回到起始状态；⑦每个会话的报文数与重连次数都有上限，超报文数报 SEQ_MESSAGE_BUDGET，重连超限报 SEQ_RECONNECT_LIMIT，重连只允许在连接已关闭的会话上发起；⑧open_session 的编号必须是唯一非空串，空白编号报 SEQ_SESSION_INVALID，重复报 SEQ_SESSION_EXISTS，并发会话总数超过 max_sessions 报 SEQ_SESSION_LIMIT，未加载模型时报 SEQ_NO_MODEL，成功时返回含编号、当前状态、已发报文数、重连数、连接位与耗尽位的会话状态；⑨同一序列按规范化后的序列指纹命中已有结论，重复执行只累加重复次数，不得把同一违例计成偶发，也不得重复计违例；verdict 只接受 VIOLATION 与 CLEAN，其它报 SEQ_VERDICT_INVALID；⑩coverage 返回 covered_edges（按状态、报文、目标排序的三元组）、total_edges、ratio 与 states_visited；⑪快照是深拷贝，含 version、model、sessions、counters、coverage、sequences，恢复非法结构报 SEQ_SNAPSHOT_INVALID 且现网状态一条不动；⑫stats 固定返回 models_loaded、sessions_opened、sessions_closed、messages_sent、timeouts、disconnects、resets、stalls、aborts、violations、sequences_recorded、restores。

硬性约束：多个会话并发执行时共享同一份模型、覆盖表与统计，开会话、发报文、应用响应都要持同一把锁，八路并发下 messages_sent 与各计数不得丢；快照恢复后未完成会话的当前状态、待发报文、已用报文数与重连次数必须与中断前一致，并从中断处继续推进。

验收：python3 -m pytest -q tests 15 条全过；不得改测试、跳过或按固定输入写死；并发与重启自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 漏洞检测与攻防
- type: Bugfix
- module: protocol_fuzz_sequencer
- typeName: ProtocolFuzzSequencer
