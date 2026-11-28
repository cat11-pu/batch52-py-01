# batch52-py-safety-c-04

## 题面

优惠券活动上线第二天，运维在访问日志里发现几条不存在的 Set-Cookie，浏览器却真的收到了；再往前翻，入口是一个把用户昵称写进 Location 的下载接口，昵称里带的是百分号编码后的换行，响应头和日志两层都当成普通文本放了过去；同一天还有一条日志被拆成了两行，伪造的登录记录混进了审计表。请把落点在 gsb/batch52-py-safety-c-04 的 crlf_injection_auditor.py、类 CrlfInjectionAuditor 的取值审计补完整，写入响应头与日志行之前都要过这里。

公开接口：CrlfInjectionAuditor(*, max_length=4096, max_findings=512, clock=None)；decode_once(value)；scan(value, sink, source="default")；sanitize_header(value)；header_fingerprint(value)；finding_list()；scan_batch(items)；is_folded_continuation(line)；fold_lines(lines)；stats()；snapshot()；restore(state)。参数不合规统一抛 CrlfError(code, detail)，扫描结果用 ScanResult(ok, codes, decoded, sink)，账本条目用 Finding(source, sink, fingerprint, code, count)。

要修的地方：①decode_once 只解 %XX，两位十六进制大小写都认，按码位取值，非法百分号序列与加号原样保留；②scan 先把值解码一次，再在解码后的串上判定，成对回车换行记 CRLF_PAIR，单独的回车记 CRLF_BARE_CR，单独的换行记 CRLF_BARE_LF；③空字节记 CRLF_NUL_BYTE，Unicode 行分隔符记 CRLF_UNICODE_SEPARATOR，零宽字符记 CRLF_ZERO_WIDTH；④原因码按固定顺序给出且每个最多一次，全部通过时 codes 是空元组；⑤sink 只接受 header 与 log，其它值抛 CRLF_SINK_INVALID；⑥头部长度超过 max_length 抛 CRLF_HEADER_TOO_LONG 并计入 length_rejects，不得截断后继续；⑦sanitize_header 解码后把回车、换行与空字节替换成空格，再把连续空白折成一个空格并去首尾空白；⑧header_fingerprint 对解码一次后的值取 16 位小写十六进制摘要，同一值必须稳定，不同值必须不同；⑨finding_list 按来源与指纹去重，同一来源同一载荷只累加次数，重复扫描计入 suppressed，输出按来源与指纹升序；⑩stats 固定返回 scans、findings、suppressed、length_rejects、folded 五个键，scan_batch 用线程池并发处理并保证计数不缺。

硬约束：账本写入与计数在同一把锁内完成，多线程扫描时不能出现计数比账本条目少的情况；快照是深拷贝，恢复后已报指纹与五个计数都与中断前一致；单条值的扫描长度有硬上限，超限整条拒绝而不是截断。

还有三处要单独点名：审计对象是解码一次后的头值，输入形如百分号编码的回车换行再跟一个 Set-Cookie 头时，在原始串上匹配双字节换行的写法会直接放行，实际解码后已经是完整换行，必须先解码一次，并且单字节回车与单字节换行都要拒绝；折叠头续行以空格或制表符开头，单行扫描会把续行当成独立的安全值，要先按头部语法合并续行再审计；Unicode 行分隔符与零宽字符在部分日志消费端会被当换行，要按消费端语义一并拦截，否则可以伪造日志行。

验收：`python3 -m pytest -q tests` 的 15 条用例全过；不得改测试、跳过或按固定输入写死；并发扫描与重启恢复自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 漏洞检测与攻防
- type: Bugfix
- module: crlf_injection_auditor
- typeName: CrlfInjectionAuditor
