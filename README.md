# batch52-py-safety-a-07

## 题面

客服这周收到一批投诉：同一账号在两台设备上同时在线，旧设备被挤掉时没有任何提示，用户以为是自己网络断了；运维调整了一次在线设备策略之后，几个正在开会的账号集体掉线，没提交的表单全丢。排查发现会话准入与淘汰是两条互不相干的路径，上限变更会立刻按新值裁剪已有会话，两个并发登录同时进门时还会各自踢掉对方。

范围是 gsb/batch52-py-safety-a-07 下的 concurrent_session_cap.py，类名 ConcurrentSessionCap。Session 字段为 session_id、account、tenant、role、device、created_at、last_seen；AdmitResult 字段为 admitted、session、evicted、code，evicted 为被淘汰会话编号的元组。

公开接口：ConcurrentSessionCap(*, role_caps=None)；set_role_cap(role, cap)；set_tenant_role_cap(tenant, role, cap)；role_cap(role)；admit(account, tenant, role, device, now=None)；touch(session_id, now=None)；release(session_id, reason="logout")；session_state(session_id)；sessions_for(account)；eviction_log(account=None)；snapshot() 与 restore(state)；stats()。

要处理的现象与边界：

① 默认上限 normal 为 1、vip 为 5、admin 为 3，未知角色按 unknown_role 拒绝，不得创建会话；新建会话的 created_at 与 last_seen 都等于准入时刻，准入成功时 code 为 ok；
② 账号、租户、设备为空或纯空白时按 invalid_request 拒绝，且不产生任何准入记录；
③ 非豁免角色准入时若该账号活跃会话数已达上限，先淘汰最近活跃时间最旧的会话再插入新会话，最近活跃相同则按创建时刻、再按会话编号决定先后，淘汰结果按编号元组返回；
④ 被淘汰会话立即失效：touch 返回 False，session_state 对活跃会话返回 active、对被淘汰会话返回 evicted，sessions_for 里不再出现；
⑤ release 主动释放名额并返回 True，重复 release 返回 False，状态为 released；
⑥ sessions_for 只返回活跃会话并按 last_seen 升序，跨租户按账号聚合；
⑦ 淘汰历史逐条记录 session_id、account、reason 与 at，可按账号过滤，无淘汰时为空列表；
⑧ 租户级上限优先于角色默认值，role_cap 仍返回角色默认值本身；
⑨ 上限变更只影响后续准入，不追溯踢人：把上限从 5 调到 1 时已经在线的会话必须原样保留，等下一次准入才按新上限淘汰差额，并保留新会话与最新活跃者，不允许改完配置当场批量下线；
⑩ 同一账号两路并发准入必须串行：只允许一路触发淘汰，不允许淘汰已完成又被另一路插入，任何时刻活跃数不得超过上限；
⑪ 管理员满额时直接拒绝新登录并返回 capacity_exhausted，不得踢掉其他管理员；豁免角色不参与淘汰候选；
⑫ stats 返回 admitted、evicted、released、rejected、active 五个键，rejected 只统计因满额被拒的准入，参数类拒绝不计入。

硬约束：准入的名额检查、淘汰与插入必须在同一临界区完成，多路并发下按账号计数不得丢更新；快照要深拷贝，snapshot 返回 version、sessions、closed、caps、tenant_caps、stats 六个键，恢复后活跃会话、已关闭会话、角色上限、租户上限与计数器都要在，且不得与新实例共享可变结构；淘汰历史与关闭状态按账号索引，会话失效后索引同步收缩。

验收：`python3 -m pytest -q tests` 的 15 条用例必须全过，测试不得修改、跳过或按固定输入写死；并发准入与快照恢复自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- name: batch52-py-safety-a-07
- domain: 安全
- sub: 身份认证
- type: Bugfix
- module: concurrent_session_cap
- typeName: ConcurrentSessionCap
