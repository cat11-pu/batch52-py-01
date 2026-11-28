# batch52-py-safety-a-19

## 题面

一次 SAN 割接之后机房连续报障：存储团队按新 zone set 激活时报了成员冲突，可主机已经能看到部分不该看到的卷；另一套双活配置里同一个 WWN 被放进两个 zone，激活竟然成功，业务数据跨域暴露；默认分区关闭的交换机重启之后，未入 zone 的端口又能互相访问。三张单分别指向激活原子性、成员互斥与重启恢复。范围是 gsb/batch52-py-safety-a-19 的 fc_zone_guard.py，类 FcZoneGuard，负责维护 WWN 端口、zone、zone set 与当前生效配置。

公开接口：FcZoneGuard(*, default_zone_policy="deny", max_zones=64, max_members_per_zone=32)；register_port(wwn, role)；port_info(wwn)；add_zone(name, members=())；remove_zone(name)；add_member(zone, wwn)；remove_member(zone, wwn)；zone(name)；zone_names()；create_zone_set(name, zones)；zone_set(name)；activate_zone_set(name)；rollback()；active_zone_set()；set_default_zone(policy)；visible_targets(wwn)；set_lun_mask(initiator, target, luns)；lun_mask_for(initiator, target)；reboot()；stats()；snapshot()；restore(state)。拒绝时抛 FcError(code, detail)。

故障与边界：①WWN 为 8 组两位十六进制、冒号分隔，统一小写，非法抛 FC_INVALID_WWN，角色只收 initiator、target、both，否则抛 FC_INVALID_REQUEST；②zone 成员去重并按 WWN 升序，zone 名重复抛 FC_ZONE_EXISTS，空名抛 FC_INVALID_REQUEST，zone_names 升序，成员顺序稳定便于比对配置；③zone 数量受 max_zones、成员数受 max_members_per_zone 硬顶，超限抛 FC_ZONE_FULL，重复添加成员幂等，add_member 返回当前成员数；④删除不存在的成员返回假，删除不存在的 zone 抛 FC_ZONE_NOT_FOUND，remove_zone 成功返回真，删除操作不产生副作用；⑤zone set 引用不存在的 zone、空引用或空名抛 FC_ZONE_SET_INVALID，重复引用的 zone 只保留一次，避免激活时才发现引用错误；⑥激活要先整份校验再原子替换，成员冲突时报错且旧生效配置原样保留，不能出现半套分区，避免只落一半规则的主机可见性；⑦同一 WWN 同时出现在被激活 zone set 的两个 zone 时整份拒绝，防止主机跨业务域访问存储；⑧未激活的 zone set 只算配置态，重启后按生效 zone 恢复；激活同一 zone set 幂等，rollback 回到上一个生效配置，无历史时返回空；⑨默认分区为 deny 时未入 zone 的端口互相不可见，为 allow 时仅未入 zone 的端口互通，不能因为查不到 zone 就退回允许；⑩visible_targets 只返回同 zone 内角色为 target 或 both 的端口、按 WWN 升序，发起方不是 initiator 或 both 时返回空，未知 WWN 返回空；⑪LUN 掩码按发起方与目标记录，取值 0 到 255、去重升序，非法抛 FC_LUN_MASK_INVALID，显式空掩码使该目标不可见，掩码为空表示该目标对该发起方隐藏；⑫stats 固定返回 activations、rejections、rollbacks、reboots 四项，activations 只在生效配置真的变化时加一；快照为 version、ports、zones、zone_sets、active、history、lun_masks、default_zone、stats 九键深拷贝，zones、zone_sets、lun_masks、stats 为字典，history 为列表，active 为字符串或空，version 必须为 1，非法结构抛 FC_SNAPSHOT_INVALID 且原状态不变。

硬约束：激活做全量校验加原子替换，失败不得改动生效配置；重启只按生效配置恢复，丢弃未激活的配置态；同一 WWN 的互斥校验在激活时整体完成；快照恢复后 zone、zone set、生效配置、LUN 掩码与计数一致且不共享结构；配置态变更不得影响当前生效的可见关系；回滚只允许退回上一个生效配置。

验收：python3 -m pytest -q tests 15 条必须全过；不得修改测试、跳过或用固定输入写死；边界行为按题面逐条实现，不要依赖固定样本；并发与重启自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 网络与通信安全
- type: Bugfix
- module: fc_zone_guard
- typeName: FcZoneGuard
