# batch52-py-game-a-02

## 题面

离线挂机收益改版上线后，工单集中在一个现象上：玩家离线两小时，回来只拿到相当于一小时的收益，补发邮件里也空空如也；还有玩家把系统时间往回调再登录，金币余额一度显示成负数。补发邮件的明细也对不上，有人收到通知却查不到附件，运营只能按人手工补发。范围是 gsb/batch52-py-game-a-02 的 idle_offline_ledger.py，类 IdleOfflineLedger，按账号记录最后心跳，用服务器时间差与每分钟速率累计金币和材料，仓储有硬上限，超出部分转补发邮件，领取以会话 ID 幂等并写发放台账。客户端上报的离线时长只作参考，时钟回拨与同账号多角色登录都要按账号维度收敛。公开接口：IdleOfflineLedger(*, gold_per_minute=10, material_per_minute=2, max_offline_minutes=720, warehouse_capacity=5000)；heartbeat(account, *, now)；login(account, character, *, now, reported_minutes=None)；settle_offline(account, session_id, *, now, reported_minutes=None)；claim(account, session_id)；pending(account)；mailbox(account)；capacity_remaining(account)；account_view(account)；snapshot()；restore(state)；stats()。要修的地方：①离线分钟数取服务器时间差整除 60，客户端上报值一律忽略；②分钟数按 max_offline_minutes 封顶，超出按上限算收益；③时间差为负即时钟回拨时按 0 截断，不得让余额变成负数；④结算按 session_id 幂等，同一会话重复结算要返回同一笔结果，不得再次累加待领取余额；⑤领取把待领取余额入仓，仓储装不下的部分要生成补发邮件并留下可追溯记录，只清空已入仓的那一部分，未入仓的金币不得跟着清零一起消失；⑥领取按 session_id 幂等，重复领取返回 applied 为假的同一条发放记录，仓库与台账都不再变动；⑦未知会话领取抛 IDLE_UNKNOWN_SESSION，空账号或空会话等非法参数抛 IDLE_INVALID_REQUEST；⑧仓储容量以金币计，材料另计不计入该上限，capacity_remaining 返回该账号还能入仓的金币额度，account_view 返回仓库金币、仓库材料、待领取金币与待领取材料四项；⑨同一账号先后有两个角色上线时只能按账号补算一次，后上线的角色不得把同一段离线时间再结算一遍；⑩pending 返回该账号所有会话待领取金币与材料之和，claim 只清掉本会话的那一份；⑪快照含 version、accounts、sessions、ledger、stats，非法结构抛 IDLE_SNAPSHOT_INVALID 且现网不动，stats 固定返回 heartbeats、settlements、settlement_replays、claims、claim_replays、mails_issued、restores。硬约束：同一账号的领取必须串行，八路并发领取同一会话只能有一路真正入账，其余按幂等重放返回；进程重启后待领取余额、仓库余额与已领取会话都在，重复领取不会再发一次。同一批玩家反复点领取按钮时，仓库余额不能跟着点击次数一起涨。验收：python3 -m pytest -q tests 的 15 条用例必须全过；不得改测试、跳过或按固定输入写死；并发与重启恢复自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 游戏、图形与多媒体
- sub: 游戏开发
- type: Bugfix
- module: idle_offline_ledger
- typeName: IdleOfflineLedger
- file: idle_offline_ledger.py
