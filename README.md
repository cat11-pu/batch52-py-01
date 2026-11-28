# batch52-py-safety-a-15

## 题面

财务共享的破窗账号上周出了两件事：一次是值班工程师自己发起的激活，审批栏里填了自己和一个同事，系统直接放行；另一次是激活单超过时限两小时后，账号仍然能登进去执行脚本，直到第二天对账才发现。范围是 gsb/batch52-py-safety-a-15 的 breakglass_activation_ledger.py，类 BreakglassActivationLedger，管理封存账号的激活申请、使用流水与事后复核。

公开接口：BreakglassActivationLedger(*, activation_hours=2, cooldown_seconds=3600, max_failed_attempts=3, review_window_hours=24, audit_cap=200)；enroll_account(account_id, *, password_version=1, now)；request_activation(account_id, *, requester, approvers, reason, ticket, now)；check_credential(account_id, *, now)；use(account_id, *, actor, action, now)；seal(account_id, *, actor, now, note=None)；reconcile(now)；active_activation(account_id, *, now)；complete_review(account_id, *, reviewer, now)；pending_reviews(*, now)；failed_attempts(account_id)；cooldown_remaining(account_id, *, now)；history(account_id)；snapshot()；restore(state)；stats()。时间参数是整数 epoch 秒。拒绝统一抛 BreakglassError(code, detail)，错误码以 BG_ 开头，取 BG_INVALID_INPUT、BG_UNKNOWN_ACCOUNT、BG_APPROVERS_INSUFFICIENT、BG_APPROVER_DUPLICATE、BG_APPROVER_IS_REQUESTER、BG_TICKET_REQUIRED、BG_ALREADY_ACTIVE、BG_COOLDOWN、BG_SEALED、BG_NOT_ACTIVE、BG_SNAPSHOT_INVALID。账号字段为 account_id、password_version、state（取 sealed 或 active）、activation_id、enrolled_at、ever_activated；激活实例字段为 activation_id（以 act- 开头）、account_id、requester、approvers（升序元组）、reason、ticket、activated_at、expires_at、sealed_at、forced_password_change；凭据状态字段为 account_id、state、activation_id、expires_at、forced_password_change；使用记录字段为 account_id、activation_id、actor、action、at、post_review、reviewed；审计记录字段为 at、action、account_id、actor、detail，动作取 enroll、activate、use、seal、review。pending_reviews 按账号标识升序返回。stats 返回 enrolled、activated、sealed、expired_seals、uses、reviews、rejected。

要修的行为：① 新账号登记后处于封存态，记录密码版本与登记时间，重复登记拒绝；② 激活必须带两名审批人，两人互不相同且都不能是发起人，重复与自审分别使用独立原因码；③ 激活必须填写事由与工单号，事由为空按参数非法拒绝，工单号为空按缺工单拒绝；④ 审批人不足两人或账号不存在按各自原因码拒绝，被拒绝的申请计入该账号的连续失败次数；⑤ 激活成功后在 activation_hours 小时后到期，激活实例记下发起人、审批人、事由、工单号、到期时刻与强制改密标记，只要账号激活过，凭据状态里的强制改密标记就保持为真；⑥ 同一账号同时只能有一个激活实例，已有实例时再次申请按冲突拒绝；⑦ 连续失败达到 max_failed_attempts 次后按账号进入冷却，冷却期内激活拒绝，成功激活把连续失败计数清零；⑧ 使用必须落在有效激活窗口内，使用记录标记事后复核并进入该账号的待复核队列；⑨ 到期封存除了定时 reconcile 之外，在下一次 check_credential 或 use 访问时也必须立即生效，过期后的凭据一律按已封存处理；⑩ seal 只对处于激活态的账号生效，提前收口要记下操作人与说明，seal 返回更新后的激活实例；⑪ reconcile 批量封存已到期实例并返回本次封存的账号，已处理的不重复计数；⑫ 审计按账号追加，单账号最多保留 audit_cap 条；complete_review 返回本次处理的记录条数；快照要还原账号状态、激活实例、使用记录、失败计数与审计，恢复后凭据状态与强制改密标记一致，结构非法整体拒绝且在线数据不变。

硬约束：同一账号并发激活只能成功一个，审批人校验、失败计数与写入在同一把锁内完成；reconcile 与 use 并发时已过期的凭据不能被放行，也不能让同一实例被封存两次；审计与使用流水按 audit_cap 封顶，内存不随使用次数无界增长。

验收：python3 -m pytest -q tests 15 条必须全过；不得改测试、跳过或按固定输入写死；并发与重启场景自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 身份认证
- type: Bugfix
- module: breakglass_activation_ledger
- typeName: BreakglassActivationLedger
