# batch52-py-safety-a-06

## 题面

登录风控这周被推上工单热榜：撞库脚本换成代理池后，登录接口每秒失败次数翻了三倍，验证码和限流都没拦住。网关侧决定在口令校验前加一道计算挑战，客户端必须提交满足前导零比特的解才允许继续，但接进来的这版只把挑战签发了出去，消费与配额都没做实，压测时同一份解被脚本反复提交仍然一路放行。

范围是 gsb/batch52-py-safety-a-06 下的 pow_login_challenge.py，类名 ProofOfWorkLoginGate，模块内另有工作摘要函数 work_digest 与前导零计数函数 leading_zero_bits。Challenge 字段为 challenge_id、account、source、difficulty、salt、issued_at、expires_at；VerifyOutcome 字段为 accepted、code、difficulty、challenge_id。

公开接口：ProofOfWorkLoginGate(*, base_difficulty=4, max_difficulty=20, challenge_ttl=60, account_limit=5, source_limit=20)；issue_challenge(account, source, now=None)；verify_solution(challenge_id, solution, now=None)；record_failure() 与 record_success() 返回当前难度；current_difficulty()；quotas(account, source)；purge_expired(now=None)；snapshot() 与 restore(state)；stats()。摘要口径为 sha256("<challenge_id>:<salt>:<solution>") 的十六进制串按 256 位大端整数解释。

要处理的现象与边界：

① 挑战编号全局唯一，签发时记录账号、来源、签发时难度、随机盐与到期时刻，到期时刻为签发时刻加存活秒数；
② 每个账号名下未消费且未到期的挑战不得超过 account_limit，超出拒绝并给出 quota_account；
③ 每个来源跨账号的未消费挑战不得超过 source_limit，超出给出 quota_source；
④ 账号或来源为空、纯空白或非字符串时按 invalid_request 拒绝，且不得占用任何配额；
⑤ 未知挑战编号按 challenge_unknown 拒绝，返回结构化结果而不是抛出未捕获异常；
⑥ 已到期挑战按 challenge_expired 拒绝，判定时刻为不早于 expires_at；
⑦ 解的前导零比特不足时按 insufficient_work 拒绝，未消费的挑战仍可继续尝试，接受时 code 为 ok 且带回本次使用的难度；
⑧ 难度为 0 时不计算摘要，任何解立即通过；
⑨ 连续失败使难度上升，取 base_difficulty 加连续失败次数整除 2，封顶 max_difficulty；成功后连续失败清零、难度回到基线，失败累计次数仍要记入 stats；
⑩ 挑战只能消费一次：同一挑战第二次提交即使解正确也必须返回 challenge_consumed，不能因为缓存里还留着挑战就再次放行；消费后立即从配额扣除；
⑪ 难度上调只作用于新签发的挑战，已签发挑战按签发时记录的难度校验，不得用新难度否定在途的解；前导零比特自 256 位大端整数的高位起算，恰好达到难度算通过，少一位算失败；
⑫ purge_expired 清理到期未消费挑战并返回条数，累计进 stats 的 purged；stats 返回 issued、accepted、rejected、purged、failures、difficulty 六个键；quotas 返回 account、account_limit、source、source_limit 四个键，账号计数跨来源、来源计数跨账号；snapshot 返回 version、challenges、consumed、counters、stats 五个键。

硬约束：同一账号的签发与校验会被多路网关并发调用，配额判断与名额占用必须在同一临界区完成，十路并发签发不得突破账号上限；快照要深拷贝，恢复后配额、消费状态与计数器都要在，且不得与新实例共享可变结构；未消费挑战按账号与来源双索引，清理后索引同步收缩。

验收：`python3 -m pytest -q tests` 的 15 条用例必须全过，测试不得修改、跳过或按固定输入写死；并发签发与快照恢复自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- name: batch52-py-safety-a-06
- domain: 安全
- sub: 身份认证
- type: Bugfix
- module: pow_login_challenge
- typeName: ProofOfWorkLoginGate
