# batch52-py-safety-a-10

## 题面

桌面端扫码登录上线两周，安全运营收到两起「截图就能登录」的报告：用户把二维码截图发到群里让人代扫，截图在二维码到期后仍然能换到一个桌面会话；另有用户点开二维码后什么都没做，第二天回来发现页面已经登录成功。排查发现确认与过期是两条独立判断，同一毫秒里先确认后判过期，二维码也没有被真正作废，扫描与确认都只做了半套状态迁移。

范围是 gsb/batch52-py-safety-a-10 下的 qr_login_handoff_guard.py，类名 QrLoginHandoffGuard。QrTicket 字段为 ticket_id、device_fingerprint、created_at、expires_at、state；QrStatus 字段为 ticket_id、state、code、session_ticket。

公开接口：QrLoginHandoffGuard(*, ttl=90, max_pending_per_device=3)；request_ticket(device_fingerprint, now=None)；scan(ticket_id, phone_fingerprint, now=None)；confirm(ticket_id, phone_fingerprint, identity, now=None)；reject(ticket_id, phone_fingerprint, reason="user_rejected", now=None)；cancel(ticket_id, now=None)；poll(ticket_id, device_fingerprint, now=None)；state_of(ticket_id)；purge_expired(now=None)；snapshot() 与 restore(state)；stats()。

要处理的现象与边界：

① 桌面申请二维码要绑定设备指纹与短存活期，到期时刻为申请时刻加 ttl，同一设备同时未终结的二维码不得超过 max_pending_per_device，超出拒绝；二维码状态取 pending、scanned、confirmed、cancelled、rejected、expired 与 consumed，新建时为 pending；
② 设备指纹为空或纯空白按 invalid_request 拒绝，不得生成二维码；
③ 二维码只能被一台手机扫描：第二台手机扫描同一张码必须返回 already_scanned，不能进入待确认；
④ 确认必须来自扫描的那台手机，指纹不符按 wrong_device 拒绝，未扫描就确认按 not_scanned 拒绝；
⑤ 确认成功后只进入待交付状态，code 为 ok，不直接下发会话票据；
⑥ 同一张码只能确认一次，重复确认按 already_confirmed 拒绝；
⑦ 第一台手机取消后二维码作废，不能回到可扫状态；桌面取消后确认按 cancelled 拒绝；
⑧ 手机拒绝要回收令牌并给出 rejected 状态，理由随状态带回；
⑨ 确认与到期同时发生时以过期优先：返回 expired 并回收令牌，不能因为确认先执行就签发一个已过期二维码对应的会话，到期判定为不早于 expires_at；
⑩ 桌面轮询在确认后只交付一次会话票据，首次交付成功时 code 为 ok，重复轮询按 already_consumed 返回，不能再发一张；
⑪ 轮询的设备指纹必须与申请时一致，不得跨设备读取他人在途二维码；
⑫ purge_expired 清理到期未终结二维码并返回条数，stats 返回 requested、scanned、confirmed、cancelled、rejected、expired、delivered 七个键；scan 成功返回 scanned，poll 在未确认时返回当前状态且 code 与 state 同名，cancel 返回状态 cancelled；snapshot 返回 version、tickets、stats 三个键。

硬约束：同一张二维码的扫描、确认、取消、轮询会被多端并发调用，状态迁移必须在同一临界区完成，八路并发确认只能有一个赢家，其余一律 already_confirmed；过期清理由轮询与申请路径共同触发，任何路径都不得把已过期二维码重新当作待确认处理；快照要深拷贝，恢复后二维码状态、会话票据是否已交付与计数器都要在，且不得与被恢复实例共享可变结构。

验收：`python3 -m pytest -q tests` 的 15 条用例必须全过，测试不得修改、跳过或按固定输入写死；并发确认与快照恢复自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- name: batch52-py-safety-a-10
- domain: 安全
- sub: 身份认证
- type: Bugfix
- module: qr_login_handoff_guard
- typeName: QrLoginHandoffGuard
