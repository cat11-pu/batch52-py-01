# batch52-py-safety-c-07

## 题面

邮件网关这周收到一批奇怪工单：三个客户域在审计报表里一直显示通过，真实投递到收件方却被回 550，抓包发现对方解析器在 SPF 展开时因查询次数超限直接返回永久错误；另一个客户只把子域发件人换成严格对齐，报表仍判通过，同一封邮件的聚合样本数还翻了一倍。范围是 gsb/batch52-py-safety-c-07 的 dmarc_alignment_evaluator.py，类 DmarcAlignmentEvaluator，负责 SPF 机制展开、整链查询预算、DKIM 与 SPF 对齐、聚合报告登记。

公开接口：DmarcAlignmentEvaluator(*, max_lookups=10, max_depth=8)；publish(domain, *, spf=None, dmarc=None)；record_for(domain)；parse_spf(record)；expand_spf(domain, ip)；check_alignment(from_domain, auth_domain, mode)；evaluate(message)；report_key(message)；pending_reports()；snapshot()；restore(state)；stats()。消息是 dict，含 from、mail_from、ip、dkim_domains、report_id；域名统一小写并去掉结尾点；拒绝时抛 DmarcError(code, detail)。

要修的行为：①parse_spf 要求记录以 v=spf1 开头，机制按原序放进 mechanisms，all 的修饰符单独放 all_qualifier（缺省 +，没有 all 机制时也取 +），redirect= 单独取；不以 v=spf1 开头或机制目标为空报 DMARC_PARSE_ERROR。②expand_spf 按机制顺序匹配 ip4，命中按修饰符给 pass、fail、softfail、neutral，matched 记该机制原文；include 目标通过才算命中，matched 记 include:目标域，目标解析永久错误时整条链 permerror 并记 SPF_INCLUDE_ERROR；没有机制命中且无 redirect 时按 all_qualifier 收尾。③redirect 只在没有任何机制命中时跟进，结果照搬目标域，命中记为 redirect:目标域；目标域没有记录记 SPF_MISSING，记录语法坏记 SPF_SYNTAX。④SPF 查询次数按整条展开链累计，include 与 redirect 目标里的机制一并计入，超过 max_lookups 直接按永久错误处理并单独记账，不能每进一层把计数器归零。⑤check_alignment 的 mode 只接受 relaxed 与 strict，其他值报 DMARC_MODE_INVALID；完全一致即通过，不一致给 fail 与 ALIGNMENT_MISMATCH。⑥严格对齐要求域完全一致，宽松对齐按组织域比较，子域发件人在两种模式下结论不同，不能都按组织域比。⑦evaluate 用 mail_from 的域做 SPF，dkim_domains 逐个按 relaxed 对齐；SPF 对齐通过或任一 DKIM 对齐通过即 pass，处置记 none；两者都不过记 fail 与 DMARC_FAIL，处置取 DMARC 记录的 p。⑧DMARC 记录解析出 p、sp、pct 与 rua，pct 只影响抽样上报、不改处置结论；没有 DMARC 记录时结论是 none、原因 DMARC_MISSING、处置 none，不能算成 fail。⑨聚合报告以报告标识为键幂等登记，同一标识重复投递只留一条，pending_reports 按标识升序；消息没带报告标识时用发件域与来源地址做 sha256 摘要取前 16 位十六进制作键。⑩快照是 dict，含 version、zones、cache、pending、stats，其中 zones、cache 与 stats 是 dict、pending 是列表，就地改写快照不影响运行状态；缺字段或 version 不是 1 报 DMARC_SNAPSHOT_INVALID 且不动现存状态。⑪stats 返回 zones、evaluations、spf_checks、dmarc_pass、dmarc_fail、dmarc_none、restores 七项。⑫include 与 redirect 的嵌套深度超过 max_depth 时立即停止展开并返回永久错误，原因记 SPF_DEPTH_EXCEEDED，不能继续往下递归。

硬性约束：并发评估共享查询缓存，加锁后计数与报告登记不得丢；快照恢复后区域数据、缓存、待上报报告一并还原，restores 加一；查询预算与展开深度都是硬顶，超限按永久错误处理而不是静默通过。

验收：`python3 -m pytest -q tests` 15 条全过；不得改测试、跳过或按固定输入写死；并发与重启自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 漏洞检测与攻防
- type: Bugfix
- module: dmarc_alignment_evaluator
- typeName: DmarcAlignmentEvaluator
