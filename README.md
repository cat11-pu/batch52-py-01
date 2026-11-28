# batch52-py-safety-a-26

## 题面

存储网关这周连收三张单子：一台主机断线重连时拿上一次的原口令居然又通过了认证，一台没登记过的主机把卷挂上了，安全扫描还指出目标端只做单向认证，发起者连到了仿冒目标也不知道。三件事指向同一处：登录协商、挑战应答与发起者准入没有按安全基线收口，重放攻击、身份伪造与认证降级都能从存储面打开缺口，卷里的数据可能被未授权读取或篡改，审计上也分不清是谁登进来的，运维只能靠抓包猜，事后取证拿不出完整的登录链。落点 gsb/batch52-py-safety-a-26 的 iscsi_chap_guard.py，类 IscsiChapGuard，要求把认证强度、失败封禁与准入判断一起收紧。

公开接口：IscsiChapGuard(*, target_secret, initiator_acls, max_failures=3, ban_seconds=300, max_sessions=4)；begin_login(cid, initiator_name, now)；chap_challenge(cid)、chap_verify(cid, response, now)；snapshot()、restore(state)、stats。拒绝抛 IscsiLoginError(code)。

故障与边界：①登录回 cid、阶段与 CHAP，IQN 忽略大小写与空白，未登记拒 ISCSI_ACL，准入判定必须落在安全协商阶段，不能拖到全功能阶段再补，否则未授权主机能借协商空档探测目标能力；②无 CHAP 拒 ISCSI_AUTH，认证方式不得静默降级成无认证，否则存储卷等于暴露在明文网络里；③挑战每次新生成 32 位小写十六进制、旧挑战立即失效，重连复用旧挑战不得通过，响应为 MD5(0x01 拼口令再拼挑战串)，不符返回 False，挑战值要来自不可预测的随机源，不能用时间戳或自增计数拼凑；④连败达 max_failures 封 ISCSI_BANNED，到期与成功清零，计数按发起者隔离，封禁窗口内连协商都不应放行，否则暴力猜测口令没有成本；⑤未认证或到 FullFeaturePhase 再 advance 报 ISCSI_STAGE，成功回新阶段名，状态机不允许跳级，否则认证还没完成就进了数据面，拒绝时必须带上明确错误码便于审计告警；⑥阶段状态依次 SecurityNegotiation/negotiating、LoginOperationalNegotiation/authenticated、FullFeaturePhase/full，关闭 closed，状态回退一律按异常处理，阶段名与状态名是巡检脚本的依赖，不能改名；⑦会话达上限报 ISCSI_LIMIT，close_session 释放配额、重复关闭 False，配额是防止单台主机耗尽网关连接的硬边界，关闭后配额要即时释放；⑧未知 cid 报 ISCSI_UNKNOWN，避免残留会话被后续请求误用；⑨双向 CHAP 目标端须自证，只做单向会让发起者认不出仿冒目标，形成中间人；⑩摘要不一致按 ISCSI_DIGEST 拒，HeaderDigest 与 DataDigest 必须两端一致才启用，否则报文完整性没有保护。

硬约束：并发计数不得错乱；stats 返回 logins、authenticated、failed_challenges、closed；snapshot 为 version、sessions、failures、bans、stats 深拷贝，restore 版本非 1 或结构不全报 ISCSI_SNAPSHOT 且不改现状；会话按发起者硬顶。失败计数、封禁与快照都属于安全审计面，任何一项被并发写坏都等于给攻击者留下绕过窗口，因此计数与封禁判断要在同一把锁内完成，恢复后既不能放宽封禁，也不能把已拒绝的登录补回来；同版本进程要能直接接管快照，跨节点切换不需要人工重放登录。

验收：python3 -m pytest -q tests 过 15 条，不改测试、不跳过、不写死；并发与重启自验；只做本地。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 网络与通信安全
- type: Bugfix
- module: iscsi_chap_guard
- typeName: IscsiChapGuard
