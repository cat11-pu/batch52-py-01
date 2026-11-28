# batch52-py-safety-b-14

## 题面

凌晨的备份窗口里，批处理脚本给两个租户的数据库文件做了 reflink 克隆，事后审计发现 B 能读到与 A 共享的物理页，连写入时序都能被推断出来；同一次排查还翻出另一笔账：A 删掉源文件后配额释放了，物理块却仍被 B 的克隆引用着，核算表上多出一块谁也说不清的黑洞。现在要把克隆与去重的准入、共享区间记账和额度转移管起来，落点是 gsb/batch52-py-safety-b-14 的 reflink_clone_guard.py，类 ReflinkCloneGuard。

公开接口：ReflinkCloneGuard(*, quota_default=1000, max_files=64)；register_filesystem(fsid, mount_point)；filesystem_of(path)；register_tenant(tenant, *, quota=None)；create_file(path, *, tenant, extents)；clone_file(source, target, *, tenant)；write_extent(path, start, length)；unlink(path, *, tenant)；file_state(path)；shared_bytes(path)；exclusive_bytes(path)；tenant_usage(tenant)；quota_remaining(tenant)；snapshot()；restore(state)；stats()。文件现状用 FileState(path, tenant, filesystem, extents, shared_bytes, exclusive_bytes) 表示，区间用 Extent(start, length, shared)，克隆结果用 CloneRecord(source, target, tenant, bytes, extents)，写分裂结果用 SplitRecord(path, start, length, shared_delta, exclusive_delta)，拒绝时抛 ReflinkError(code, detail)。

要修的行为：①源文件属租户 A、目标目录属租户 B 且两者在同一文件系统时，只校验同文件系统就执行克隆会让 B 拿到 A 的共享页，期望返回 REFLINK_CROSS_TENANT，源与目标都不改动；②源与目标跨文件系统时返回 REFLINK_CROSS_FS 明确不支持，不能退化成整文件复制并照常计费；③写分裂后共享计数减、独占计数加、总量不变、可用配额不变，不许两边都加也不许都不动；④文件系统按最长挂载前缀解析且匹配到目录边界，/data 不能匹配 /database，未命中报 REFLINK_NO_FILESYSTEM，非绝对路径、带尾斜杠的挂载点、重复 fsid、互相包含的挂载点分别报 REFLINK_INVALID_PATH、REFLINK_FILESYSTEM_EXISTS 与 REFLINK_FILESYSTEM_OVERLAP；⑤租户名只允许小写字母数字与连字符、长度 1 到 32，重复报 REFLINK_TENANT_EXISTS，配额非正报 REFLINK_INVALID_QUOTA；⑥create_file 的区间必须非空、按起点严格升序、互不重叠且长度为正，违规报 REFLINK_INVALID_EXTENT；路径已存在报 REFLINK_FILE_EXISTS，租户不存在报 REFLINK_UNKNOWN_TENANT；⑦克隆的额度要么全扣要么不扣，剩余额度不够时抛 REFLINK_QUOTA_EXCEEDED，不建目标文件也不动共享计数；⑧目标已存在报 REFLINK_TARGET_EXISTS，源不存在报 REFLINK_UNKNOWN_FILE；⑨write_extent 的区间必须被该文件既有区间完整覆盖，跨空洞或超出尾部报 REFLINK_EXTENT_OUT_OF_RANGE，起点为负或长度非正报 REFLINK_INVALID_EXTENT；⑩unlink 按该文件自身的共享与独占字节释放额度并返回释放量，租户不符报 REFLINK_TENANT_MISMATCH，文件不存在报 REFLINK_UNKNOWN_FILE；⑪文件数受 max_files 硬顶，超限报 REFLINK_FILE_LIMIT，快照是深拷贝，含 version、filesystems、tenants（每租户配额与共享独占字节）、files（每文件的租户、文件系统与区间）与 stats，恢复后账目与物理占用一致，结构不对抛 REFLINK_SNAPSHOT_INVALID 且不动现存状态。

硬性约束：克隆要么全成要么全不动，失败时不留半个目标文件，配额与共享计数要么全扣要么全不扣；账目可快照，恢复后每个租户的共享与独占计数之和必须与它名下文件的物理占用一致；文件数与每租户配额是硬顶，超限当场拒绝，不静默淘汰旧文件也不先记后扣。

验收：`python3 -m pytest -q tests` 的 15 条用例全过；测试不许改、不许跳过、不许按固定输入写死；并发克隆同一源与重启恢复自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 系统安全
- type: Bugfix
- module: reflink_clone_guard
- typeName: ReflinkCloneGuard
