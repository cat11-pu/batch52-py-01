# batch52-py-safety-c-14

## 题面

某开源镜像站的运维这周处理了两起供应链告警：一起是某个包在安装阶段从环境变量为 CI 的分支里下载远程脚本并执行，事后静态扫描报告却写着低风险；另一起是恶意逻辑藏在安装脚本导入的本地模块里，扫描器只看安装脚本本身，整包被判成干净。范围是 gsb/batch52-py-safety-c-14 的 package_hook_auditor.py，类 PackageHookAuditor，负责审计安装阶段会执行的钩子脚本，按危险调用与可达性打分并给出隔离建议。

公开接口：PackageHookAuditor(*, max_file_bytes=524288, max_statements=4000, max_scan_seconds=5.0, include_imports=True)；audit_file(path)；audit_package(path)；walk_branches(node)；score(call_chain)；verdict()；report(path=None)；findings(path=None)；rules()；snapshot()；restore(state)；stats()。拒绝一律抛 HookAuditError(code, detail)。

要修的地方：①危险调用按四类规则打分：进程调用 40、动态求值 25、网络下载 20、安装目录越界写入 30，findings 里每条带规则名、行号、目标限定名、权重、可达性与折算分；②可达性按上下文折算：模块顶层 1.0、函数体 0.8、类体 0.7，条件与循环体再乘 0.9；③score 接受规则名或带 rule 与 reachability 的映射，逐条折算后求和并封顶 100，未知规则报 HOOK_RULE_UNKNOWN，链条不是序列报 HOOK_CHAIN_INVALID，可达性不在 0 到 1 之间报 HOOK_REACHABILITY_INVALID；④危险调用写在环境变量条件分支里时，只扫顶层无条件语句会把整包判成低风险，必须遍历所有分支并按可达性加权，否则安装即执行的投毒会漏过；⑤危险调用藏在安装脚本导入的项目内本地模块里，只扫安装脚本本身会漏掉，要跟随一层本地导入；⑥构建期元数据里的构建后端声明同样会执行代码，要把它纳入同一套评分；⑦结论阈值：折算分达到 70 判 HIGH、达到 40 判 MEDIUM、大于 0 判 LOW、为 0 判 CLEAN，没有任何审计时 verdict 返回 UNKNOWN；⑧报告带路径、内容哈希、危险项、折算分、结论、截断位与原因；文件超过 max_file_bytes、语句数超过 max_statements 或总时延超过 max_scan_seconds 时按可疑处理：报告标为截断、原因写清、结论 SUSPICIOUS、分数记 100，不能当成干净放行；⑨源文件不存在或无法解析报 HOOK_FILE_ERROR 与 HOOK_PARSE_ERROR，失败不计入审计数；⑩同一内容哈希只审计一次，第二次直接返回缓存结论并计入命中，缓存命中不重复累加危险项；⑪walk_branches 返回带行号、语句种类与可达性的节点清单，入参不是语法树报 HOOK_NODE_INVALID；⑫snapshot 是深拷贝，含 version、reports、counters 三项，restore 遇到缺字段或类型不对报 HOOK_SNAPSHOT_INVALID 且不动现网缓存，stats 固定返回 files_audited、cache_hits、findings、high、medium、low、clean、truncated、packages、restores。

硬性约束：多包并发审计共享缓存、计数与结论表，写入缓存和累加计数要持同一把锁，六路并发下审计数与危险项不得丢；快照恢复后已审计报告、内容哈希索引与各计数要与中断前一致。

验收：python3 -m pytest -q tests 15 条全过；不得改测试、跳过或按固定输入写死；并发与重启自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 漏洞检测与攻防
- type: Bugfix
- module: package_hook_auditor
- typeName: PackageHookAuditor
