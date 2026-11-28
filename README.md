# batch52-py-safety-c-18

## 题面

上线前做越权复核，风控同学在网关日志里看到一条被允许的写操作：请求体里两个同名 `role` 键，一个 user 一个 admin，前端读到的还是 user，后端鉴权模块读到的却是 admin，于是普通账号改了自己的角色。复核工具把这个载荷标成"无差异"，原因是它用同一个标准解析器解析了两遍再比较，两边当然一样。范围是 gsb/batch52-py-safety-c-18 的 json_parser_differential.py，类 JsonParserDifferential，用两套解析语义对同一段 JSON 分别求值并输出可利用的取值差异。

公开接口：JsonParserDifferential(*, max_input_bytes=65536, max_depth=32, max_fields=1000)；parse_first(text) 按重复键取首值语义解析；parse_last(text) 按重复键取末值语义解析；flatten(value) 把嵌套结构摊平成点号路径；diff(first, last) 返回字段级差异元组；analyze(text) 一次完成双语义解析与比对并按内容哈希缓存；risky_paths() 返回累计的高危差异路径；cache_size() 返回当前缓存条目数；stats()；snapshot()；restore(state)。拒绝类异常统一为 JsonDiffError(code, detail)。

故障与边界：①两套语义必须分别求值，重复键取首值与取末值得到的结果要能不同，否则鉴权字段的取值差永远看不出来；②同一段文本里出现两个同名 role 键、取值分别是 user 与 admin 时，必须输出 role 路径的取值差异并标为高危；③数值超出双精度范围时一套语义报错、一套取到无穷，这种差异要归为高危而不是当成解析失败跳过；④孤立代理对的转义在严格与宽松解析下结果不同，要单独归类为可利用差异；⑤展平后对象的子键用点号连接、数组元素用下标连接，路径必须稳定可排序；⑥diff 要覆盖只在一侧存在的路径，分别标记 only_first 与 only_last；⑦高危判定按路径末段是否落在权限、角色、归属、余额等敏感字段集合里，其余为低危；⑧输入字节数超过 max_input_bytes 抛 JSONDIFF_INPUT_TOO_LARGE，嵌套层数超过 max_depth 抛 JSONDIFF_DEPTH_EXCEEDED，非法 JSON 抛 JSONDIFF_PARSE_ERROR，都不能截断后继续算；⑨单次比较的字段数超过 max_fields 抛 JSONDIFF_FIELD_LIMIT；⑩同一段文本重复分析必须命中内容哈希缓存，结论一致且不重复计解析次数；⑪快照固定四个键 version/risk/stats/cache，结构不合法抛 JSONDIFF_SNAPSHOT_INVALID 且不改动在线状态；⑫差异结果按路径升序返回，同一载荷多次分析结果顺序一致。

硬约束：并发比较多个载荷时共享同一份缓存与统计，缓存命中、写入与计数必须在锁内完成，不得出现同一段文本被重复解析；快照要能深拷贝落盘，重启恢复后高危路径、统计与缓存都要在；输入长度、嵌套深度、字段数与缓存条目数都是硬上限，超限报错而不是静默丢弃。

验收：python3 -m pytest -q tests 15 条全过；不得修改测试、跳过或用固定输入写死；并发与重启恢复自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 漏洞检测与攻防
- type: Bugfix
- module: json_parser_differential
- typeName: JsonParserDifferential
