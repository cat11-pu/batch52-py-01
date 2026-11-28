# batch52-py-safety-c-01

## 题面

上周做源码审计时，报表里同一个文件被反复列出，同一处 `"SELECT ... WHERE id = " + uid` 一会儿被判成新问题、一会儿又归到别的模板下，人工核对了两天也对不齐基线；更麻烦的是一段本来已经参数化的查询被标成高危，而同一批真拼接的语句因为模板被拆成两条，反而没进可疑清单。请把落点在 gsb/batch52-py-safety-c-01 的 sql_concat_auditor.py、类 SqlConcatAuditor 的语句模板归集与报告链路补完整，后续所有扫描都走这一条链路。

公开接口：SqlConcatAuditor(*, max_findings=1000, max_template_len=8192, clock=None)；scan_file(path, text)；scan_many(files)；normalize_template(raw)；template_fingerprint(template)；placeholder_count(template)；allow_template(template)；is_whitelisted(template)；findings()；stats()；snapshot()；restore(state)。拒绝一律抛 SqlAuditError(code, detail)，单据结构用 Finding(path, line, template, fingerprint, kind)。

要修的地方：①一行源码里以 SELECT、INSERT、UPDATE、DELETE、WITH、REPLACE 任一关键字开头（大小写不敏感）的字符串字面量才算一条语句构建点，注释行与非 SQL 字面量整行跳过，行号按物理行从 1 计；②行内出现加号拼接时，每个动态操作数记一个占位符，kind 记 concat；③点 format 调用里的空花括号与带序号花括号按占位符处理，kind 记 format；④带 f 前缀的字面量里的花括号字段算占位符，kind 记 fstring；⑤没有动态操作数、占位符直接写在字面量里的语句 kind 记 param；⑥normalize_template 折叠空白：连续空白与换行折成一个空格，去首尾空白，末尾分号去掉后再去一次尾部空白；⑦所有占位风格在模板里统一成单个问号，placeholder_count 只数问号个数；⑧template_fingerprint 对归一模板取摘要，输出 16 位小写十六进制，同一模板重复取值必须一致，不同模板必须不同；⑨allow_template 登记的参数化模板按归一后的形态比较，命中白名单的语句不产生 Finding，并计入 whitelisted；⑩findings 按 path、line、fingerprint 三元组去重并按同一顺序稳定输出，重复扫描同一文件不再新增条目，被抑制的次数记 duplicates_suppressed；⑪stats 固定返回 files_scanned、statements_seen、findings、duplicates_suppressed、whitelisted、errors 六个键，不多不少。

硬约束：scan_many 用线程池并行处理多个文件，所有记账字段和去重集合由同一把锁保护，八路并发扫描同一批文件后的 findings 条数必须与串行扫描一致；快照是深拷贝，恢复后已报指纹、白名单与六个计数都要与中断前一致，恢复非法结构抛 SQL_SNAPSHOT_INVALID 且不动现存数据；去重键要跨扫描批次稳定，同一处语句第二次进来只能被抑制，不能重新编号。

还有三处容易做偏的边界单独点名：f-string 里的双花括号是字面量，遇到双花括号包着列名的写法时，它不能参与占位符识别，否则模板会多出一个占位符，跟已知安全模板对不上；跨多行的相邻字面量属于同一条语句的隐式拼接，模板要按拼接后的完整语句归一，不能按单行拆成多条不完整模板；占位符存在 %(name)s 与 %s 两种风格，归一化要把它们映射到同一占位类别，不然同一条语句会被拆成两个模板、白名单永远匹配不上。

验收：`python3 -m pytest -q tests` 的 15 条用例全过；不得改测试、跳过或按固定输入写死；并发扫描与重启恢复自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 漏洞检测与攻防
- type: Bugfix
- module: sql_concat_auditor
- typeName: SqlConcatAuditor
