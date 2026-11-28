# batch52-py-safety-c-19

## 题面

渗透复测交回来的报告说更新接口已经修好了，可线上还是有人能把自己的角色改成管理员。复核发现探测脚本只试了 `role` 和 `roleId` 两种写法，服务端字段其实叫 `role_id`，脚本按精确名去比对字段表，两种写法都对不上，于是一律判"字段不存在、不可写"，提权面就这样漏了一年。范围是 gsb/batch52-py-safety-c-19 的 mass_assignment_scanner.py，类 MassAssignmentScanner，负责针对更新接口构造字段变体，把只读字段、归属字段与余额字段按命名变体注入，再用后续读取核对字段是否真被服务端接受。

公开接口：MassAssignmentScanner(*, transport, reader, max_requests_per_endpoint=64, max_variants=16, max_concurrency=4)；register_endpoint(endpoint, fields)；normalize_field(name)；build_variants(field, value="admin")；probe(endpoint, variant) 返回单次结论；verify(endpoint, field, expected) 用回读值核对；findings() 按探测顺序返回已判定结论；budget_left(endpoint)；stats()；snapshot()；restore(state)。拒绝类异常统一为 MassAssignError(code, detail)。

故障与边界：①字段名要归一后再比对，下划线、驼峰、大小写混写与首尾空白都当作同一字段，`role` 必须能命中服务端的 `role_id`，否则真实可写的提权字段被判不可写；②变体要覆盖原样名、驼峰名与嵌套路径展开三种形态，顺序固定；③字段被接受但值被服务端覆盖时不能算可写，必须用后续读取核对最终值再下结论；④同一个只读字段在创建接口可能可写、在更新接口不可写，两个接口的结论不能互相复用，也不得跨接口命中缓存；⑤接口未注册直接探测抛 MASS_ENDPOINT_UNKNOWN，字段不在接口表里返回 ignored 且不发请求；⑥每接口请求预算受 max_requests_per_endpoint 硬顶，用完抛 MASS_BUDGET_EXHAUSTED，已发请求不回滚；⑦同一（接口, 字段, 变体）的结论必须幂等，重复探测直接复用已有结论，不得重复发请求；⑧变体数受 max_variants 截断，只保留靠前的形态；⑨重复注册同一接口抛 MASS_ENDPOINT_DUPLICATE，接口名为空或字段表为空抛 MASS_INVALID_ENDPOINT；⑩统计口径固定为 probes、writable、ignored、rejected、overwritten、requests 六项；⑪快照固定五个键 version/endpoints/findings/budgets/stats，结构不合法抛 MASS_SNAPSHOT_INVALID 且不改动在线结论；⑫回读核对要支持点号路径，嵌套字段按路径取值而不是只看顶层。

硬约束：并发探测多个接口时共享同一份令牌桶与结论账本，预算扣减、结论写入与统计必须在锁内完成，不得超额发出请求也不得把同一条结论记两次；快照要能深拷贝落盘，重启恢复后已判定结论、各接口剩余预算与统计都要在；请求预算、变体数、并发度都是硬上限，超限报错而不是悄悄降级。

验收：python3 -m pytest -q tests 15 条全过；不得修改测试、跳过或用固定输入写死；并发探测与重启恢复自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 漏洞检测与攻防
- type: Bugfix
- module: mass_assignment_scanner
- typeName: MassAssignmentScanner
