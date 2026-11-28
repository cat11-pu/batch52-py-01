# batch52-py-game-a-09

## 题面

开放世界 PvP 上线后，荣誉系统被玩家骂上热搜：在主城外先手打人，屏幕上跳了扣荣誉的提示，人跑进主城安全区却照样被扣了分，客服查后台只回一句“已写入未结算”，玩家认为安全区形同虚设；组队之后队友莫名其妙全部变成可攻击状态，退队了还挂着红名；还有改本地时钟的玩家能一直保持标记或者瞬间脱战。运营一晚上收到两百多张工单，公会战当天的荣誉榜彻底失去公信力。范围是 gsb/batch52-py-game-a-09 的 pvp_flag_ledger.py，类 PvpFlagLedger，负责战斗标记、荣誉惩罚、安全区与组队传播。

公开接口：PvpFlagLedger(*, flag_seconds=60, dishonor_per_attack=5, dishonor_threshold=20, honor_start=100, max_players=512)；register_player(player_id, faction)；join_team(player_id, team_id)；leave_team(player_id)；attack(attacker_id, victim_id, now)；flag_state(player_id, now)；enter_sanctuary(player_id, now)；leave_sanctuary(player_id, now)；settle_dishonor(player_id, now)；honor_score(player_id)；pending_dishonor(player_id)；dishonor_rank(player_id)；snapshot、restore、stats。拒绝一律抛 PvpError(code, detail)，时间参数是带时区的 ISO 字符串。

要修的地方：①玩家按阵营登记，重复登记、空角色 ID、空阵营分别拒；②攻击敌对阵营的未标记玩家，攻击者立刻获得战斗标记并把一条未结算 dishonor 记到攻击者头上；③攻击已标记玩家不产生 dishonor，reason 记 flagged_target；④同阵营互殴拒绝，且不得写入任何标记与分数；⑤标记有效期 flag_seconds，重复攻击从最近一次攻击时间重新计时；⑥标记查询在到期时刻整点失效；⑦组队后攻击者的标记向同队成员传播，来源记 team，本人记 self，队伍外玩家不受影响；⑧进入安全区立即清掉战斗标记，离开安全区不恢复；⑨settle_dishonor 把未结算分值一次性结算并从荣誉分里扣掉，重复结算返回 0；⑩dishonor_rank 按累计 dishonor 分（含未结算）返回 clean、marked、outlaw，分界是 1 分与 dishonor_threshold；⑪pending_dishonor 按发生顺序返回逐条分值，不合并；⑫快照键固定为 version、players、flags、teams、dishonor、honor、stats 七个，非法结构抛 PVP_SNAPSHOT_INVALID。

硬约束：攻击、入安全区、结算共用一把锁，十个线程同时攻击同一目标时 dishonor 记录必须一条不少，标记到期时间取最后一次成功的攻击；快照深拷贝，恢复后标记、队伍、未结算分值、荣誉分与六个计数都要与中断前一致；结算幂等，同一批未结算分值只能扣一次；玩家表有硬顶。stats 固定返回 attacks、flag_applied、dishonor_recorded、sanctuary_entries、settled_points、settled_count 六个键，不多不少，其中 sanctuary_entries 按进入安全区次数计，settled_points 与 settled_count 分别计扣分总额与被结算的 dishonor 条数。

还有三处容易做偏的边界单独点名：在主城外攻击未标记玩家写入 dishonor 之后立刻进入安全区，不能只清战斗标记而把已写入但未结算的 dishonor 留着，安全区落地就要撤销这批未结算惩罚，否则安全区保护不了玩家；组队标记按队长向队员传播，队员离队时必须清理传播来的标记，不能让人退了队还永久可被攻击；标记续期只能用服务器时间，客户端时间戳一旦参与判定，改本地时钟就能永久挂标记或者提前脱战。

验收：`python3 -m pytest -q tests` 的 15 条用例全过；不得改测试、跳过或按固定输入写死；并发与重启恢复自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 游戏、图形与多媒体
- sub: 游戏开发
- type: Bugfix
- module: pvp_flag_ledger
- typeName: PvpFlagLedger
