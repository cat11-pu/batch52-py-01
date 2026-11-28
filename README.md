# batch52-py-safety-a-18

## 题面

邮件网关切到 DANE 校验后出了两起事故：上游域名服务器被投毒，返回了没有签名保护的 TLSA 记录，网关仍然照着匹配放行；另有一批服务在证书轮换当天全部握手失败，运维回滚证书之后才恢复。两起事故都指向记录可信度与匹配语义两处判断，运维希望先把校验逻辑改稳再恢复流量。范围是 gsb/batch52-py-safety-a-18 的 dane_tlsa_guard.py，类 DaneTlsaGuard，按 _port._tcp 形式的主机名查询 TLSA 记录并对对端证书链做校验。

公开接口：DaneTlsaGuard(*, max_pins=128)；query_name(host, port, transport="tcp")；verify(*, host, port, transport="tcp", records=(), chain=(), dnssec_status=DNSSEC_SECURE)；match_record(record, chain)；pinned(host, port)；clear_pin(host, port)；pin_count()；stats()；snapshot()；restore(state)；模块级 parse_record(text) 与 validate_record(record)。常量含 USAGE_PKIX_TA、USAGE_PKIX_EE、USAGE_DANE_TA、USAGE_DANE_EE、SELECTOR_FULL_CERT、SELECTOR_SPKI、MATCHING_EXACT、MATCHING_SHA256、MATCHING_SHA512；拒绝时抛 DaneError(code, detail)。

故障与边界：①查询名为 _端口._传输协议.主机，主机归一化小写，端口 1 到 65535，传输协议只收 tcp 与 udp，否则抛 DANE_QUERY_INVALID；②TLSA 文本为四个空白分隔字段 usage、selector、matching 与十六进制数据，首尾空白忽略、数据转小写，字段缺失、非数字、非法十六进制或多余字段抛 DANE_RECORD_INVALID，文本解析要严格，不能接受半截数据；③usage 只允许 0 到 3、selector 只允许 0 与 1、matching 只允许 0 到 2，数据不得为空，validate_record 返回归一化记录，避免把越界字段带进匹配；④只有经 DNSSEC 验证为 secure 的 TLSA 记录才可采信，insecure 记录必须忽略并按无记录处理回退 PKIX，绝不能直接匹配，否则 DANE 从防护手段变成攻击入口，伪造记录可以直接完成中间人；⑤usage 0 与 1 匹配证书链里的 CA，usage 2 与 3 匹配叶子，selector 0 对整证书取摘要、selector 1 对 SPKI 取摘要，混用会永远不匹配，语义混用会让正确证书也被判失败；⑥matching 0 为原始字节精确比较，1 为 SHA256，2 为 SHA512，摘要值按小写十六进制比较；⑦chain 第 0 项为叶子证书，多条 TLSA 任一匹配即通过、status 为 matched 并给出其下标，下标从零开始，全部不匹配才判 rejected、reason 为 no_match，未匹配时 matched_index 为 -1，匹配时 reason 为空串、matched_data 为命中记录的数据；⑧records 为空时回退 PKIX，status 为 fallback、reason 为 no_tlsa、fallback_pkix 为真，由调用方继续走传统证书校验；⑨DNSSEC 为 bogus 时直接 rejected、reason 为 dnssec_bogus，不得回退；⑩匹配成功按 主机:端口 记录 pin，重复校验不改写、后续未匹配不覆盖，clear_pin 返回是否删除，pin 用于观察主机最近一次成功匹配；⑪stats 固定返回 verifications、matched、rejected、fallback、bogus 五项，bogus 同时计入 rejected；⑫快照为 version、pins、stats 三键深拷贝，pins 与 stats 为字典，version 必须为 1，非法结构抛 DANE_SNAPSHOT_INVALID 且原状态不变。

硬约束：pin 数量受 max_pins 硬顶，超出按最旧淘汰；快照恢复后 pin 与计数一致且不共享结构；同一组记录重复校验结果稳定、计数只增一次；轮换期新旧两条记录并存时按任一匹配通过且不告警；匹配顺序按记录给出的顺序进行；快照可跨进程恢复后继续校验。

验收：python3 -m pytest -q tests 15 条必须全过；不得修改测试、跳过或用固定输入写死；边界行为按题面逐条实现，不要依赖固定样本；并发与重启自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 网络与通信安全
- type: Bugfix
- module: dane_tlsa_guard
- typeName: DaneTlsaGuard
