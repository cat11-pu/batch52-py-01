# batch52-py-game-a-22

## 题面

决斗场的押注功能上线后，客服工单分成两堆：一堆是双方同时掉线的决斗被判给了其中一方，赢家余额从九百跳到一千零九十，输家那笔押金再没回来，两个人都来申诉；另一堆是挑战挂满两分钟没人应战，发起人的押金一直压着，余额比战前少了一百，玩家拿着截图比对账单要求赔偿。范围是 gsb/batch52-py-game-a-22 的 duel_wager_registry.py，类 DuelWagerRegistry，管理双方的余额托管、接受窗口、掉线宽限与按 duel_id 结算。

公开接口：DuelWagerRegistry(*, fee_bps=500, accept_window_seconds=120, disconnect_grace_seconds=60, max_open_challenges=32)；credit(player, amount)；balance(player)；fee_for(wager)；open_challenge(duel_id, challenger, opponent, wager, now)；accept_challenge(duel_id, accepter, now)；settle(duel_id, winner, now)；expire(duel_id, now)；mark_disconnect(duel_id, player, now)；mark_reconnect(duel_id, player, now)；check_forfeit(duel_id, now)；record_pause(start, end)；challenge(duel_id)；open_challenges()；snapshot()；restore(state)；stats()。拒绝一律抛 DuelError(code, detail)，时间参数是带时区的 ISO 字符串。

要修的行为：①credit 一次入账并返回新余额，非正金额或空白玩家名报 DUEL_INVALID；balance 对没有流水的玩家返回 0。②手续费按 wager 乘 fee_bps 整除一万后向上取整，wager 一百、费率百分之五时是五，wager 一时是一，非正 wager 报 DUEL_INVALID。③发起挑战时校验双方标识、不能自我挑战、wager 非正，重复 duel_id 报 DUEL_DUPLICATE；发起方余额不足报 DUEL_INSUFFICIENT；托管发起方那笔钱并把余额扣掉，挑战状态 open，到期时间为发起时刻加接受窗口。④同一玩家同时只能有一场开放或进行中的决斗，再发起或再接受报 DUEL_PLAYER_BUSY；开放挑战数受 max_open_challenges 硬顶，超出报 DUEL_CAPACITY。⑤接受时只允许被挑战者本人操作，其他人报 DUEL_NOT_OPPONENT，未知挑战报 DUEL_UNKNOWN，同一挑战接受第二次报 DUEL_ALREADY_ACCEPTED；接受方余额不足报 DUEL_INSUFFICIENT 且挑战保持 open；托管成功后状态转 active，记下开始时刻，两次余额各扣一份。⑥接受时刻到达或超过窗口就作废并直接报 DUEL_EXPIRED，退还发起方当初托管的那一笔，状态转 expired 并计数，再接受同一个挑战报 DUEL_NOT_OPEN。⑦expire 只在窗口已过时生效，未到窗口报 DUEL_NOT_EXPIRED；已作废或已结算的挑战再调报 DUEL_NOT_ACTIVE。⑧结算只认进行中的挑战，胜者必须是双方之一，否则报 DUEL_INVALID；底池是双方押注之和，手续费按底池算并向上取整，胜者得到底池减手续费，手续费计入 fees_collected。⑨结算按 duel_id 幂等，重复调用返回原结果并带 duplicate 标记，余额与计数不得再变。⑩掉线后超过宽限判掉线方负，另一方按正常结算拿到底池减手续费；未超宽限报 DUEL_NO_FORFEIT；掉线方在宽限内重连则取消待判负。⑪双方同时掉线超过宽限按平局处理，两个人各自拿回自己那笔押注，一分手续费都不抽，任何一方都不许通吃。⑫stats 返回 opened、accepted、settled、expired、forfeits、draws、fees_collected 七项，被拒的调用不计入。

硬约束：发起、接受、结算、判负共用一把锁，同一个 challenge 被多路协程并发接受时只能成功一次，押金只扣一份；快照是深拷贝，含 version、balances、challenges、settlements、disconnects、pauses、stats，恢复后余额、挑战状态、掉线记录与计数与中断前一致，缺字段或 version 不是 1 报 DUEL_SNAPSHOT_INVALID 且不动现有数据；开放挑战数是硬上限。

还有两处容易做偏的地方单独点名：挑战超时退款要退当时实际托管的那一笔，不能拿发起时刻的余额快照整个盖回去，中间若有别的入账或扣款，盖回去会把玩家的其他钱一起抹掉；掉线判负的宽限计时按服务器实际运行时间算，record_pause 登记的维护区间要从掉线时长里扣掉，维护期间掉线不能算成玩家逃赛。

验收：python3 -m pytest -q tests 的 15 条用例全过；不得改测试、跳过或按固定输入写死；并发接受与重启恢复自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 游戏、图形与多媒体
- sub: 游戏开发
- type: Bugfix
- module: duel_wager_registry
- typeName: DuelWagerRegistry
