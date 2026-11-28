# batch52-py-safety-b-24

## 题面

运维这周被临时目录吃了两次事故：一次是标记保留的缓存目录连同未落盘文件被整棵删掉，清理规则配的是 /var/tmp/*，排除项写的是 /var/tmp/keep/*，删除逻辑按模式原文做前缀比较，漏掉了目录本身；另一次是 /var/tmp 下挂着业务的子挂载，按龄清理走进去把挂载点里的数据清了；还有一次属主与模式的调整顺序反了，新属主接手后立刻失去写权限。范围是 gsb/batch52-py-safety-b-24 的 tmpfiles_rule_guard.py，类 TmpfilesRuleGuard，负责规则解析、路径归一、排除判定、按龄清理、属主与模式调整以及变更清单。

公开接口：TmpfilesRuleGuard(*, max_nodes=1000)；add_node(path, *, kind="file", owner=0, mode=None, age_seconds=0, mount_id=0, size=0)；node(path)；paths()；parse_rule(line)；parse_age(token)；normalize_path(path)；is_excluded(path, exclusions)；plan(rules, *, exclusions=())；apply(rules, *, exclusions=())；snapshot()；restore(state)；stats()。规则用 Rule(type, path, mode, owner, group, age_seconds) 表示，条目用 TreeNode(path, kind, owner, mode, age_seconds, mount_id, size)，变更用 Change(path, action)；拒绝时抛 TmpfilesError(code, detail)。目录树是内存模型。

要修的行为：①规则行是六个空白分隔字段：类型、路径、模式、属主、组、年龄；类型只接受 d、D、f、e、x、X、r、R、z；模式是三位或四位八进制或 -，属主与组是非负整数或 -，年龄是 - 或 parse_age 能解析的值，但 x 与 X 必须给出年龄，字段数不对、类型未知、八进制非法、按龄清理缺年龄都报 TMPFILES_RULE_INVALID；②parse_age 支持 s、m、h、d、w 后缀，裸数字按秒，其它写法报 TMPFILES_RULE_INVALID；③normalize_path 要求绝对路径字符串，折叠重复斜杠、去掉 .、把 .. 按栈回退且不越过根、去掉末尾斜杠，非字符串或相对路径报 TMPFILES_PATH_INVALID；④规则按归一后的路径字典序执行，同一路径的多条规则只保留输入顺序里的最后一条，变更清单顺序随之确定；⑤排除项归一化后按自身或祖先命中判定，/var/tmp/keep/* 归一成 /var/tmp/keep，候选 /var/tmp/keep 本身与它下面全部内容都算命中，命中排除的候选连同子树跳过并记 skipped_excluded，不能拿模式原文做前缀比较而漏掉目录本身；⑥d 确保目录存在，缺失时连同缺失的父目录一起创建，已存在但是文件报 TMPFILES_TYPE_CONFLICT，已存在且属主或模式不同记一条 adjusted；D 与 d 相同，但先把目录内容自底向上删掉，每个条目一条 removed，子先于父；⑦f 确保文件存在，缺失时创建，已存在但是目录报 TMPFILES_TYPE_CONFLICT，已存在则把大小截为 0 并调整属主与模式，记一条 adjusted；e 只调整已存在条目，不创建，缺失时什么都不做也不报错；⑧x 只处理规则目录的直接子项，龄严格大于阈值才删，不跨越挂载点，子项 mount_id 与规则目录不同就跳过并记 skipped_mount，目录只有删空后才可能被删；⑨X 递归处理后代并自底向上，文件按龄删，目录在子项处理完后为空且自身龄超阈值才删；⑩r 删除文件或空目录，非空目录报 TMPFILES_NOT_EMPTY，R 递归删除路径本身与全部后代；整次 apply 是原子的，任一规则失败都不留半成品；⑪z 对已存在条目递归调整属主与模式，必须先改属主再改模式，否则新属主会失去写权限；⑫add_node 在父目录缺失时按 0755、属主 0 自动补建，重复添加报 TMPFILES_NODE_EXISTS，父路径是文件报 TMPFILES_TYPE_CONFLICT；snapshot 是 dict 深拷贝，含 version、nodes 与 stats，恢复要求根节点存在、路径已归一且唯一、kind 只能是 dir 或 file、owner 非负、mode 落在 0 到 0o7777、年龄与大小非负，非法报 TMPFILES_SNAPSHOT_INVALID 且不动现存树。

stats 返回 nodes、runs、removed、created、adjusted、skipped、restores 七项，runs 统计成功执行的规则集次数，skipped 统计被排除项与挂载点跳过的条目数。

硬性约束：apply 的校验与提交是一体的，规则失败时树、计数与变更清单都不动；同一规则集重复执行不得再产生 created、removed、adjusted；节点总数受 max_nodes 硬顶，补建父目录时超限报 TMPFILES_CAPACITY_EXCEEDED 且不部分落树；快照恢复后条目属性与计数必须自洽。

验收：`python3 -m pytest -q tests` 15 条用例全过；测试不许改、不许跳过、不许按固定输入写死；并发与重启自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 系统安全
- type: Bugfix
- module: tmpfiles_rule_guard
- typeName: TmpfilesRuleGuard
