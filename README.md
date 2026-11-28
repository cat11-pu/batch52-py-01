# batch52-py-safety-r-03

## 题面

审计平台这个季度被内审连着挑了三次：一次是运维误删了半个月的登录审计，重建日志后校验居然全绿，因为新链只对哈希没对序号；一次是同一条管理员操作记录被人挪到另一天的位置重放，流水看着完整，责任却落到了别人头上；还有一次按保留期清理历史数据后，剩下的区间再也出不了可验证的证明，检查方要求拿出清理前后的证据链时只能干瞪眼。更尴尬的是，有几段日志明明还在，却没人能证明它没被改过，也没人能说清中间少了哪几条。范围是 gsb/batch52-py-safety-r-03 的 audit_log_integrity_guard.py，类 AuditLogIntegrityGuard，负责审计日志哈希链的追加、校验、区间证明、保留清理与截断识别，任何一处判定放宽都等于让攻击者可以删改审计证据。

公开接口：AuditLogIntegrityGuard(*, max_records=5000)；append(payload, *, actor, now=None)；head()；record_count()；checkpoint(*, label="default", now=None)；checkpoints()；verify_chain(records)；verify_range(records, *, start_seq, end_seq, anchor=None)；detect_truncation(records, *, checkpoint)；compact(*, retain_after, now=None)；range_proof(*, start_seq, end_seq)；verify_range_proof(proof, records)；stats()；snapshot()、restore(state)；其余公开方法见同文件；拒绝抛 AuditIntegrityError(code, detail)。

故障与边界：①日志被截断后重新追加时，链头哈希与序号都要与 checkpoint 对上，区间校验必须序号与哈希双匹配，只比哈希会把伪造链头的重建日志判成完整；②同一记录重放到不同位置时按序号与哈希双匹配拒绝，位置换了就不再是原记录，不能只凭哈希通过；③清理保留期数据时必须留下可验证的区间证明，清理后仍能对已删除区间出具可复核的证明，不能一删了之；④记录序号从 1 连续递增，首条的 prev_hash 固定为 64 个 0，每条记录含 seq、actor、payload、prev_hash、hash、created_at 六个字段，head 返回 seq 与 hash，空链为 0 与 64 个 0；⑤append 的 payload 必须是可 JSON 序列化的对象、actor 必须是非空字符串，否则报 RECORD_INVALID 且不落库，入库前要深拷贝，调用方事后改自己的字典不得影响链；⑥记录总数受 max_records 硬顶，超出报 LOG_CAPACITY_EXCEEDED；⑦verify_chain 逐条重算哈希，payload 被改报 HASH_MISMATCH，prev_hash 断链报 LINK_MISMATCH，break_at 给出首个坏记录的序号；⑧checkpoint 返回 label、seq、head_hash、created_at，label 为空报 CHECKPOINT_INVALID；⑨verify_range 要求区间连续、首条 prev_hash 与 anchor 对上，锚点不接报 ANCHOR_GAP 或 ANCHOR_MISMATCH，区间内记录被改按 HASH_MISMATCH 报；⑩compact 只删除 created_at 严格早于 retain_after 的记录，返回删除条数并计入 compacted，不得重排剩余记录的序号；⑪range_proof 覆盖闭区间并返回 start_seq、end_seq、count、root，root 为 64 位十六进制，count 与 root 覆盖区间内每条记录的重算哈希，verify_range_proof 重算不一致必须返回假，区间越界报 RANGE_INVALID；⑫快照固定含 schema、records、checkpoints、compacted、stats 五个键，必须可 JSON 序列化且为深拷贝，结构不合法报 SNAPSHOT_INVALID 且原状态不变。

硬约束：追加、校验、清理与快照在同一把锁内完成，并发追加的序号必须连续、不重号、不丢记录；stats 返回 appended、checkpoints、verifications、breaks、compacted 五个计数，校验与清理不能互相打花计数；清理与校验互斥，不能一边删前缀一边有人在验区间；重启或快照恢复后链头、checkpoint、已清理区间与计数都要在，且不与实例共享结构；记录总数与校验耗时都是资源预算，超限要明确拒绝，不能静默截断；同一批记录重复校验必须幂等，不得改变链或计数。

验收：python3 -m pytest -q tests 15 条必须全过；不得改测试、跳过、按固定输入写死；并发与重启自行验证；只做本地实现，不引入外部依赖。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 漏洞检测与攻防
- type: Bugfix
- module: audit_log_integrity_guard
- typeName: AuditLogIntegrityGuard
