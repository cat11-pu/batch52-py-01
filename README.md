# batch52-py-safety-r-04

## 题面

风控大屏上周连着亮红：一次是商品搜索接口把用户传来的关键词原样拼进了查询串，攻击者用一段带注释符的输入就把整张订单表拖走；另一次更隐蔽，攻击者先把恶意片段存进用户昵称，等后台的批量对账任务把昵称读出来拼进报表查询时才引爆，入口处的检查完全没有拦住；还有一次安全同学发现，页面上的表名下拉框被改成了一个没在清单里的表，接口照样给出了结果。范围是 gsb/batch52-py-safety-r-04 的 sqli_taint_guard.py，类 SqliTaintGuard，负责对 SQL 文本做词法拆分、污点追踪、参数化校验与二次注入回扫，任何一处放行都等于把数据库交给外部输入。值班同学还发现，出事那几次只留下成功放行的日志，被拦下的片段和位置都没记下来，事后复盘只能靠猜。

公开接口：SqliTaintGuard(*, max_findings=200)；register_source(source_id, *, kind="request")；mark_value(source_id, value)；sources()；allow_identifier(kind, name)；validate_identifier(kind, name)；analyze_query(sql)；check_parameterization(sql, params)；build_query(*, table, columns, where=())；record_persisted(table, column, taint_id)；scan_query(sql)；scan_second_order(sql)；findings()；stats()；snapshot()、restore(state)；其余公开方法见同文件；拒绝抛 SqliGuardError(code, detail)。

故障与边界：①已登记污点值在 SQL 中原样出现即判拼接注入，报 TAINT_CONCAT，位置取该值首次出现的下标；mark_value 遇未登记来源报 SOURCE_UNKNOWN，record_persisted 遇未登记污点报 TAINT_UNKNOWN；②单引号字面量内的内容不参与关键字与注释判定，连续两个单引号解码为一个引号，字面量内出现反斜杠转义的引号单独报 ESCAPE_BYPASS，且这个引号不结束字面量；③字面量外的 --、# 与 /* 报 COMMENT_STRIPPED，同类只报首次出现；④字面量外先后出现 UNION 与其后的 SELECT 报 UNION_INJECTION，位置取 UNION 起始下标；⑤字面量外的分号后面还有非空白内容报 STACKED_QUERY，语句结尾单个分号不算；⑥占位符数量与参数数量不一致必须报独立错误码 PARAM_COUNT_MISMATCH，不能按较短的一方放行，check_parameterization 返回 placeholders 与 params 两个数量；⑦表名与列名只做标识符校验，kind 不是 table 或 column、名字不是字母或下划线开头、含非法字符或为空，都报 IDENTIFIER_INVALID；不在白名单报 IDENTIFIER_NOT_ALLOWED，record_persisted 的库表与列同样校验；传入的值不走标识符白名单，也不允许拼进 SQL 文本；build_query 的输出形如 SELECT 列, 列 FROM 表，where 每项拼成 列 运算符 ? 并用 AND 连接，值只进 params，columns 为空报 QUERY_INVALID，运算符不在 =、<>、<、<=、>、>=、LIKE 之内报 OPERATOR_INVALID；⑧同一值先落库、再被读出拼进第二条查询时，要按落库记录继续追踪并报 SECOND_ORDER_INJECTION，不能只查入口拼接；⑨analyze_query 返回 placeholders、words、literals 三项，words 为字面量外以字母或下划线开头的连续词并统一大写，空 SQL 或未闭合字面量报 QUERY_INVALID；⑩findings 的 seq 从 1 递增、只保留最近 max_findings 条，按 seq 升序返回，每条含 seq、code、position、fragment，fragment 取命中的原文片段：注释取标记、UNION 取该词、分号取分号、反斜杠逃逸取两字符、拼接注入取该值至多前 32 个字符；各项检查相互独立，发现按 position 升序、同位置按 code 字典序排列；⑪stats 返回 sources、taints、scans、findings、persisted、statements 六个计数，findings 统计累计产生的发现条数；⑫快照固定含 schema、sources、taints、persisted、findings、stats 六个键，必须是可 JSON 序列化的深拷贝，结构不合法报 SNAPSHOT_INVALID 且原状态不变。

硬约束：登记、标记、扫描与留痕在同一把锁内完成，多线程并发扫描的 seq 不得重号、不得丢条；同一污染值重复标记按幂等处理只保留一个 taint_id，重复扫描同一 SQL 的发现顺序逐条一致；发现条数受 max_findings 硬顶，超限淘汰最旧，不能静默截断；快照恢复后污点、落库记录、发现与计数都要在，且不与实例共享结构，恢复失败的半份数据一律丢弃。

验收：python3 -m pytest -q tests 15 条必须全过；不得改测试、跳过、按固定输入写死；并发与重启自行验证；只做本地实现，不引入外部依赖。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 漏洞检测与攻防
- type: Bugfix
- module: sqli_taint_guard
- typeName: SqliTaintGuard
