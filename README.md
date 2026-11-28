# batch52-py-safety-a-02

## 题面

手机号换绑工单最近连着出事：用户提交换绑申请之后旧号立刻被判成不可用，人还在用旧手机，短信验证码收得到却登不进，客服只能让他等隔离期结束；另一张单子里某个号码在他人隔离期内被抢绑成功，两个账号共用一号，找回密码时验证码落到了别人手上；还有撤销换绑之后，新号验证结果被下一次申请继承，等于跳过了双端验证，攻击者只要拿到一次验证码就能反复接管账号。换绑是账号接管的常见入口，运营商回收号码与二次放号都会放大这类问题。范围是 gsb/batch52-py-safety-a-02 的 number_rebind_quarantine.py，类 NumberRebindQuarantine，状态机为申请、旧号确认、新号验证、隔离期、生效，隔离期内新号不得作为登录因子或找回渠道。

公开接口：NumberRebindQuarantine(quarantine_seconds=86400, high_risk_seconds=259200, max_code_attempts=5)；provision_number(account, number, now)；request_rebind(account, old_number, new_number, old_code, new_code, now)；confirm_old_number(ticket_id, code, now)；verify_new_number(ticket_id, code, now)；check_login_factor(number, now)；apply_due_rebinds(now)；其余公开方法见同文件；拒绝抛 NumberRebindError(code)。

故障与边界：①号码按 E.164 归一，可选加号、8 至 15 位，带空格、带字母或超长的输入一律拒绝，避免同一号码出现多种写法；②旧号必须是账号当前活跃号码，否则按非本人操作拒绝，防止有人拿别人的旧号发起换绑；③新号被他人活跃绑定或正处在隔离占用时按冲突拒绝，占用索引不能让两个账号同时指向同一号码；④同一账号只能有一张未结工单，重复提交要么幂等返回原工单要么直接拒绝；⑤两步的验证码各 6 位，只保存摘要不保存明文，错误累计到上限直接作废工单并释放占用；⑥验证通过进入隔离期，生效时刻取服务端时钟加隔离秒数，客户端上报的时间一律不采信；⑦跨国家码换绑风险升为 high，走更长隔离档，防范运营商回收号码后的接管；⑧隔离期内新号不得登录或找回，旧号在生效前继续有效，不能让换绑把活跃用户锁在门外；⑨生效判定按时钟切换，不等后台任务，后台任务只负责落账；⑩到期生效幂等，重复执行不重复计数，也不重复改写占用索引；⑪撤销作废工单并释放占用，二次撤销拒绝，已验证步骤随工单一起作废。

硬约束：申请、确认、验证、生效共用一把锁，号码占用索引不得双占，并发申请同一号码只能有一个成功；服务端时钟优先，重启后从快照恢复工单、占用与计数，恢复出来的工单状态必须可继续流转，不能出现有工单无占用或有占用无工单；同一工单重复确认或重复生效幂等，重试不会把状态机推乱；未结工单总数受硬顶，防止批量注册把工单表撑爆。

验收：python3 -m pytest -q tests 15 条必须全过；不得改测试、跳过、按固定输入写死；并发与重启自行验证；只做本地实现，不引入外部依赖。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 身份认证
- type: Bugfix
- module: number_rebind_quarantine
- typeName: NumberRebindQuarantine
