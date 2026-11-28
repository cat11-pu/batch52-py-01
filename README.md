# batch52-py-safety-c-27

## 题面

设计部的构建机在文件服务器例行维护那晚整机卡死，ssh 连不上，值班同事只能硬重启；重启后 /mnt/share 还挂在挂载表里，任何进程一打开这个目录就落进不可中断等待，再重启一次也没恢复。同一周还出过另一件事：有人手工清理遗留挂载时，把另一位同事创建在同路径上的合法挂载一并卸了，那位同事的同步任务当场报错。范围是 gsb/batch52-py-safety-c-27 的 fuse_mount_governor.py，类 FuseMountGovernor 负责挂载选项校验、守护进程存活探测、卸载回收与每用户配额，异常一律抛 MountError(code, detail)。

公开接口：FuseMountGovernor(*, max_mounts_per_user=8, probe_timeout=5.0, allow_other_enabled=False)；check_options(opts)；mount(spec)；probe(daemon_id, *, now=None)；beat(daemon_id, at)；umount(mount_id, *, lazy=False)；sweep_orphans(*, now=None)；mounts_for(user)；state(mount_id)；mark_busy(mount_id, busy=True)；snapshot()；restore(state)；stats()。spec 是含 user、mountpoint、source、options、daemon 五个键的字典，mounts_for 返回由挂载记录字典组成的元组，stats 返回 mounts、umounts、busy_rejections、probes、sweeps 五个计数。

要修的地方：①check_options 把选项名去首尾空白后核对，重复项只留一份，返回升序元组，未知选项报 FUSE_OPTION_UNKNOWN；②允许其他用户访问与允许根用户访问互斥，同时出现报 FUSE_OPTION_CONFLICT；③默认权限检查必须强制生效，调用方没写 default_permissions 也要在规范化结果里补上；④allow_other 依赖系统级开关，构造时 allow_other_enabled 为假而 spec 里带 allow_other 时报 FUSE_ALLOW_OTHER_DISABLED，不得留下任何挂载痕迹；⑤spec 缺键、取值不是字符串或全为空白报 FUSE_SPEC_INVALID，挂载成功后返回 m-1 这样的编号，state 显示 mounted；⑥同一 mountpoint 已有挂载报 FUSE_MOUNTPOINT_BUSY，每用户挂载数超过 max_mounts_per_user 报 FUSE_USER_MOUNT_LIMIT，配额按用户单独计算，别的用户不受牵连；⑦beat 记录守护进程心跳，probe 在 probe_timeout 内返回 healthy，超出返回 stale，未知守护进程报 FUSE_DAEMON_UNKNOWN；⑧守护进程崩溃后挂载点必须收掉：探测超时就要自动惰性卸载并把该路径隔离，只把状态标成不健康会让业务进程在挂载点上不可中断阻塞，最后整台机器的相关服务一起雪崩；⑨umount 遇到未知编号报 FUSE_MOUNT_UNKNOWN，挂载点处于忙状态报 FUSE_UMOUNT_BUSY 且记录保持 mounted，lazy 为真时即使忙也完成卸载；⑩sweep_orphans 只回收心跳超时的挂载，按编号升序返回被回收的元组，健康挂载不受影响，回收条数记进 stats()["sweeps"]；⑪遗留清扫要按挂载编号与创建者核对，只按路径字符串匹配会把别人创建在同路径上的合法挂载误卸；⑫snapshot() 含 mounts、daemons、stats 三项，restore(state) 结构不符报 FUSE_SNAPSHOT_INVALID 且原状态不变。

硬约束：挂载、探测、清扫三路并发操作同一张挂载表，状态变更必须串行，快照不得出现半更新；每用户配额与探测超时都是硬上限；重启后按快照恢复，挂载表、心跳与计数都要在。这台机器上跑的是每日同步任务，挂载点一旦卡死，整条流水线要等人工介入才能继续，维护窗口因此被拖长了三个小时。

验收：`python3 -m pytest -q tests` 的 15 条用例必须全过；不得改测试、跳过或按固定输入写死；并发与重启场景自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 系统安全
- type: Bugfix
- module: fuse_mount_governor
- typeName: FuseMountGovernor
- file: fuse_mount_governor.py
