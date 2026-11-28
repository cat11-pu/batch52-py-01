# batch52-py-safety-c-24

## 题面

邮件网关这周拦下一批带宏的报价单附件，人工复核时才发现问题：宏挂在文档关闭事件上，打开时毫无动静，关闭文档才拉取外部脚本执行，工具却只认文档打开与自动执行两个入口，把这批样本判成无宏风险放行；另一批样本把命令拆成十几段字符位移拼接，工具只还原一层，剩下的片段原样留在报告里；还有人拿一张过期签名当作放行理由，签名只说明来源，不能说明宏本身不危险。样本每天上千份，漏一份就可能有一台终端中招。范围是 gsb/batch52-py-safety-c-24 的 macro_threat_analyzer.py，类 MacroThreatAnalyzer，负责从办公文档里提取宏流、识别自动触发入口、还原混淆字符串，并按危险调用与签名状态给出分级。

公开接口：MacroThreatAnalyzer(*, max_streams=16, max_rounds=4, max_seconds=10.0, cache_size=64)；extract_streams(path)；auto_entrypoints(code)；deobfuscate(expr)；dangerous_calls(code)；score(calls)；analyze(path)；verdict()；stats()；snapshot()；restore(state)；reset()。拒绝操作抛 MacroError(code, detail)。

故障与边界：①文档必须是可读压缩包，路径不存在抛 MACRO_ARCHIVE_UNREADABLE，非压缩包抛 MACRO_ARCHIVE_INVALID；②宏流数量超过 max_streams 抛 MACRO_STREAM_LIMIT，不得只取前几条；③宏流按部件名排序，逐条记录长度与内容摘要；④自动触发入口要覆盖整张入口表：文档打开与关闭、自动执行、工作簿打开与激活、关闭前事件、工作表激活、新建文档，大小写不敏感，按表内固定顺序返回，重复入口去重；⑤非字符串代码抛 MACRO_CODE_INVALID，空表达式或非字符串表达式抛 MACRO_EXPR_INVALID；⑥字符串拼接与字符位移要按表达式求值到常量，多次位移要一轮轮还原到不再变化，不能只替换一次；⑦Shell 语句与 WScript.Shell 字符串分开计，前者是危险调用，后者只算对象创建；⑧危险调用按权重求和并封顶 100，重复调用不重复计分；⑨入口存在且危险调用足够重判 malicious，只有轻量调用判 suspicious，无宏判 clean；⑩签名只降低可疑度，不能把带危险调用的宏直接判白；⑪同一内容哈希只分析一次，重复分析返回缓存结果；⑫快照深拷贝，非法结构抛 MACRO_SNAPSHOT_INVALID 且原状态不变。

硬约束：宏流数量、反混淆轮数与单文件分析时长都是硬上限，超时按可疑处理而不是无限等；并发分析多个文档共享缓存与计数，加锁且不丢数字；缓存按内容哈希幂等，同一文件重复分析不得重复计分；快照恢复后宏流摘要、缓存与计数都在。整批扫描有时间预算，不能因为一个畸形压缩包或一段展开不收敛的表达式卡住。

验收：`python3 -m pytest -q tests` 15 条必须全过；不得修改测试、跳过或用固定输入写死；并发与重启自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 漏洞检测与攻防
- type: Bugfix
- module: macro_threat_analyzer
- typeName: MacroThreatAnalyzer
