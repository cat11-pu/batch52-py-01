# batch52-py-safety-a-24

## 题面

变电站侧把一次遥控操作的记录翻出来，发现下发的报文里既没有认证对象也没有 MAC，从站照单执行；另一路报文带了 MAC，但序号和上一帧完全重复，从站也认了。范围是 gsb/batch52-py-safety-a-24 的 dnp3_secure_auth_guard.py，类 Dnp3SecureAuthGuard，负责 DNP3 从站的 Secure Authentication 准入、接收序号窗口与密钥代次。

公开方法：Dnp3SecureAuthGuard(*, key=b"initial-key", window_size=32, max_failures=3)；compute_mac(key, master, function_code, seq)，用 HMAC-SHA256 覆盖 master、功能码与序号，消息串为 master|function_code|seq，返回小写十六进制；requires_auth(function_code)；verify(*, master, function_code, seq, mac=None, key_id="current", now=0)；update_key(new_key)；current_key_id()；unlock(master)；locked(master)；status(master)；alerts()；stats()；snapshot()；restore(state)。非法请求抛 Dnp3AuthError(code, detail)。

要修的行为：① 关键功能码只列选择后操作而漏掉直接操作是不够的，选择后操作、直接操作、直接操作无回复、冷启动、热启动都算关键，缺认证一律按 DNP3_AUTH_REQUIRED 拒绝；② 非关键功能码可以不带认证放行，但不能借道触发关键动作，放行时不得消耗接收序号；③ MAC 不匹配按 DNP3_MAC_INVALID 拒绝并计一次失败，比较用完整串，不做前缀或长度放宽；④ 每次认证失败写一条告警，含主站、原因码、序号与时间；⑤ 失败次数达到 max_failures 后锁定该主站，后续报文即便 MAC 正确也按 DNP3_MASTER_LOCKED 拒绝，unlock 之后恢复；⑥ 每个主站维护接收序号窗口，窗口内首次出现的序号接受，重复按 DNP3_SEQ_REPLAY 拒绝并计数；⑦ 窗口内乱序到达按到达顺序接受，最高序号提升后窗口随之滑动；⑧ 序号在窗口外但 MAC 正确的报文必须拒绝并告警，不能因为 MAC 对就接受；⑨ Update Key 变更后新报文必须用新钥，代次号从 key-1 递增，未知代次按 DNP3_UNKNOWN_KEY 拒绝，旧钥宽限只对变更前已发出的报文有效；⑩ status 给出 highest、seen、failures、locked 四项，未见过的主站四项都是零值；⑪ stats 至少给出 accepted、rejected、mac_failures、replay、locked_masters、key_updates 六项；⑫ 快照保存各主站窗口、失败计数、当前密钥代次、告警与统计，结构非法按 DNP3_SNAPSHOT_INVALID 拒绝且不动现有数据。

现场还有两处细节：一是主站侧重发窗口比想象中长，抓包里能看到相隔几秒的同一序号反复到达，重复帧如果被当成新帧执行，断路器会连续动作两次；二是密钥轮换当天，值班只换了新钥没换报文，旧钥签的报文如果全放行，轮换等于没做，如果全拒绝，正在进行的操作又会中断，宽限口径必须按报文发出时刻算。

硬约束：多个主站连接会并发调用 verify，同一主站的序号窗口、失败计数与锁定状态必须串行裁决，不能出现两个线程同时接受同一序号；快照恢复后窗口、计数、密钥代次与告警要与源对象一致且不共享可变结构。统计口径要能对上每一次接受与拒绝。

验收：python3 -m pytest -q tests 15 条必须全过，不得改测试、不得跳过、不得按固定输入写死；并发与重启场景自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 网络与通信安全
- type: Bugfix
- module: dnp3_secure_auth_guard
- typeName: Dnp3SecureAuthGuard
