# batch52-py-safety-c-23

## 题面

权限评审季度抽查发现，一支团队的策略版本从“只允许读取指定存储桶、且限来源网络”变成“同样的动作与资源、但来源限制消失”，评审工具却给出无变化；另一支团队把显式拒绝项删掉后实际有效权限扩张，工具只比较允许列表，仍然报无变化。上周还有一次事故：策略里的动作写成否定形式，展开后几乎覆盖全部权限，工具却按未授予处理，权限被悄悄放大而无人复核。评审同事现在只能把两份策略摆在一起逐行对照，一份策略几十条语句，一次评审要耗一下午。范围是 gsb/batch52-py-safety-c-23 的 iam_privilege_diff.py，类 IamPrivilegeDiff，负责比较同一策略的两个版本并给出最小权限差异。

公开接口：IamPrivilegeDiff(*, action_universe=(), resource_universe=(), max_statements=32, cache_size=64)；parse_policy(doc)；expand(pattern, universe)；expand_actions(pattern)；expand_resources(pattern)；effective(version)；diff(old, new)；verdict()；stats()；snapshot()；restore(state)；reset()。拒绝操作抛 IamDiffError(code, detail)。

故障与边界：①策略文档必须是对象，Version 非空、Statement 为非空列表、Effect 只允许 Allow 与 Deny，动作与资源缺一不可，否则抛 IAM_POLICY_INVALID；②单版本语句数超过 max_statements 抛 IAM_POLICY_LIMIT；③通配展开按动作全集与资源全集做前缀展开，不得穷举无限空间，星号展开为全集，s3:Get* 只匹配前缀；④空模式或非字符串模式抛 IAM_PATTERN_INVALID，全集含非字符串抛 IAM_UNIVERSE_INVALID；⑤同一版本重复解析摘要一致、不同版本摘要不同，effective 返回排序去重的动作与资源对；⑥diff 只输出新增与收回的有效权限对，两者都空判 unchanged；⑦新增非空判 expanded、收回非空判 narrowed、两者都有判 mixed；⑧条件键的变化要纳入变更检测，条件被删除视为该动作从受限变为不受限；⑨否定动作的补集必须与动作全集一致，不能当成未授予；⑩显式拒绝优先于允许，差分要给出去掉拒绝之后新增的有效权限；⑪差异按版本对摘要缓存，同一对版本重复差分直接复用；⑫快照深拷贝，非法结构抛 IAM_SNAPSHOT_INVALID 且原状态不变。

硬约束：展开必须走前缀树而不是把通配展开成无限集合，动作与资源全集都有硬上限；同一版本对的结论幂等并被缓存；并发差分共享展开缓存，加锁且计数原子；快照恢复后缓存与计数都在。通配展开必须在有限的动作与资源全集上完成，不能把星号当成无限集合逐个枚举；差异结果要能直接贴进评审单，新增与收回逐条可核对；任何一次漏报都可能让一条只读策略在夜间变成可写。

验收：`python3 -m pytest -q tests` 15 条必须全过；不得修改测试、跳过或用固定输入写死；并发与重启自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 漏洞检测与攻防
- type: Bugfix
- module: iam_privilege_diff
- typeName: IamPrivilegeDiff
