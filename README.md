# batch52-py-safety-b-23

## 题面

运维审计这周翻出两起越权：一起是提权助手在目标进程已经退出、只剩僵尸记录的时候仍然把它监听的套接字取了出来，审计里挂着一个根本不存在的进程；另一起是同一台机器上 pid 被复用，旧句柄在新进程上继续可读，读到的却是别人的管道数据。还有一处是两个用户命名空间的工号数值相同，调用方直接拿到了对端的 epoll 实例。范围是 gsb/batch52-py-safety-b-23 的 pidfd_fd_transfer_guard.py，类 PidfdTransferGuard，负责目标进程状态判定、描述符类型策略、按租户的传递额度、句柄生命周期与快照恢复。

公开接口：PidfdTransferGuard(*, default_quota=16)；register_process(pid, *, uid, ns="init", state="RUNNING", start_time=1)；process(pid)；mark_state(pid, state)；reap_process(pid)；describe_fd(pid, fd, *, fd_type, mode="r")；descriptor(pid, fd)；check_target(tenant, pid, *, caller_uid, caller_ns="init")；set_quota(tenant, quota)；quota(tenant)；quota_used(tenant)；transfer(tenant, pid, fd, *, caller_uid, caller_ns="init", now=None)；revoke_handle(handle_id)；handle_valid(handle_id)；handles(tenant=None)；snapshot()；restore(state)；stats()。进程用 ProcessRecord(pid, uid, ns, state, start_time) 表示，描述符用 DescriptorInfo(pid, fd, fd_type, mode)，判定结果用 TargetVerdict(allowed, code, detail)，句柄用 HandleRecord(handle_id, tenant, pid, fd, fd_type, valid)，传递结果用 TransferResult(tenant, pid, fd, fd_type, handle_id, quota_left)；拒绝时抛 PidfdTransferError(code, detail)。

要修的行为：①register_process 要求 pid 为正整数、uid 为非负整数、ns 非空且只含字母数字与 : _ . -、长度 1 到 64、state 只接受 RUNNING、ZOMBIE、EXITED、start_time 为非负整数，任一条不满足报 PIDFD_PROCESS_INVALID；②同一 pid 已登记且 start_time 相同报 PIDFD_PROCESS_EXISTS，start_time 不同视为 pid 复用，旧进程的全部描述符与句柄立即作废、占用的额度退回、reuses 加一，再装入新记录；③process、mark_state、reap_process 对未登记 pid 报 PIDFD_TARGET_UNKNOWN，mark_state 的 state 非法报 PIDFD_PROCESS_INVALID，reap_process 删除记录并作废该 pid 的全部句柄、退回额度并返回删除前记录；④describe_fd 要求 pid 已登记、fd 为非负整数、fd_type 为非空小写字符串、mode 只接受 r、w、rw，同 pid 同 fd 重复登记同值幂等，值不同按描述符替换处理；⑤descriptor 对未登记描述符报 PIDFD_FD_UNKNOWN；⑥check_target 的顺序是先判目标是否存在，未知报 PIDFD_TARGET_UNKNOWN；再判目标状态，只要不是 RUNNING（包括已退出但尚未回收的僵尸态）就返回 PIDFD_TARGET_EXITED、detail 带状态串，不能因为 pid 还能解析就继续放行；再判命名空间，调用方与目标的 ns 不同一律 PIDFD_NAMESPACE_MISMATCH，即使 uid 数值相同；最后判 uid，调用方既不是目标 uid 也不是 0 报 PIDFD_UID_MISMATCH；check_target 只出判定不改计数；⑦transfer 先调 check_target，不允许时按判定 code 抛错并计 refused；描述符未登记报 PIDFD_FD_UNKNOWN；描述符类型落在黑名单（epoll、io_uring、inotify 这类内核对象）报 PIDFD_FD_TYPE_BLOCKED，不能只按 fd 编号判断；租户已用额度达到上限报 PIDFD_QUOTA_EXHAUSTED；⑧成功传递返回 TransferResult，句柄号自 h-0001 起单调递增、永不复用，quota_left 是本次之后剩余额度，transfers 加一，handles 是当前生效句柄数；⑨set_quota 的配额必须是非负整数，非法报 PIDFD_QUOTA_INVALID；调低配额不追回已生效句柄，但后续传递按新额度判定，quota 返回额度、quota_used 返回已用；⑩revoke_handle 把句柄置为失效并退回额度，重复撤销幂等且不重复退额度，未知句柄报 PIDFD_HANDLE_UNKNOWN，handle_valid 对未知句柄同样报错，handles 按句柄号升序返回该租户全部句柄（含已失效的），不给租户时返回全部；⑪pid 复用后旧句柄不得指向新进程：句柄归属带 pid 与 start_time，复用即失效，新进程必须重新登记描述符才能传递；⑫snapshot 是 dict 深拷贝，含 version、processes、descriptors、handles、quotas 与 stats，恢复整体替换现有账目，缺字段、类型不对、描述符或句柄指向未知 pid、额度为负、fd 为负都报 PIDFD_SNAPSHOT_INVALID 且不动现存状态；stats 返回 processes、transfers、refused、revokes、reuses、handles、restores 七项。

硬性约束：登记、状态变更、传递、撤销与快照持同一把锁，并发传递不得超发额度，也不能出现同一 pid 与 fd 被重复计数；快照恢复后进程表、描述符、句柄有效性与已用额度必须互相自洽；重复撤销与同值重复登记幂等；每租户额度是硬顶，用尽即拒，不能静默放宽。

验收：`python3 -m pytest -q tests` 15 条用例全过；测试不许改、不许跳过、不许按固定输入写死；并发与重启自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 系统安全
- type: Bugfix
- module: pidfd_fd_transfer_guard
- typeName: PidfdTransferGuard
