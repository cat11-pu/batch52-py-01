# batch52-py-safety-a-09

## 题面

域内智能卡登录这周出了两起串号事故：一位财务用读卡器登录后，操作日志全记在了同部门另一位同事名下，审批链上看到的是那位同事签的字；还有一台机器上换了卡，登进去的仍是上一个账号，直到下班才被发现。排查发现证书到账号的映射先看了 SAN 里的 UPN，强映射规则排在后面，缓存又只按证书指纹记，目录一变更就继续返回旧账号。

范围是 gsb/batch52-py-safety-a-09 下的 pkinit_mapping_guard.py，类名 PkinitMappingGuard。Certificate 字段为 fingerprint、tenant、issuer、serial、san_upn、public_key_sha1、public_key_sha256、not_before、not_after、ekus；MappingRule 字段为 kind、value、account；MappingResult 字段为 account、matched_by、cached、code。

公开接口：PkinitMappingGuard(*, cache_capacity=128)；add_strong_mapping(tenant, kind, value, account)；add_upn_mapping(tenant, upn, account)；set_tenant_upn_fallback(tenant, enabled)；set_revocation_source(checker)；map_certificate(cert, now=None)；directory_version()；bump_directory_version()；invalidate_cache()；conflicts()；snapshot() 与 restore(state)；stats()。强映射的三种 kind 为 issuer_serial、sha1、sha256，issuer_serial 的 value 形如 "签发者|序列号"。

要处理的现象与边界：

① 强映射必须优先于 SAN 的 UPN：证书 SAN 的 UPN 指向 A、强映射指向 B 时结果必须是 B，先查 UPN 再回退的写法会把高权限证书登到错误账号，命中时 code 为 ok；
② 强映射内部按 issuer_serial、sha1、sha256 的顺序匹配，命中即停，matched_by 回填实际命中的那一类；
③ 同一账号挂多张有效证书允许；同一张证书出现两条指向不同账号的强映射要拒绝整次映射并告警，conflicts 里能看到告警记录；
④ 未命中强映射时才走 UPN 回退，回退按租户策略开关，关闭后按 no_mapping 拒绝；
⑤ 证书过期、或缺少智能卡登录用途 1.3.6.1.4.1.311.20.2.2 时拒绝，即使映射存在也不能放行；
⑥ 吊销检查返回已吊销按 certificate_revoked 拒绝，检查本身抛异常按 revocation_unavailable 拒绝，不能因为查不到吊销状态就放行；
⑦ 缓存按证书指纹与目录版本失效，bump_directory_version 之后旧缓存不得命中，必须重新按当前规则解析；
⑧ 同一张证书重复映射命中缓存时 cached 为真，不得重复累加 mapped；
⑨ 缓存容量封顶，超限淘汰最久未使用的一条并计数；
⑩ 空租户、空 value、空 account 或未知 kind 按 invalid_request 拒绝，同一租户下重复登记相同的 kind 与 value 只更新账号、不产生第二条规则；
⑪ 快照深拷贝，恢复后强映射、UPN 映射、租户策略、目录版本与缓存都要在，且不与被恢复实例共享结构；
⑫ stats 返回 mapped、refused、cached、cache_evictions 四个键；snapshot 返回 version、strong、upn、policies、directory_version、cache、stats 七个键。

硬约束：同一张证书的并发映射只能有一次真正查目录，其余请求要么命中缓存要么等待同一次结果，映射与缓存写入必须在同一临界区完成；目录版本推进与缓存清理必须原子，不允许一半请求看到新版本、一半还在读旧缓存；映射表与缓存都要有硬上限，长期运行不得随证书数量无限增长。

验收：`python3 -m pytest -q tests` 的 15 条用例必须全过，测试不得修改、跳过或按固定输入写死；并发映射与快照恢复自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- name: batch52-py-safety-a-09
- domain: 安全
- sub: 身份认证
- type: Bugfix
- module: pkinit_mapping_guard
- typeName: PkinitMappingGuard
