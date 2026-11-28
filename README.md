# batch52-py-safety-c-02

## 题面

上周三凌晨有租户通过查询接口把别人的工单整批读走了，事后复盘发现请求体里塞的是 `$where` 表达式，网关那层只做了字段名白名单，把以美元符开头的键当成普通字段放了过去；同一个接口还有一个更隐蔽的入口，操作符藏在 `$and` 数组里的第二层对象里，检查代码只看顶层，照样放行。请把落点在 gsb/batch52-py-safety-c-02 的 nosql_operator_guard.py、类 NoSqlOperatorGuard 的请求体检查做完整，所有查询构造之前的入口都走这里。

公开接口：NoSqlOperatorGuard(*, max_depth=32, max_keys=256, max_rejects=1024, clock=None)；inspect(payload)；inspect_batch(payloads)；allowed_operator(name)；normalize_key(name)；deny_operator(name) 与 allow_operator(name)；record_reject(key, path)；rejects()；depth_of(payload)；stats()；snapshot()；restore(state)。整份拒收抛 NoSqlGuardError(code, detail)，判定结果用 InspectionResult(allowed, reason, operator, hit_path, depth)，拒绝账本条目用 RejectEntry(operator, path, count)。

要修的地方：①只接受 dict 或 list 作根，其他类型当场抛 NOSQL_PAYLOAD_INVALID；②dict 与 list 都要逐层下钻，dict 的每个键先计一次键配额，list 的元素按方括号加序号进路径；③只读比较类操作符放行，服务端求值类操作符拒绝，拒绝原因固定为 NOSQL_OPERATOR_DENIED；④以美元符开头但两张表都没有的名字按 NOSQL_OPERATOR_UNKNOWN 拒绝，不能当成普通字段放行；⑤命中路径按点号与方括号拼出来，顶层键直接写名字，数组元素写成 $and[0].$expr 这种形态；⑥单请求键数超过 max_keys 时整份拒绝，原因 NOSQL_KEY_BUDGET，并计入 quota_exceeded，不允许截断后继续；⑦嵌套深度超过 max_depth 同样整份拒绝，原因 NOSQL_DEPTH_EXCEEDED；⑧depth_of 返回最大嵌套深度，顶层容器记 1、标量记 0，dict 与 list 各算一层；⑨拒绝时自动把操作符与命中路径记进账本，同一对键值只累加次数不新增条目；⑩账本封顶 max_rejects 条，超出淘汰最早一条，rejects() 按首次出现顺序返回；⑪stats 固定返回 inspections、allowed、rejected、rejects、max_depth_seen、quota_exceeded 六个键，不多不少。

硬约束：inspect_batch 用线程池并行检查，共享计数与拒绝账本由 threading.Lock 保护，八份请求并发进来之后 inspections 必须等于输入条数；快照是深拷贝，恢复后账本、六项计数与运行期新增的拒绝名单都要在；深度预算必须显式判断，不能靠递归到解释器上限才发现问题。

还有三处要单独点名：内层对象里的服务端求值操作符也必须拦，请求体形如外层 $and、里层 $expr 再套 $function 的时候，自然写法只查顶层键，里层被当成普通子文档放行进了查询，这个洞等于让租户用服务端脚本绕过租户过滤；两百层嵌套的对象在递归实现里会先撞上解释器的递归上限抛出 RecursionError，期望在进入递归之前就按显式深度上限拒掉并给出可读原因；键名前后带空白或写成全角字符时不能算合法操作符，必须先按解析规则归一再做判定，否则 $ne 的变体可以绕过阻断。

验收：`python3 -m pytest -q tests` 的 15 条用例全过；不得改测试、跳过或按固定输入写死；并发检查与重启恢复自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 漏洞检测与攻防
- type: Bugfix
- module: nosql_operator_guard
- typeName: NoSqlOperatorGuard
