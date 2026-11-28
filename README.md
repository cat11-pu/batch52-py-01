# batch52-py-safety-c-08

## 题面

运维安全组在季度审计里两次被问住：一批临时文件写入函数明明是先检查再写入，告警台上却判为无风险，复核发现检查与写入之间隔着日志和异常处理；另一批是路径变量被 join 和格式化重新拼过，跟踪提前断掉。更麻烦的是，几条为止血加的抑制条目没有原因和审批人，把告警静悄悄关掉了。范围是 gsb/batch52-py-safety-c-08 的 toctou_window_auditor.py，类 ToctouWindowAuditor，在函数内跟踪路径变量，识别检查与写入、删除、重命名之间的可替换窗口。

公开接口：ToctouWindowAuditor(*, max_statements=4096)；audit_function(node)；track_path(name)；window_of(check_index)；suppress(rule_id, reason, *, approver, function=None, path=None)；suppressions()；findings()；audited()；snapshot()；restore(state)；stats()。node 是 dict，含 name 与 statements，每条语句是 index、verb、call、path 四项；verb 只认 check、write、delete、rename、rebind、log、other；拒绝时抛 AuditError(code, detail)。

要修的行为：①audit_function 校验 node 与语句：缺 name、statements 不是列表或元素不是 dict 报 AUDIT_NODE_INVALID；verb 不认识、call 为空、check 与写入类语句缺 path、索引重复、不从 0 开始连续递增，一律报 AUDIT_STATEMENT_INVALID；语句数超过 max_statements 报 AUDIT_NODE_TOO_LARGE；被拒的调用不计入 audits。②同一路径上 check 之后出现 write、delete、rename 即形成窗口，规则分别是 TOCTOU_WRITE、TOCTOU_DELETE、TOCTOU_RENAME；check 与使用之间夹日志、异常处理等语句不影响判定，跟踪持续到该路径重新绑定或改用文件描述符为止。③路径变量经字符串拼接、join 或格式化重新组装后仍指向同一文件，要把新表达式与旧变量认成等价并继续跟踪，不能就此断线。④同一路径同一使用语句只报一条窗口，取最早的检查语句。⑤结论按函数名、使用语句序号、规则名升序；track_path 汇总已审计函数的检查、使用、重新绑定序号，window_of 按检查序号取窗口，取不到报 AUDIT_WINDOW_UNKNOWN。⑥suppress 必须带原因与审批人，缺任一项的条目视为无效并拒绝，不能静默关闭告警；抑制可按函数与路径缩小范围，同一条件重复登记幂等。⑦重复审计同一函数按替换处理，不累加旧窗口，audited 保持首次审计顺序。⑧快照是 dict，含 version、audits、windows、suppressions、stats，其中 audits、windows、suppressions 是列表、stats 是 dict，就地改写快照不影响运行状态；缺字段或 version 不是 1 报 AUDIT_SNAPSHOT_INVALID 且不动现存状态。⑨stats 返回 audits、statements、windows、suppressed、restores 五项，statements 是已审计语句总数，windows 与 suppressed 都是当前有效条数。⑩suppressions 按规则名、函数、路径升序返回，同一条件重复登记只保留一条，原因与审批人取第一次登记的值；被抑制的窗口仍然留在快照与 windows 计数里，不能从台账中抹掉。

硬性约束：多函数并发审计共享同一份窗口与抑制台账，加锁后 audits 与 windows 不得丢；快照恢复后窗口、抑制台账与审计顺序一并还原，restores 加一；单函数语句数受 max_statements 硬顶，超限直接拒绝不截断。

验收：`python3 -m pytest -q tests` 15 条全过；不得改测试、跳过或按固定输入写死；并发与重启自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 漏洞检测与攻防
- type: Bugfix
- module: toctou_window_auditor
- typeName: ToctouWindowAuditor
