# batch52-py-safety-a-16

## 题面

某运营商 DNS64 出口这两周连出三张故障单：只签了 A 记录的内部服务被解析到 64:ff9b:: 网段的合成地址，客户端做 DNSSEC 校验时报签名不符；排除名单里列过的域名，其子域仍然被合成；NAT64 前缀从 well-known 切到自建段时，旧连接成片超时。三张单子现象不同，但都指向合成判定缺少一层策略校验。范围是 gsb/batch52-py-safety-a-16 的 nat64_synthesis_guard.py，类 Nat64SynthesisGuard，负责维护前缀配置、排除名单、合成结果缓存与各项计数。

公开接口：Nat64SynthesisGuard(*, prefixes=("64:ff9b::/96",), transition_prefixes=(), excluded_suffixes=(), ttl_cap=600)；configure(*, prefixes=None, transition_prefixes=None)；add_exclusion(suffix)；is_excluded(name)；prefix_for_new_connections()；prefixes_for_resolution()；synthesize(name, a_records, dnssec_status=DNSSEC_INSECURE, ttl=300, now=0.0)；synthesize_many(requests, now=0.0)（每个元素是含 name、a_records、dnssec_status、ttl 的字典，按顺序返回）；cache_entries()；purge_expired(now)；reset_counters()；stats()；snapshot()；restore(state)。拒绝时抛 Nat64Error(code, detail)。

故障与边界：①只有 A 记录且 DNSSEC 为 insecure 时才合成，没有 A 记录时返回 nodata，AAAA 文本固定为 8 组 4 位十六进制、全部小写、不做零压缩；②DNSSEC 验证为 secure 但没有 AAAA 的名字必须返回 nodata，reason 为 secure_without_aaaa，不得合成，否则客户端被引到合成地址并绕过端到端校验，客户端因此拿不到可校验的答案；③排除名单按后缀匹配，example.com 被排除后 sub.example.com 同样排除，命中时返回 excluded、reason 为 excluded_suffix，只做精确匹配会让子域漏出名单；④私网与保留地址的 A 记录不合成，reason 为 not_global，解析器不给这类地址分配合成前缀；⑤DNSSEC 为 bogus 时优先返回 bogus，reason 为 dnssec_bogus，且不写缓存，避免把坏数据当成可缓存答案；⑥一次带多条 A 记录时按 IPv4 数值升序输出；⑦TTL 取源记录 TTL 与 ttl_cap 的较小值，缓存过期时刻为写入时的 now 加 TTL，缓存保存合成结果与剩余 TTL，命中时不再回源；⑧前缀切换过渡期内旧前缀仍可解析，但新连接与新合成优先使用配置里的第一个前缀，前缀（含过渡前缀）只接受 96 与 64 位，避免切换瞬间新连接仍落到即将下线的地址；⑨前缀非法时抛 NAT64_PREFIX_INVALID，且不得改动当前生效前缀；⑩名字为空或非字符串抛 NAT64_INVALID_NAME，此类非法请求不计入统计；⑪stats 固定返回 synthesized、nodata、excluded、bogus、cache_hits、purged 六项，nodata 与 excluded 不进缓存，重复命中只计 cache_hits 且结果的 cached 为真，成功合成时 reason 为空串，统计值用于核对每次请求的去向；⑫快照为 version、prefixes、transition_prefixes、excluded、cache、stats 六键深拷贝，excluded 为列表，cache 与 stats 为字典，version 必须为 1，非法结构抛 NAT64_SNAPSHOT_INVALID 且原状态不变。

硬约束：同名并发合成只能落一份缓存，synthesized 不得重复计数；快照恢复后缓存条目、前缀与计数一致，且不与原对象共享结构；purge_expired 幂等，过期条目再次清理返回 0；同一名字不同 A 记录集合按不同缓存键处理；统计与快照都要能解释每一条缓存条目的来源。

验收：python3 -m pytest -q tests 15 条必须全过；不得修改测试、跳过或用固定输入写死；边界行为按题面逐条实现，不要依赖固定样本；并发与重启自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 网络与通信安全
- type: Bugfix
- module: nat64_synthesis_guard
- typeName: Nat64SynthesisGuard
