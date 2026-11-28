# batch52-py-safety-a-03

## 题面

多租户身份平台这周收到两起登录劫持投诉：一家企业的邮箱域被另一租户用页面上公开的 TXT 值抢先完成校验，之后该域所有登录请求都被路由到对方自建的 IdP，员工在假登录页里输入的口令直接被收走；还有一台 IdP 重启后域归属整表丢失，所有人改走默认登录，管理员只能逐个域重新校验；另外某企业的 TXT 记录被误删，域当天就被回收，连复核窗口都没有，攻击者趁空档提交了归属申请。归属表一旦被抢注，攻击者就能拿到该企业全部员工的登录口令与二次验证码，属于典型的身份伪造与凭据窃取链路，通报要求把归属校验、争用裁决与失效回收一起修到位。范围是 gsb/batch52-py-safety-a-03 的 sso_domain_ownership_registry.py，类 DomainOwnershipRegistry，维护邮箱域到企业租户的归属表，决定登录请求路由到哪个 IdP。

公开接口：DomainOwnershipRegistry(attempt_limit=5, cooldown_seconds=3600, grace_seconds=604800)；start_verification(tenant, domain, now)；verify_domain(tenant, domain, challenge_id, txt_records, now)；ownership_for(domain)；release_domain(tenant, domain, now)；renew_domain(tenant, domain, now)；mark_record_missing(domain, now)；其余公开方法见同文件；拒绝抛 DomainOwnershipError(code)。

故障与边界：①域按小写去尾点归一，非 ASCII 与非法标签拒绝，同一域的 punycode 与 Unicode 写法必须收敛到同一条记录，避免多种写法绕过归属检查；②挑战值绑定发起租户并且只能用一次，页面公开的旧值不能被别的租户复用，挑战与租户、域、发起时间一起绑定，过期即废；③TXT 里必须精确出现本次挑战值，包含、前缀匹配之类的一律不算通过；④同一域同一时刻只允许一个已验证租户，另一租户拿同一 TXT 值提交按争用拒绝，争用期间路由保持原租户不变；⑤失败计数达上限进冷却，冷却期不发新挑战，压制对 DNS 的暴力试探；⑥成功写 verified_at 与三十天复核到期，到期前必须续期；⑦TXT 消失只进宽限复核期，宽限内仍参与路由，期间复核提醒照常发出，不能立刻回收把企业登录打断；⑧宽限内原租户续期成功则归属不变、争用方待定，裁决只在宽限期结束后进行；⑨释放后历史保留但不参与路由，重新登记必须重新校验，旧挑战记录不得复用，释放动作要留审计痕迹；⑩每租户已验证域数受硬顶，防止抢占式批量登记。

硬约束：校验、续期、释放、裁决同一把锁，归属写入不得出现双主，并发校验同一域只能有一个赢家；重启后挑战、归属历史、失败计数与冷却全部从快照恢复，恢复后路由结果必须与重启前一致；同一挑战重复提交只认第一次，重复释放与重复续期幂等；冷却与挑战都有硬时限，超时即失效。

验收：python3 -m pytest -q tests 15 条必须全过；不得改测试、跳过、按固定输入写死；并发与重启自行验证；只做本地实现，不引入外部依赖。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 身份认证
- type: Bugfix
- module: sso_domain_ownership_registry
- typeName: DomainOwnershipRegistry
