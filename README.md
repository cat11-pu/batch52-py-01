# batch52-py-game-a-16

## 题面

竞技场的反外挂工单这周堆了十几张。有玩家在遗迹三层正常往下跳，落地就被判超速踢下线；有玩家骑着坐骑出城，速度刚恢复就被连扣三次分；还有队伍反馈，窗口里偶尔超速两次就吃了处罚，而连续开加速十几秒的账号只记一次。范围是 gsb/batch52-py-game-a-16 的 velocity_anomaly_audit.py，类 VelocityAnomalyAudit，按服务端上报的位置采样维护滑动窗口，计算水平速度、累计违规分并按档处置。

公开接口：VelocityAnomalyAudit(*, speed_limit=6.0, vertical_limit=20.0, window_size=8, strikes=3, points_per_violation=25.0, decay_per_minute=5.0, max_score=100.0)；compute_speed(previous, current)；compute_vertical_speed(previous, current)；ingest(*, player_id, t, x, y, z, state="normal", client_report=False)；window(player_id)；violations(player_id)；violation_count(player_id)；score(player_id)；tier(player_id)；add_online_time(player_id, seconds)；apply_enforcement(player_id)；snapshot()；restore(state)；stats()。拒绝一律抛 AuditError(code, detail)。

要修的地方：①采样必须按玩家严格递增的时间推进，时间回退或重复报 AUDIT_T_SEQUENCE，且不写入窗口；②采样字段逐项校验，玩家为空、坐标非有限数、状态不在 normal、sprint、mount、teleport、knockback、vehicle 之内报 AUDIT_INVALID_SAMPLE；③客户端自报的采样一律丢弃，只累加 client_rejected，不参与任何判定；④玩家从高处坠落时水平位移很小、垂直位移很大，如果按三维距离除以时间算速度，正常跳跃会被判成超速；水平速度只取 XZ 分量，垂直分量交给 vertical_limit 单独判定，坠落样本不得计入水平违规；⑤坐骑、传送、击退、载具属于服务端豁免状态，豁免样本只入窗口并清空连击，不能拿来计算速度，紧跟豁免样本的第一条普通采样也不参与判定；⑥只有连续 strikes 个采样都超过 speed_limit 才算一次违规，计数达到后立即清零重新累计，每次违规按 points_per_violation 加分并把总分封顶在 max_score；⑦违规分只能按有效在线时长衰减，离线时段不计；add_online_time 每满一分钟按 decay_per_minute 扣减，向下封底到零，不得用墙钟时间差直接折算；⑧连续判定必须落在窗口里真正相邻的采样上，中间夹一个正常采样或豁免采样就要重新计数，不能拿窗口内累计的任意 N 个来触发；⑨窗口容量固定为 window_size，超出后淘汰最旧采样；⑩分档按总分划分：零分为 none，低于四十分为 warn，低于八十分为 kick，其余为 ban，apply_enforcement 同档重复调用只记一次，跨档升级才再记；⑪快照必须深拷贝，含 version、players、stats、config 四部分，恢复结构不合法报 AUDIT_SNAPSHOT_INVALID 且现网数据一条不动；⑫stats 固定返回 samples、exempt_samples、client_rejected、violations、enforcements、online_seconds 六个计数。

硬性约束：同一玩家的 ingest、结算与处置可能并发，窗口、连击、分数和统计都要持同一把锁，十六路并发采样不得丢计数；服务重启后从快照恢复的窗口顺序、连击数、分数与统计必须和中断前一致；窗口和总分都有硬上限，内存不得随对局时长增长。

验收：python3 -m pytest -q tests 的 15 条测试必须全过；不得修改测试、跳过用例或针对固定输入写死；并发与重启场景自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 游戏、图形与多媒体
- sub: 游戏开发
- type: Bugfix
- module: velocity_anomaly_audit
- typeName: VelocityAnomalyAudit
