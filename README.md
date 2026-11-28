# batch52-py-game-a-07

## 题面

悬赏板上的击杀契约上线后，赏金池对不上账：同一只稀有精英被人反复挂单，单笔都在上限内，累计却翻了几倍，等于开了一条把大额资产转给同伙的通道；队伍击杀后分配时，最后一击的玩家有时只拿到一个零头，队内为分赃吵到 GM 介入；还有一批过期悬赏挂在板上三个月没人退钱，发布者直接投诉到客服。运营手动补了几次钱，越补差额越大，只能把整条链路停下来重做。范围是 gsb/batch52-py-game-a-07 的 kill_contract_ledger.py，类 KillContractLedger，负责赏金托管、叠加、认领分配、撤销与过期退款。

公开接口：KillContractLedger(*, cap_per_target=1000, claim_window_seconds=600, min_last_hit_share=10, max_open=256)；publish(contract_id, issuer, target_id, amount, now)；claim(contract_id, killer_id, team, evidence, now)；revoke(contract_id, issuer, now)；expire_due(now)；contract(contract_id)；open_contracts(target_id)；total_bounty(target_id)；escrow_balance(issuer)；snapshot、restore、stats。拒绝一律抛 KillContractError(code, detail)，时间参数是带时区的 ISO 字符串。

要修的地方：①目标只认规范化的角色 ID，形如 char-0007，名字和其他写法一律拒绝，按名字查不到任何托管；②发布即扣押金，单笔金额必须为正整数；③同一目标的多笔悬赏要能叠加，open_contracts 按创建时间加契约 ID 升序；④契约 ID 重复拒绝；⑤过期时刻等于创建时刻加认领窗口；⑥认领必须带 kill_id 非空的击杀证据；⑦team 是不小于一人的贡献表，主击杀者必须在表内且每人伤害为正；⑧分配时最后一击的份额不低于 min_last_hit_share，其余人按剩余额度与贡献占比向下取整，最后一击者吸收余数，发放总额必须等于托管金额；⑨认领成功后契约置 claimed，托管余额与目标悬赏同步扣减；⑩撤销只能由发布者本人发起，已撤销的重复撤销返回 0；⑪expire_due 只退过期且仍处于 open 的契约，重复扫描返回 0；⑫超过窗口再认领必须拒绝，契约先不退款，等过期扫描统一处理。

硬约束：发布、认领、撤销、过期扫描共用一把锁，八个线程同时认领同一契约只能有一个成功，其余必须拿到 CONTRACT_ALREADY_CLAIMED，托管只能扣一次；快照深拷贝，恢复后契约状态、托管余额、认领记录与计数与中断前一致，非法结构抛 CONTRACT_SNAPSHOT_INVALID 且不动现存数据；未结契约总数有硬顶。stats 固定返回 published、claimed、revoked、expired、refunded_total、escrow_total 六个键，不多不少，其中 revoked 与 expired 只计实际产生退款的那一次，refunded_total 是累计退款额。

还有三处容易做偏的边界单独点名：同一目标已经挂到 900、上限 1000 时再来 300，不能只比这一笔是否超限就放行，要按该目标的累计总额判断并拒绝；过期退款不能挂在悬赏板查询上顺带触发，要由 expire_due 独立完成，无人打开悬赏板也能退款；贡献按比例向下取整后的余数不能丢，发放总额少于托管金额的差额要落到具体的领取人，不能留在托管账户里。

验收：`python3 -m pytest -q tests` 的 15 条用例全过；不得改测试、跳过或按固定输入写死；并发与重启恢复自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 游戏、图形与多媒体
- sub: 游戏开发
- type: Bugfix
- module: kill_contract_ledger
- typeName: KillContractLedger
