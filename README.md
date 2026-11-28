# batch52-py-game-a-10

## 题面

图鉴系统改版后，首杀称号发错了人：两支队伍几乎同时打同一只稀有精英，伤害也咬得很紧，公告栏上的首杀归属一天之内变了三次，客服和公会都要求给一个可复现的说法；区域完成度也出现虚高，有的账号赛季图鉴刚开就收到“区域已收集”的奖励；还有玩家对着不可捕捉的 Boss 点了捕获，客户端弹出捕捉成功、图鉴却毫无变化，举报说系统吞了道具。范围是 gsb/batch52-py-game-a-10 的 bestiary_codex_ledger.py，类 BestiaryCodexLedger，负责物种登记、目击击杀捕捉三层图鉴、首杀裁决与区域领奖。

公开接口：BestiaryCodexLedger(*, season_id="S1", region_targets=None, max_species=4096)；register_species(species_id, region, capturable=True)；sighting(account_id, character_id, species_id, now, season=None)；kill(account_id, character_id, species_id, engage_at, damage, team=(), now, season=None)；capture(account_id, character_id, species_id, now, season=None)；entry(account_id, species_id, season=None)；codex(account_id, season=None)；region_progress(account_id, region)；claim_region(account_id, region, now)；first_kill_holder(species_id)；resolve_first_kill(participants)；snapshot、restore、stats。拒绝与非法输入一律抛 CodexError(code, detail)。

要修的地方：①物种 ID 只接受小写字母开头、由小写字母数字下划线与连字符组成的串，重复登记与未知区域分别拒，capturable 默认真；②图鉴分三层，目击是一层，击杀升到二层，捕捉升到三层，层级只升不降；③同一账号下的多个角色共享一份永久图鉴，一个角色目击之后换角色击杀仍算同一条记录；④目击重复上报不刷新 first_seen_at，也不改变已有层级；⑤击杀累加 kills，捕捉累加 captures；⑥团队击杀要给每个参与者所在账号都记一次击杀，participants 按角色 ID 升序；⑦首杀只裁决一次，按参与者进入战斗时刻升序比较，时刻相同再比角色 ID，先进入战斗者得，resolve_first_kill 就是这个裁决的纯函数入口；⑧首杀归属写入后不可改写，重复击杀只加计数；⑨不可捕捉物种的捕捉上报必须报错，未知物种的击杀与捕捉也报错；⑩赛季图鉴与永久图鉴分开存储，codex 传 season 时只返回该赛季条目，不传只返回永久图鉴；⑪region_progress 只统计永久图鉴里层级达到二层的物种数，required 取构造时的区域目标；⑫claim_region 达标后发一次奖励，重复领取、未知区域、未达标分别报错。

硬约束：登记、记录与领奖共用一把锁，八个线程同时提交同一物种的击杀，kills 必须一条不少、首杀只能产生一次；快照深拷贝，恢复后物种表、永久与赛季图鉴、首杀归属、领奖记录与六个计数都要与中断前一致，非法结构抛 CODEX_SNAPSHOT_INVALID；领奖幂等，同一账号同一区域只能领一次；物种表有硬顶。stats 固定返回 species_registered、sightings、kills_recorded、captures、first_kills_awarded、regions_claimed 六个键，不多不少。

还有三处容易做偏的边界单独点名：两名玩家几乎同时击杀同一只稀有怪且伤害相同，首杀不能取字典遍历到的第一个，要按进入战斗时刻加角色 ID 的全序比较，否则归属随进程和插入顺序漂移；区域完成阈值只能用永久图鉴算，赛季图鉴的高层级不能重复计入，否则新赛季刚开就能领奖；不可捕捉物种的捕捉上报必须显式报错，静默忽略会让客户端误以为捕捉成功。

验收：`python3 -m pytest -q tests` 的 15 条用例全过；不得改测试、跳过或按固定输入写死；并发与重启恢复自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 游戏、图形与多媒体
- sub: 游戏开发
- type: Bugfix
- module: bestiary_codex_ledger
- typeName: BestiaryCodexLedger
