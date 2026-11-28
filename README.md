# batch52-py-safety-a-13

## 题面

注销流程上线后客服接到两类投诉：一位用户注销三个月后想用原邮箱重新注册，系统提示可以注册，注册完却发现老账号的通知还在往这个邮箱投递；另一位用户刚注销五分钟，就发现有人用大小写变体抢注了同一个邮箱，冒充他去联系客户。范围是 gsb/batch52-py-safety-a-13 的 user_identifier_tombstone.py，类 IdentifierTombstoneRegistry，为注销后的邮箱与用户名登记墓碑，并在注册入口判定占用。

公开接口：IdentifierTombstoneRegistry(*, kind_retention=None, max_tombstones=1000)；reserve(identifier, *, kind, closed_at, owner_account=None, reason="account_closed")；is_reserved(identifier, *, kind, at)；check_registration(identifier, *, kind, at)；retention_for(kind)；mark_legal_hold(identifier, *, kind, case_id, at)；extend(identifier, *, kind, until, reason, authority, at)；release_expired(at)；release_records(*, identifier=None)；mine(owner_account)；tombstone_for(identifier, *, kind)；snapshot()；restore(state)；stats()。时间参数是整数 epoch 秒。拒绝统一抛 TombstoneError(code, detail)，错误码以 TOMB_ 开头，取 TOMB_INVALID_INPUT、TOMB_UNKNOWN_KIND、TOMB_NOT_FOUND、TOMB_ALREADY_RELEASED、TOMB_LIMIT_REACHED、TOMB_SNAPSHOT_INVALID。墓碑字段为 tombstone_id（以 tomb- 开头）、identifier、kind、owner_account、reason、created_at、closed_at、expires_at、released_at、legal_hold、hold_case；占用判定返回 ReservationVerdict，字段为 identifier、kind、status（取 reserved 或 available）、remaining_seconds、tombstone；释放记录字段为 tombstone_id、identifier、kind、released_at、reason。mine 按注销时间升序返回。stats 返回 reserved、refreshed、released、holds、extended、rejected。

要修的行为：① 邮箱默认保留 180 天、用户名默认保留 90 天，种类与期限由构造参数给出，未登记的种类按类型未知拒绝；② 保留期从注销时刻起算，到期时刻整点即视为释放，到期前一秒仍占用；③ is_reserved 与 check_registration 在比较前必须归一去首尾空白、折叠大小写，邮箱本地部分去掉加号别名、域名统一小写，同一标识的不同写法必须命中同一块墓碑，未被占用时 remaining_seconds 为 0；④ 同一标识同类型重复注销只刷新墓碑时间，保留原始创建时间与墓碑编号，不新增第二条；⑤ 到期由 release_expired 批量释放，逐条记下释放原因、释放时刻与墓碑编号并返回本次释放的记录；⑥ 司法保留或品牌保护可以延长到期时间，延长必须有授权方与事由，只能往后延不能缩短，延长与标记保留都返回更新后的墓碑；⑦ 已释放的墓碑不能再延长或标记保留，重复释放不产生第二条记录；⑧ 司法保留优先于到期释放，带保留标记的标识即使到期也不释放；⑨ 释放记录要能按标识反查，便于客服说明某个邮箱何时、因为什么被放出来；⑩ 保留期内任何账号都不能用该标识注册或恢复旧账号，包括原主人本人，只能等释放或走人工申诉；⑪ 墓碑总数有硬上限，新增超限拒绝并保持现有墓碑不变，刷新已有墓碑不受影响；⑫ 快照要还原墓碑、保留标记、释放记录与计数，恢复后判定结果一致，快照不得与在线数据共享可变结构，结构非法整体拒绝且在线数据不变。

硬约束：同一标识的并发注销与注册判定必须串行，不能让注册在墓碑写入一半时读到未占用；release_expired 与 extend 并发时，带保留标记的墓碑不能被释放，也不能出现已经释放又被延长；墓碑总量是硬顶，任何路径都不能越过，统计数字必须与实际墓碑数对得上。

验收：python3 -m pytest -q tests 15 条必须全过；不得改测试、跳过或按固定输入写死；并发与重启场景自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 身份认证
- type: Bugfix
- module: user_identifier_tombstone
- typeName: IdentifierTombstoneRegistry
