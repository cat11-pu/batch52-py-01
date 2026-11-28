# batch52-py-safety-c-06

## 题面

基础设施团队这周连收两张单子：对象存储桶的读权限来自另一个模块的输出引用，扫描结论全部合规，事后人工核对发现七个桶对公网可读；同一批资源加了副本计数之后，按资源名出的结论又漏掉了取值不同的那个副本。两件事指向同一处：结论是按资源名和字面量拍出来的，跨模块与多实例的输入根本没进求值。范围是 gsb/batch52-py-safety-c-06 的 iac_misconfig_evaluator.py，类 IacMisconfigEvaluator，把模块描述解析成资源图，按策略输出带资源地址与证据的公开面、加密、日志和网络暴露结论。

公开接口：IacMisconfigEvaluator(*, max_resources=2048)；load_module(path)；resolve_ref(expr)；evaluate(policy_set, *, now=None)；add_waiver(waiver_id, *, rule_id, resource_pattern, expires_at, reason, approver)；waivers()；reevaluate(changed_paths, *, now=None)；graph()；snapshot()；restore(state)；stats()。模块描述是 JSON，含 module、resources（每项 kind、name、attributes）与 outputs；资源地址写成 kind.name；拒绝时抛 IacError(code, detail)。

要修的行为：①load_module 同一路径重复载入按替换处理，模块数与资源数不翻倍；两个模块出现同一资源地址报 IAC_DUPLICATE_RESOURCE；文件不存在报 IAC_LOAD_MISSING，结构不合法报 IAC_LOAD_INVALID，超出 max_resources 报 IAC_CAPACITY_EXCEEDED；graph 与返回的资源按地址升序。②resolve_ref 认 kind.name.attr 与 module.模块名.输出名，输出值再指向资源属性时继续跟，最多四跳；空串或纯空白报 IAC_REF_INVALID。③引用解析不出来时必须记成 unknown 并按保守方向告警，不能当空串判为合规。④资源带 count 或 for_each 时按展开后的每个实例分别求值，不能只出一条按资源名的结论。⑤evaluate 只跑 policy_set 里的规则，重复去重后按字典序用竖线拼成 policy_version；空集合报 IAC_POLICY_EMPTY，未知规则报 IAC_POLICY_UNKNOWN，被拒的调用不计入 evaluations。⑥s3_public_acl 只对 aws_s3_bucket 生效，acl 等于 public-read 或 public-read-write 出 critical 结论，证据为 (acl, 原值)；其他类型不参与也不计入 evaluated。⑦s3_encryption 在 server_side_encryption 缺失、空串或 none 时出 high；s3_logging 在 access_logging 不是 enabled 时出 low；sg_public_admin 把 ingress 里 0.0.0.0/0 且端口是 22、3389、5432 的条目合并成一条 high，证据按字典序，缺失属性在证据里记空串。⑧结论按资源地址、规则名升序；compliant 是没有未豁免结论的资源地址升序；add_waiver 六个字段任一为空报 IAC_WAIVER_INVALID，编号重复报 IAC_WAIVER_EXISTS，resource_pattern 按通配匹配；豁免命中后该条结论从 findings 移除并计入 waived 与 waived_findings；豁免到期当天起不得再生效。⑨reevaluate 只重算 changed_paths 所指模块的资源，其余命中缓存并计入 reuses，返回的 reevaluated、reused 与全量 findings 都要按地址升序；未载入的路径报 IAC_UNKNOWN_MODULE；reevaluate 自身不算一次 evaluate，evaluations 不增加。⑩快照是 dict，含 version、modules、resources、waivers、cache、stats，其中 modules 与 stats 是 dict、resources 与 waivers 是列表，调用方就地清空或改写快照不得影响运行状态；缺字段或 version 不是 1 报 IAC_SNAPSHOT_INVALID 且不动现存状态。⑪stats 返回 modules、resources、evaluations、reuses、waived_findings、restores 六项。

硬性约束：evaluate 与 reevaluate 并发时共享同一张缓存，缓存键是资源地址加策略版本，加锁后 evaluations、reuses 不得丢；快照恢复后资源图、豁免台账与缓存一并还原，restores 加一；资源总数受 max_resources 硬顶，超限直接拒绝不静默截断。

验收：`python3 -m pytest -q tests` 15 条全过；不得改测试、跳过或按固定输入写死；并发与重启自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 漏洞检测与攻防
- type: Bugfix
- module: iac_misconfig_evaluator
- typeName: IacMisconfigEvaluator
