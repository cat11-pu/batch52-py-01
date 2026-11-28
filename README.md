# batch52-py-safety-a-22

## 题面

某租户的虚拟机在隔壁租户的网段里被扫到，镜像口抓到的帧里带着两层 802.1Q 标签，运维按端口清单核对，发现几个上联口同时配了 native VLAN 和一张很宽的允许列表，现场一时说不清是哪条规则漏的。范围是 gsb/batch52-py-safety-a-22 的 vlan_tag_guard.py，类 VlanTagGuard，负责端口级 VLAN 准入与出向打标。这类事故不会只错一处，准入判定、出向打标与 MAC 学习三条链路要一起理顺，否则堵了入口又从出口漏出去。

公开方法：VlanTagGuard()；configure_port(port, *, mode, pvid, allowed=())；port_config(port)；set_allowed(port, vlans)；set_pvid(port, pvid)；admit_frame(port, tags)；egress_tags(port, vlan)；learn_mac(port, mac, vlan, now=0)；learned_macs(port)；open_session(port, session_id, vlan)；sessions_for(port)；stats()；snapshot()；restore(state)。tags 按外层到内层排列，非法配置抛 VlanTagError(code, detail)。

要修的行为：① access 口收到任何带标签的帧一律丢弃，原因码 VLAN_TAG_UNEXPECTED，不带标签的帧进 pvid 且放行；② trunk 口单层标签必须在允许列表内，否则按 VLAN_NOT_ALLOWED 丢弃；③ trunk 口不带标签的帧进当前 pvid，pvid 本身也要在允许列表内，否则同样丢弃；④ 双层标签的外层必须等于 native pvid，否则按 VLAN_NATIVE_MISMATCH 丢弃；⑤ 双层标签帧外层是 native VLAN、内层是非允许 VLAN 时，剥掉外层之后内层仍必须落在允许列表内，不允许只校验外层就放行，否则攻击者可以越权进入其他租户网络；⑥ 允许列表为空表示禁止所有 VLAN，不是允许所有，默认策略是拒绝；⑦ 超过两层的标签帧按 VLAN_TAG_LIMIT 拒绝；⑧ 出向按端口模式处理，access 口一律剥标签，trunk 口非 pvid 打一层标签、pvid 剥标签；⑨ PVID 从 10 改为 20 后，按 10 建立的 MAC 学习与会话必须清除，不能跨 PVID 复用；⑩ 同一端口同一 MAC 只保留一条学习记录，重复学习只更新时间，学习记录按 MAC 升序返回；⑪ 模式未知、VLAN 超出 1 到 4094、重复配置同一端口都按 VLAN_INVALID_CONFIG 拒绝，操作未配置端口按 VLAN_PORT_UNKNOWN 拒绝；⑫ 会话按端口归属，同一端口可开多条会话，sessions_for 按会话标识升序返回。

现场还有两条容易忽略的：一是上联口把允许列表清空后，有人以为空表等于放开，结果整段流量被静默丢弃，排障时看不到任何计数；二是改完 pvid 之后老会话还挂在旧 VLAN 上继续收到组播，终端侧表现为时断时续，切换频繁的办公区一天能报十几次。这两处都要在实现里兜住，排障时也要能从计数上看出来。

硬约束：配置变更与入向判定会在多个转发线程里并发发生，端口策略要么是完整旧版本要么是完整新版本，不能读到半份；快照要能完整还原端口策略、学习记录、会话与计数，结构非法时按 VLAN_SNAPSHOT_INVALID 拒绝且不动现有数据。stats 至少给出 admitted、dropped、learned、pvid_changes、sessions 五项。

验收：python3 -m pytest -q tests 15 条必须全过，不得改测试、不得跳过、不得按固定输入写死；并发与重启场景自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 网络与通信安全
- type: Bugfix
- module: vlan_tag_guard
- typeName: VlanTagGuard
