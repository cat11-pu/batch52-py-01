# batch52-py-safety-c-22

## 题面

持续集成流水线这两周出了两次事故：一次是拉取请求标题里塞了反引号，工作流把标题直接拼进命令脚本，构建机上的凭据被读走；另一次是标题先落到环境变量、脚本只引用变量，却同样被判成高危，几十个仓库的告警一起涌进来，处置同事干脆把整类告警静音，真正的注入反而没人看。更麻烦的是同一份工作流每次导出顺序不同，审计结果时有时无，仓库管理员已经不再相信这个结论。范围是 gsb/batch52-py-safety-c-22 的 ci_workflow_injection_auditor.py，类 CiWorkflowAuditor，负责解析流水线平台导出的工作流文档，判断表达式是否真的进入命令解释位置。

公开接口：CiWorkflowAuditor(*, max_steps_per_job=64, max_expression_len=512, cache_size=128)；parse_workflow(path)；parse_document(doc)；untrusted_contexts()；classify_sink(node)；find_sinks(workflow)；audit(workflow)；verdict()；stats()；snapshot()；restore(state)；reset()。拒绝操作抛 CiAuditError(code, detail)。

故障与边界：①工作流文档必须是对象，name 非空、on 为字符串或字符串列表、jobs 为非空对象，否则抛 CI_WORKFLOW_INVALID；②on 归一化成去重升序元组，permissions 支持写全量、读全量与分项对象三种写法，非法级别拒绝；③单作业步骤数超过上限抛 CI_STEP_LIMIT，不得静默截断；④文件读取失败抛 CI_WORKFLOW_UNREADABLE，JSON 解析失败抛 CI_WORKFLOW_INVALID；⑤文档摘要按规范化 JSON 计算，同一版本重复解析摘要一致；⑥classify_sink 只接收含 run、env 或 with 的节点，其余抛 CI_NODE_INVALID；⑦只有来自不可信上下文的表达式才算注入，密钥与编号类上下文不计；⑧表达式写入环境变量、脚本只引用变量属于中转写法，不能与直接插值同判；⑨with 动作输入里的表达式单独成档，风险低于命令脚本直接插值；⑩同一作业同一步骤同一规则只产出一条结论，重复表达式归并；⑪审计按摘要缓存，同一版本重复审计直接复用；⑫快照深拷贝，非法结构抛 CI_SNAPSHOT_INVALID 且原状态不变。

硬约束：审计结论必须按表达式是否进入命令解释位置给出，不能只看表达式是否出现；权限声明为全量写时即使脚本本身安全也要单独提升风险等级；触发器为拉取请求目标分支时可读到仓库密钥，必须与普通拉取请求分开定档。并发审计共享规则表与缓存，计数原子；同一文件版本重复审计结论幂等；快照恢复后缓存与计数都在。审计要能在几十个仓库上并行跑完，单份文档的步骤数不能拖垮整轮扫描，规则表与缓存必须跨仓库共享，不能每个仓库各算一遍。

验收：`python3 -m pytest -q tests` 15 条必须全过；不得修改测试、跳过或用固定输入写死；并发与重启自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 漏洞检测与攻防
- type: Bugfix
- module: ci_workflow_injection_auditor
- typeName: CiWorkflowAuditor
