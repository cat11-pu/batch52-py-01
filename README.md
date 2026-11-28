# batch52-py-safety-b-11

## 题面

容器加固上线后，一批服务的启动方式从 fork 加 exec 改成 clone3，两台宿主机上陆续抓到容器进程能读到宿主挂载表；同一周另一个集群更糟，带 CLONE_THREAD 的创建请求被内核整批打回 EINVAL，值班的人翻不出是哪一位越权，只能把整批发布回滚。现在要在创建进程之前把标志组合判清楚，落点是 gsb/batch52-py-safety-b-11 的 clone_flag_guard.py，类 CloneFlagGuard，负责按 profile 校验 clone 标志、给出逐位拒绝原因，并对创建速率与并发数单独计数。复盘会定的口径是同一份标志在任何机器上必须给出同一个结论，拒绝要能落到具体哪一位，不能只回一个失败。

公开接口：CloneFlagGuard(*, max_concurrent=8, profiles=None)；parse_flags(names)；format_flags(mask)；flag_names(mask)；describe_profile(name)；check_flags(flags, *, profile="sandbox-default", target_is_thread=False)；explain(flags, *, profile="sandbox-default")；admit(flags, *, profile="sandbox-default")；finish(profile)；rate_stats()；install_profiles(profiles)；table_generation()；snapshot()；restore(state)。判定结果用 FlagVerdict(allowed, code, conflicts, reason)，profile 规则用 ProfileRule(name, namespaces, forbidden)，表操作或计数越界抛 CloneFlagError(code, detail)。模块常量按内核值给出 CLONE_VM、CLONE_FS、CLONE_FILES、CLONE_SIGHAND、CLONE_PARENT、CLONE_THREAD、CLONE_NEWNS、CLONE_NEWCGROUP、CLONE_NEWUTS、CLONE_NEWIPC、CLONE_NEWUSER、CLONE_NEWPID、CLONE_NEWNET。

要修的行为：①表外位整份拒绝，code 为 CLONE_UNKNOWN_BIT，conflicts 列出 BIT_ 加位序号并按序号升序，不能只判已知位把其余位忽略掉；②profile 不在表里时返回 CLONE_PROFILE_UNKNOWN，reason 带上 profile 名，既不抛异常也不回落到默认 profile；③判定顺序固定为表外位、profile 存在性、互斥掩码、线程组一致性、profile 禁止组合、命名空间白名单，返回第一个命中项；④互斥掩码含 CLONE_NEWPID 与 CLONE_THREAD、CLONE_THREAD 与 CLONE_PARENT 两对，命中返回 CLONE_MUTEX_CONFLICT，conflicts 给两个名字的字典序，整份拒绝而不是悄悄保留其中一个标志；⑤profile 的禁止组合表逐对生效，sandbox-default 禁止 CLONE_NEWUSER 与 CLONE_FS 同时置位，也禁止 CLONE_NEWPID 与 CLONE_NEWUSER 同时置位，命中返回 CLONE_FORBIDDEN_COMBO 并列出冲突位，privileged-build 不设禁止组合；⑥CLONE_THREAD 必须与 CLONE_SIGHAND 同时置位，缺了按无效组合拒绝，目标线程与标志不一致时返回 CLONE_THREAD_GROUP_MISMATCH、conflicts 为 CLONE_THREAD，这些都不能靠内核报错兜底；⑦命名空间白名单按 profile 生效，thread-worker 一个命名空间都不许，sandbox-default 允许 NEWNS、NEWPID、NEWNET、NEWIPC、NEWUTS、NEWCGROUP、NEWUSER，privileged-build 在禁止组合之外全部允许，越权位全部进 conflicts 并按字典序；⑧explain 逐位给原因，每条形如 CLONE_NEWNS: not allowed by profile thread-worker，按位值升序，通过时返回空元组；⑨parse_flags 遇未知名称抛 CLONE_UNKNOWN_FLAG_NAME 且 detail 记该名称，format_flags 输出 0x 加八位小写十六进制，flag_names 对表外位写 BIT_ 加位序号；⑩admit 与 finish 维护每个 profile 的 admitted、refused、active、peak 四组计数，活跃数达到 max_concurrent 时返回 CLONE_LIMIT_EXCEEDED 并计入 refused，finish 在活跃数为 0 时抛 CLONE_LIMIT_UNDERFLOW；⑪profile 表热载入整体替换并让代次加一，空表或含未知标志名的表抛 CLONE_PROFILE_INVALID 且原表不动，快照是深拷贝，含 version、generation、profiles 与 stats，恢复后表、代次与四组计数一致，结构不对抛 CLONE_SNAPSHOT_INVALID 且不动现存状态。

硬性约束：check_flags 是纯判断，同一输入重复调用必须给出完全相同的结论，且不得改动任何计数；表热载入与判定并发时，判定只能看到完整的旧表或完整的新表，不能读到半张表；每个 profile 的活跃创建数受 max_concurrent 硬顶，超限当场拒绝，不排队也不扩容。

验收：`python3 -m pytest -q tests` 的 15 条用例全过；测试不许改、不许跳过、不许按固定输入写死；并发热载入与重启恢复自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 系统安全
- type: Bugfix
- module: clone_flag_guard
- typeName: CloneFlagGuard
