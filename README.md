# batch52-py-safety-a-12

## 题面

账号安全中心上周出了两起工单：一位用户把仅剩的 TOTP 删掉之后，账号里再没有任何能用的认证方式，只能走人工申诉；另一位用户把恢复码整包重新生成，结果旧码还能登录，新码反而在第二天失效。客服复盘时还发现，同一台设备被登记成两个只差大小写的名字，界面上看起来像两条不同记录。范围是 gsb/batch52-py-safety-a-12 的 authenticator_inventory_guard.py，类 AuthenticatorInventoryGuard，负责登记、确认、改显示名、删除认证器，以及恢复码整包的签发与核销。

公开接口：AuthenticatorInventoryGuard(*, max_authenticators=5, max_security_keys=3, recovery_code_count=10, recovery_code_length=10, audit_cap=200)；register_authenticator(account_id, *, kind, label, credential_id=None, confirmed=False, now)；confirm_authenticator(account_id, authenticator_id, *, now)；rename_authenticator(account_id, authenticator_id, label, *, now)；remove_authenticator(account_id, authenticator_id, *, proof, now)；list_authenticators(account_id)；usable_factor_count(account_id)；begin_step_up(account_id, *, now)；issue_recovery_codes(account_id, *, proof, now)；redeem_recovery_code(account_id, code, *, now)；recovery_codes_remaining(account_id)；audit_log(account_id, *, limit=None)；snapshot()；restore(state)；stats()。时间参数是整数 epoch 秒。拒绝统一抛 InventoryError(code, detail)，调用方按 code 分支处理，不依赖异常文本，错误码取 AUTH_INVALID_INPUT、AUTH_LIMIT_REACHED、AUTH_SECURITY_KEY_LIMIT、AUTH_NOT_FOUND、AUTH_DUPLICATE_LABEL、AUTH_REAUTH_REQUIRED、AUTH_LAST_FACTOR、AUTH_SNAPSHOT_INVALID。认证器记录字段为 account_id、authenticator_id（以 auth- 开头）、kind、label、credential_id、confirmed、created_at；审计记录字段为 at、action、account_id、authenticator_id、detail，动作取 register、confirm、rename、remove、recovery_issue、recovery_redeem。list_authenticators 按登记顺序返回。stats 返回 registered、confirmed、renamed、removed、recovery_issued、codes_redeemed、rejected、step_ups。

要修的行为：① kind 只接受 totp、security_key、push，账号标识与显示名去空白后不得为空，显示名最长 64 字符；② 每账号认证器总数封顶 5 个，超出拒绝且原清单不变；③ 同类安全密钥封顶 3 个，其它类型不受这个上限影响；④ 显示名在账号内按大小写不敏感去重，重命名撞到别人的名字拒绝，改名记录要写清旧名与新名；⑤ 删除与恢复码整包再生都要先做二次认证，凭据由 begin_step_up 一次性签发，300 秒内有效，用过即废；⑥ 删除后至少还要剩一个已确认的可用认证器，未确认的认证器与恢复码都不算可用因子，删除成功返回删除后剩余的已确认可用因子数；⑦ 恢复码整包再生后旧码全部失效，新码只在签发时返回一次明文，库里只留摘要，核销成功一次即作废；⑧ 恢复码核销失败不得吞掉已有码，账号不存在时也不得暴露差异；⑨ 删除或改名的目标不存在按目标缺失拒绝，被拒绝的操作不得改动清单；⑩ 审计按账号追加，记录时间、动作、认证器标识与要点，单账号最多保留 audit_cap 条，超出淘汰最旧；⑪ 快照要还原认证器、恢复码摘要、二次认证凭据与审计，不得与在线数据共享可变结构，结构非法整体拒绝且在线数据不变；⑫ stats 至少给出登记、确认、改名、删除、恢复码签发与核销、拒绝、二次认证的计数。

硬约束：同一账号的登记、删除与恢复码再生并发执行时，上限判定与写入必须在同一把锁内，不能出现第六个认证器，也不能让两个并发删除把账号清空；二次认证凭据只能消费一次，并发消费同一凭据只能有一次成功；重启后恢复码摘要与审计记录必须完整，已删除的认证器不得复活。

验收：python3 -m pytest -q tests 15 条必须全过；不得改测试、跳过或按固定输入写死；并发与重启场景自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 身份认证
- type: Bugfix
- module: authenticator_inventory_guard
- typeName: AuthenticatorInventoryGuard
