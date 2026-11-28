# batch52-py-safety-c-03

## 题面

账号中心的搜索结果上周被人拿去枚举了整个目录：搜索框里输入的是 `*)(|(uid=*`，页面回来的是全公司的账号列表；同一次排查还发现运维脚本里手工拼出来的过滤器用了另一套转义规则，带逗号和加号的部门 DN 被拆成两段，改完一处另一处又坏。请把落点在 gsb/batch52-py-safety-c-03 的 ldap_filter_auditor.py、类 LdapFilterAuditor 的转义、构造与审计链路补完整，所有拼过滤器的入口和存量脚本的审计都走这里。

公开接口：LdapFilterAuditor(*, max_depth=8, max_items=16, max_entries=512, clock=None)；escape_filter_value(value)；escape_dn_value(value)；build_filter(template, values)；audit_expression(text)；filter_fingerprint(expression)；depth_of(text)；item_count(text)；violations()；audit_batch(expressions)；stats()；snapshot()；restore(state)。构造或审计不通过一律抛 LdapFilterError(code, detail)，审计结果用 AuditResult(ok, depth, items, codes)，审计账本条目用 AuditEntry(fingerprint, code, expression, count)。

要修的地方：①过滤器转义把反斜杠、星号、左右括号与空字节都换成两位小写十六进制的转义序列，其它字符原样保留；②DN 转义是另一套规则，反斜杠、井号、双引号、加号、逗号、分号、尖括号与等号各有自己的处理，首尾空格也要转义，两套入口不得互相调用；③build_filter 把模板里的花括号槽位按名字替换成转义后的值，槽位缺值抛 LDAP_MISSING_VALUE 并在 detail 里带槽位名；④模板嵌套深度超过 max_depth 抛 LDAP_DEPTH_EXCEEDED，超限是整份报错不是截断；⑤顶层组内直接子项数超过 max_items 抛 LDAP_ITEMS_EXCEEDED；⑥depth_of 返回括号嵌套最大深度，item_count 返回顶层组直接子项个数，叶子项记 0；⑦audit_expression 对空串返回 LDAP_EMPTY_FILTER，对括号不配对返回 LDAP_UNBALANCED_PARENS，多个问题按固定顺序全部给出；⑧只有失败的结果进账本，同一指纹与原因码只累加次数，重复审计计入 suppressed；⑨filter_fingerprint 对表达式取 16 位小写十六进制摘要，同一表达式必须稳定，不同表达式必须不同；⑩stats 固定返回 audits、built、escaped、violations、suppressed 五个键，violations 按指纹与原因码升序输出。

硬约束：audit_batch 用线程池批量审计，账本与计数由 threading.Lock 保护，六条表达式并发进来后 audits 必须等于输入条数；快照是深拷贝，恢复后账本与五个计数都要在；账本封顶 max_entries 条，超出淘汰最早一条。

还有三处要单独点名：用户输入 `*)(|(uid=*` 拼进 (uid=输入) 时，只转义星号的写法会让右括号提前闭合过滤器，实际生成一条把全目录都匹配上的过滤条件，必须先把左括号、右括号、星号、反斜杠与空字节一起转义再拼装；DN 里的逗号、加号、引号与分号要单独转义，跟过滤器转义混用会把合法 DN 拆成两段，两套转义要有独立入口；深度与逻辑项数量必须有硬上限，自引用模板或几百层嵌套在解析时不能把 CPU 耗光。

验收：`python3 -m pytest -q tests` 的 15 条用例全过；不得改测试、跳过或按固定输入写死；并发审计与快照恢复自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 漏洞检测与攻防
- type: Bugfix
- module: ldap_filter_auditor
- typeName: LdapFilterAuditor
