# batch52-py-safety-r-01

## 题面

风控侧这个月连着报了三起同类事故：网关把一个来自外部系统的反序列化报文按内部类型解析后直接执行了构造器，事后才发现报文里套着的字段类型来自一个根本不在业务清单里的包；另一起是攻击者把类型引用绕成互相指向的环，解析线程一路递归到栈溢出，整个实例被打挂；还有一次两个团队恰好都定义了同名类型，白名单按短名配置，结果把外部租户的类型也一起放了进来。范围是 gsb/batch52-py-safety-r-01 的 deserialization_type_guard.py，类 DeserializationTypeGuard，负责在反序列化之前建立类型图、按全限定名白名单裁决，并留下可追溯的审计记录，任何一处漏判都可能变成远程代码执行的入口。值班同学还发现，出事那几次裁决在审计里只剩一行成功记录，连被拦下的类型名都没留下，事后定位只能靠猜。

公开接口：DeserializationTypeGuard(*, max_depth=4, max_audit=200)；register_type(qualified_name, fields, *, polymorphic=False)；allow_type(qualified_name)；disallow_type(qualified_name)；is_allowed(qualified_name)；describe_type(qualified_name)；resolve_field_type(type_name, field_name)；build_type_graph(root_type)；parse_payload(raw)；validate_payload(payload, *, root_type, now=None)；audit_entries()；stats()；snapshot()、restore(state)；其余公开方法见同文件；拒绝抛 TypeGuardError(code, detail)。

故障与边界：①多态字段的实际类型必须按报文里声明的全限定类型继续裁决，不能拿字段的声明类型顶替，否则内层 gadget 类型会顺着外层白名单混进来，字段按登记顺序保存；②类型图出现循环引用时按深度上限整单拒绝，并在报错详情里标注环上的类型，不能只截断递归返回半张图；③同名短类型出现在不同包下时一律按全限定名区分，白名单里放行 app.models.User 不等于放行 billing.models.User；④根类型未登记或未放行都要拒绝，分别报 TYPE_UNKNOWN 与 TYPE_NOT_ALLOWED；⑤报文里出现未声明字段报 FIELD_NOT_DECLARED，必填字段缺失报 FIELD_MISSING；⑥非多态字段的实际类型与声明不一致报 FIELD_TYPE_MISMATCH，并给出实际类型，blocked_type 填违规发生处的类型，类型不匹配时填报文里的实际类型；⑦类型图以根为第 0 层、按边数计层，超过 max_depth 报 DEPTH_LIMIT_EXCEEDED，nodes 与 edges 按全限定名字典序返回；⑧同一类型重复登记且字段完全一致按幂等处理并计入 duplicates，字段不一致报 TYPE_DUPLICATE，不能悄悄覆盖；⑨parse_payload 只接受 JSON 对象，语法错误或顶层不是对象一律报 PAYLOAD_INVALID；⑩审计按 seq 从 1 递增，只保留最近 max_audit 条，audit_entries 升序返回，每条含 seq、root_type、allowed、code、blocked_type、chain；⑪快照固定含 schema、types、allowed、audit、stats 五个键，必须是可 JSON 序列化的深拷贝，结构不合法报 SNAPSHOT_INVALID 且原状态不变；⑫审计里的类型链按根到叶的深度优先顺序记录，只记对象类型、标量不计入，同一层按字段登记顺序，拒绝路径也要先落一条带错误码的记录再返回，不能因为抛异常把审计漏掉。

硬约束：登记、放行、裁决与审计在同一把锁内完成，并发登记不得丢类型、不得串号；stats 返回 decisions、allowed、blocked、graphs、duplicates 五个计数，重试不能把它们打花；类型图遍历要有节点数与深度预算，环检测不能把 CPU 拖死；重复登记与重复裁决必须幂等，重试风暴不能把 duplicates 和 decisions 计数打花；重启或快照恢复后类型表、白名单、审计与计数都要在，且不与实例共享结构，恢复失败的半份数据一律丢弃。

验收：python3 -m pytest -q tests 15 条必须全过；不得改测试、跳过、按固定输入写死；并发与重启自行验证；只做本地实现，不引入外部依赖。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 漏洞检测与攻防
- type: Bugfix
- module: deserialization_type_guard
- typeName: DeserializationTypeGuard
