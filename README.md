# batch52-py-safety-b-19

## 题面

一次内核配置接口的灰度里，安全团队用畸形消息打了一轮：外层属性长度 16 字节、内层声明 20 字节而实际只剩 12 字节，服务端没报错，回包里带出了上一条消息的残留字节；另一个租户在只读网络命名空间里发了写请求，因为有全局权限被直接放行；还有运维拉取全量转储时被服务端一次次续传拖到超时。压测脚本只改了几个长度字段，就把整条链路的边界假设打穿了。范围是 gsb/batch52-py-safety-b-19 下的 netlink_attr_guard.py，类名 NetlinkAttrGuard，负责属性逐层解析、按策略表校验必需与可选属性、按命名空间判定写权限，以及转储分页预算。

公开接口：parse_attrs(buffer, *, max_depth=3)；NetlinkAttrGuard(*, max_depth=3, max_total_len=4096, max_attrs=64, dump_budget=32)；define_policy(request_type, *, required=(), optional=(), write=False)；policy(request_type)；set_namespace_mode(namespace, mode)；validate(namespace, request_type, buffer)；slice_dump(entries, cursor=0)；policies()；namespaces()；snapshot()；restore(state)；stats()。属性与校验结果分别用 Attr、AttrReport 表示，Attr 字段为 type_id、nested、payload、offset、children，AttrReport 字段为 ok、code、request_type、namespace、attrs、missing、offset，分页用 DumpPage 且字段为 items、next_cursor、has_more，拒绝抛 NetlinkAttrError(code, detail=None, offset=None)。

现象与边界：①属性头为小端两字节长度加两字节类型，长度含头部，负载按四字节对齐；②空缓冲区返回空元组，头部不足四字节、声明长度小于四字节、声明长度超过剩余字节分别报 NATTR_TRUNCATED 或 NATTR_INVALID_LEN，并在 offset 给出出错属性起点；③嵌套标志位 0x8000 的属性递归解析子属性，子属性 offset 用相对整段缓冲区的绝对偏移，嵌套层数超过 max_depth 报 NATTR_DEPTH_EXCEEDED；④嵌套声明长度必须逐层与该层实际剩余字节比对，内层声明长度大于剩余字节时必须拒绝并给出偏移，不能按外层长度切完就直接按内层声明长度读取；⑤策略表以请求类型为键，required 与 optional 按类型去重升序保存，必需属性缺失时 validate 返回 ok 为 False、code 为 missing_required、missing 按类型升序，校验通过时 code 为 ok、missing 为空元组、offset 为 None；⑥出现既非必需也非可选的属性时返回 unexpected_attr 并带该属性 offset；⑦同一类型重复出现返回 duplicate_attr 并带第二次出现的 offset；⑧未登记请求类型报 NATTR_POLICY_UNKNOWN，未登记命名空间报 NATTR_NAMESPACE_UNKNOWN，mode 只接受 rw 与 ro，其余报 NATTR_NAMESPACE_INVALID；⑨只读命名空间里的写请求必须拒绝，不能因为调用方有全局写权限就放行，写请求只在 rw 命名空间放行；⑩缓冲区超过 max_total_len 报 NATTR_TOO_LARGE，属性个数超过 max_attrs 报 NATTR_TOO_MANY；⑪转储分页每页最多 dump_budget 条，条目超过预算时按预算截断并置 has_more、游标指向下一页，不能无限续传，dumped 按已下发条目数累计；⑫snapshot 深拷贝，快照包含 version、policies、namespaces、stats 四个键，restore 非法结构报 NATTR_SNAPSHOT_INVALID 且不破坏现有状态。

硬约束：策略热更新与 validate 共享同一临界区，单次校验只能看到一份完整策略表；同一策略并发求值不得出现必需属性列表只更新一半的结果；快照恢复后策略、命名空间模式与计数齐全且不与原实例共享可变结构。namespaces 按名字升序返回 (name, mode)，stats 返回 policies、namespaces、validated、rejected、dumped 五个键。

验收：python3 -m pytest -q tests 的 15 条用例必须全过，测试不得修改、跳过或按固定输入写死；并发与快照恢复自行验证，只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 系统安全
- type: Bugfix
- module: netlink_attr_guard
- typeName: NetlinkAttrGuard
