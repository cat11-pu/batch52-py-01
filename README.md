# batch52-py-game-a-05

## 题面

装备保险上线两周，财务发现理赔支出是保费收入的六倍，风控还查出一批账号在装备涨价的当天集中报案，另有人把同一件装备换号后重新投保，出险时拿了两份赔款。客服还发现有人反复退保再投保，把保费当成了随时可取的押金。范围是 gsb/batch52-py-game-a-05 的 gear_insurance_claim.py，类 GearInsuranceClaim，保费按装备市值与保单期限计算，理赔需要丢失事件证据并在保单有效期内提出，同一装备同一保单只能理赔一次。自伤与同账号转移导致的丢失进入复核，不直接放款。公开接口：GearInsuranceClaim(*, max_policies_per_account=8, max_term_days=90, monthly_depreciation_bps=500)；insure(account, gear_id, *, market_value, term_days, now)；cancel(account, gear_id, *, now)；claim(account, gear_id, *, lost_at, now, evidence, cause="monster")；review(claim_id, *, verdict)；policy_view(account, gear_id)；policies(account)；transfer(account_from, account_to, gear_id)；expire_policies(now)；snapshot()；restore(state)；stats()。要修的地方：①投保时把市值记成 insured_value 并在保单期内固定，保费为市值乘期限天数整除 1000 且最低 1，保单号由账号、装备号与生效时刻用冒号拼成，到期时刻为生效时刻加期限乘 86400；②赔付按投保时市值乘折旧率并封顶在 insured_value，不得按理赔当天的市值结算，否则玩家可以低价投保、高价理赔套利；③同一装备同一保单只能理赔一次，重复理赔抛 GEAR_DUPLICATE_CLAIM，复核拒绝过的保单再理赔抛 GEAR_CLAIM_DENIED；④丢失时刻必须落在保单生效与到期之间，越界抛 GEAR_LOST_OUTSIDE_POLICY，提交时刻晚于到期抛 GEAR_POLICY_EXPIRED；⑤证据为空串抛 GEAR_EVIDENCE_MISSING，cause 只接受 monster、pvp、self_inflicted、transfer 四种，其它抛 GEAR_INVALID_REQUEST；⑥自伤与同账号转移的理赔进入复核，状态为 review、赔付为 0、保单保持有效，不得当场放款；⑦复核只能对 review 状态的理赔进行，其它状态抛 GEAR_CLAIM_NOT_REVIEWABLE，未知理赔号抛 GEAR_UNKNOWN_CLAIM，verdict 只接受 approve 与 deny；⑧复核通过结案为 approved，复核拒绝结案为 denied 且赔付为 0，两种结案都不允许再改判；⑨装备换到另一个账号后旧保单必须随之失效，不得出现同一件装备两份同时有效的保单，每账号有效保单数超过上限抛 GEAR_POLICY_LIMIT，重复投保同一装备抛 GEAR_ALREADY_INSURED；⑩退保返还已缴保费并把保单置为 cancelled，对不存在或已退保的保单抛 GEAR_NO_POLICY，expire_policies 把到期保单置为 expired 并返回本次过期的条数；⑪快照含 version、policies、claims、stats，非法结构抛 GEAR_SNAPSHOT_INVALID 且现网不动，stats 固定返回 insured、cancelled、claims、approved、review、denied、policies_expired、restores，其中 review 是当前待复核条数。硬约束：同一装备的理赔必须串行，八路并发理赔同一保单只能有一路拿到放款，其余按重复理赔拒绝；重启恢复后保单状态、理赔台账与待复核记录都要在，已理赔的装备不能二次理赔。风控要求把低价投保、高价理赔这条路彻底堵死，赔付口径一律以投保当时的市值为准，理赔当天的行情只作参考。验收：python3 -m pytest -q tests 的 15 条用例必须全过；不得改测试、跳过或按固定输入写死；并发与重启恢复自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 游戏、图形与多媒体
- sub: 游戏开发
- type: Bugfix
- module: gear_insurance_claim
- typeName: GearInsuranceClaim
- file: gear_insurance_claim.py
