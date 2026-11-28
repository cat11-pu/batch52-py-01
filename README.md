# batch52-py-safety-a-21

## 题面

园区三栋楼在早高峰同时报 DHCP 拿不到地址，值班同事把抓包发过来，非信任接入口上确实有 OFFER 冒出来，还有两台机器的网关指向了一个不存在的地址。更麻烦的是绑定表里留着前一天的旧 IP，运维手工删掉能顶一晚，第二天又复发。范围是 gsb/batch52-py-safety-a-21 的 dhcp_snoop_guard.py，类 DhcpSnoopGuard，负责接入侧的报文准入、租约绑定与中继信息处理。

公开方法：DhcpSnoopGuard(*, trusted_ports=(), max_bindings=1024, lease_ttl=3600, circuit_id="sw1/0")；set_trusted(port, trusted)；is_trusted(port)；rewrite_option82(incoming)；learn_binding(*, port, vlan, mac, ip, lease=0, now=0, source="dynamic")；process(*, port, vlan, mac, msg_type, ip=None, lease=0, now=0)；lookup(mac, vlan)；check_ip(mac, vlan, ip)；add_static(*, port, vlan, mac, ip)；release(mac, vlan)；expire(now)；bindings()；stats()；snapshot()；restore(state)。bindings 按 VLAN 与 MAC 升序返回，非法帧抛 DhcpSnoopError(code, detail)。

要修的行为：① 非信任口收到的 OFFER 与 ACK 一律丢弃，原因码 DHCP_UNTRUSTED_SERVER，drop 计数加一且不留绑定；② 客户端侧 DISCOVER 与 REQUEST 放行，并带上本机 circuit_id 的 Option 82；③ 信任口收到 ACK 时按 MAC、IP、VLAN、端口与租约学习动态绑定，学习时间与到期时间都要落表，到期时间等于当前时间加租约秒数；④ 绑定查询以 MAC 与 VLAN 为键，跨 VLAN 不得串，查不到返回空；⑤ 静态绑定不参与淘汰也不过期，到期时间记 0，同一 MAC 与 VLAN 上静态优先，动态学习不得覆盖；⑥ 动态绑定表受 max_bindings 硬顶，超限淘汰最早学习的一条并计数，静态条目不占这个名额；⑦ 非信任口收到的 DHCPNAK 必须放行，只拦 OFFER 与 ACK，否则客户端看不到服务器拒约；⑧ 客户端自带的 Option 82 必须剥离后按本机 circuit_id 重写，上游已带 Option 82 时保留上游值，不得追加第二条；⑨ 同一 MAC 与 VLAN 出现新租约但 IP 变化时必须替换旧条目，不得追加，MAC 与 VLAN 联合唯一；⑩ 租约到期由 expire 清理并计数，release 删除绑定，重复释放返回 False；⑪ 客户端 REQUEST 携带的 IP 与既有绑定不一致时丢弃，原因码 DHCP_BINDING_MISMATCH；⑫ VLAN 越界、MAC 为空按 DHCP_INVALID_FRAME 拒绝，消息类型未知按 DHCP_UNKNOWN_MSG_TYPE 拒绝。

除了上面这些，还有三个现场反复出现：一是客户端自己会带 Option 82，接入设备如果原样往上送，上游按错误的电路号把地址池分错，一批终端落到隔壁楼宇的网段；二是同一台机器换了租约、IP 变了，绑定表里却留下两条，旧的 IP 仍然能通过校验，等于给未授权设备开了口子；三是服务器拒约的报文被拦掉，客户端什么也收不到，现场只能看见终端反复重启、报障说不清原因。这三处都要在实现里兜住，不能只靠上层配置规避。

硬约束：学习、淘汰、过期与释放在多个接入线程里并发发生，绑定表读写必须串行，容量上限在任何时刻都不得被突破；快照要能完整还原信任端口、绑定与计数，结构非法时按 DHCP_SNAPSHOT_INVALID 拒绝且不动现有数据；统计口径要能对上每一次操作。stats 至少给出 trusted_ports、learned、dropped、evicted、expired、released 六项。

验收：python3 -m pytest -q tests 15 条必须全过，不得改测试、不得跳过、不得按固定输入写死；并发与重启场景自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 网络与通信安全
- type: Bugfix
- module: dhcp_snoop_guard
- typeName: DhcpSnoopGuard
