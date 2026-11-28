# batch52-py-safety-b-03

## 题面

文档平台上线共享盘之后，两个人同时编辑同一个目录下的文件，后保存的把先保存的内容整个盖掉，双方客户端都显示自己持有独占锁；另有一批锁明明已经过期，仍然拦着新申请，只能重启服务清理；还有用户抱怨申请被拒时页面上看不到到底是哪条路径在冲突。请在 gsb/batch52-py-safety-b-03 的 webdav_lock_guard.py 里补全 WebdavLockGuard，把锁令牌签发、If 头校验、深度冲突判定与超时回收做完整。

公开接口：WebdavLockGuard(*, max_locks_per_resource=2, max_locks_per_owner=8, default_timeout=600, min_timeout=60, max_timeout=3600)；acquire_lock(path, owner, scope, depth, timeout, now) 返回 LockResult(status, token, conflicts, code)；refresh_lock(path, token, timeout, now)；release_lock(path, token)；parse_if_header(header)；check_if_header(path, header, now)；is_locked(path, now)；locks_for(path)；owner_lock_count(owner)；effective_timeout(requested)；purge_expired(now)；snapshot()、restore(state)、stats()。异常一律抛 WebdavLockError(code, detail)，时间用整秒时间戳。

要修的地方：①令牌形如 opaquelocktoken: 加 32 位十六进制，全局唯一，成功授予返回 201 与 WEBDAV_LOCK_CREATED，令牌里不含可猜的序号；②同一资源上已有独占锁时再申请独占或共享都返回 423，conflicts 里给出冲突路径；③共享锁可以共存，但同一资源的在役锁数不得超过每资源硬顶，超出返回 423；④申请独占时资源上已有任何共享锁也要返回 423；每个持有者的持锁数另有硬顶，超出抛 WEBDAV_OWNER_LIMIT；⑤释放只认令牌，令牌不匹配返回 False 且锁不动，重复释放返回 False，只有真正释放才计数；⑥刷新保持原令牌与获得时间，按新超时重算到期，令牌不属于该路径抛 WEBDAV_TOKEN_MISMATCH，锁已过期抛 WEBDAV_LOCK_EXPIRED；⑦超时请求按上下界夹紧，空值取默认值；过期锁由 purge_expired 回收并计数，回收后同一路径可以立刻重新申请；⑧If 头按尖括号语法解析出令牌序列，空头返回空元组，check_if_header 在资源有锁且令牌匹配时放行、没有令牌返回 423、资源本来没锁返回 WEBDAV_NO_LOCK；⑨快照与实例断开，恢复后令牌、深度与到期时间一致，非法结构报 WEBDAV_SNAPSHOT_INVALID 且现网锁一条不动。

硬约束：授予、刷新、释放与回收共用一把锁，八路并发对同一路径申请独占只能有一个 201，其余全部 423，计数不能重复累加；快照恢复后未过期锁的持有者、深度与到期时间必须与中断前一致。

另外三条边界要点名：对 /a 申请深度 infinity 的独占锁时，若 /a/b/c 上已有他人未过期的共享锁，必须递归检查整棵子树并返回 423 与冲突路径，不能只看 /a 自己有没有锁；If 头里的令牌必须与请求 URI 或其祖先上的锁匹配，令牌要按尖括号语法解析，不能对整段头做字符串包含判断；超时回收要按锁自身的到期时间处理，不能误删仍在有效期内的子资源锁。

验收：python3 -m pytest -q tests 15 条全过；不得改测试、跳过或按固定输入写死；并发与重启自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 网络与通信安全
- type: Bugfix
- module: webdav_lock_guard
- typeName: WebdavLockGuard
