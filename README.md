# batch52-py-game-a-19

## 题面

赛季榜结算前，运营发现荣誉数据明显失真。有固定车队连续二十局互相点赞，两个账号的荣誉分直接冲到顶；有玩家周一切榜时加了一次衰减，周三又加一次；还有长期在线的账号，内存一路涨到告警。范围是 gsb/batch52-py-game-a-19 的 commendation_tally.py，类 CommendationTally，负责赛后点赞、互赞加成、周切衰减与违规扣分。

公开接口：CommendationTally(*, base_points=10.0, mutual_bonus=5.0, per_match_limit=3, pair_threshold=5, weekly_factor=0.5, history_limit=50)；commend(*, match_id, source_id, target_id, kind="team", now=0.0)；honor_points(player_id)；honor_level(player_id)；pair_streak(source_id, target_id)；history(player_id)；roll_week(*, now)；apply_penalty(*, player_id, points)；snapshot()；restore(state)；stats()。拒绝一律抛 CommendationError(code, detail)。

要修的地方：①点赞双方不能相同，自赞报 COMMEND_SELF；对局、来源、目标为空或 kind 不在 team、opponent、mvp 之内报 COMMEND_INVALID，被拒请求不得产生任何分数或记录；②每个玩家每局最多点三次，第四次报 COMMEND_LIMIT，被拒的请求不占次数，换一个对局重新从头计数；③同一对局对同一目标只计一次，重复报 COMMEND_DUPLICATE，并发重复点赞也只能成功一次，重复请求不得重复加分；④互赞加成只算一次：A 先赞 B，B 回赞 A 时 A 拿基础分加加成，B 补记同样的加成，之后不得再触发，记录里的互赞标记要能复盘；⑤固定队伍连续互赞要按连续局数递减，从第三局开始每局按比例减少，达到 pair_threshold 后归零，不能每局都按全额加分；⑥荣誉分按周累计，周切以 UTC 自然周为准并与赛季榜的本地时区对齐，跨周边界只能衰减一次，同一周重复调用返回零且分数不动；⑦周切衰减按 weekly_factor 乘算并保留两位小数，首次调用只记录当前周不做衰减，本轮衰减覆盖的玩家数要如实返回；⑧违规扣分直接扣减荣誉分，向下封底到零并按阈值降级，扣分参数非正数报 COMMEND_INVALID，扣分不得把等级越级抬升；⑨已收点赞列表要设容量上限，只保留最近 history_limit 条，长期运行内存不得随对局数线性增长，超出上限时先淘汰最旧记录；⑩history 只返回该玩家收到的点赞，按时间升序，字段包含对局、来源、目标、类型、得分、互赞标记与时间；⑪荣誉等级按分数划分：一百分及以上 platinum，五十分及以上 gold，二十分及以上 silver，其余 bronze，分数恰好落在阈值上按高档计算；⑫快照深拷贝，含 version、points、history、seen、pair_streak、week、stats，恢复非法结构报 COMMEND_SNAPSHOT_INVALID 且现网数据不动。

硬性约束：同一对局的并发点赞必须在锁内完成查重、限额与加分，八路并发下已赞集合、分数与统计不得重复记账；重启后从快照恢复的分数、已赞集合、连续计数、当前周与统计必须与中断前一致，恢复后继续点赞不得复用旧对局的名额；已赞列表和每局次数都有硬上限，任何路径都不得绕过。

验收：python3 -m pytest -q tests 的 15 条测试必须全过；不得修改测试、跳过用例或针对固定输入写死；并发与重启场景自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 游戏、图形与多媒体
- sub: 游戏开发
- type: Bugfix
- module: commendation_tally
- typeName: CommendationTally
