# batch52-py-safety-c-15

## 题面

威胁情报组这周被两起样本漏报拖住了：一起是样本里的命令控制域名就明文放在字符串区（零密钥异或），提取工具按字符串熵过滤，把熵只有三点七的域名当噪声丢掉，最终报成没有配置；另一起是同一台基础设施在样本里分别写成大小写混用和带末尾点的形式，被当成两个地址分别入库，封禁名单一半失效。范围是 gsb/batch52-py-safety-c-15 的 malware_config_extractor.py，类 MalwareConfigExtractor，负责字符串提取、单字节异或枚举、结构识别、置信排序与样本预算。

公开接口：MalwareConfigExtractor(*, max_xor_attempts=256, max_candidates=32, min_printable_run=6, max_string_bytes=512, max_duration_seconds=10.0)；extract_strings(blob)；try_xor(blob, key)；harvest(candidates)；rank(candidates)；scan(blob)；budget()；reset()；snapshot()；restore(state)；stats()。拒绝一律抛 MalwareError(code, detail)。

要修的地方：①extract_strings 只接受字节串，可打印 ASCII 连续段按 min_printable_run 截取、超过 max_string_bytes 切段，非字节入参报 MALWARE_BLOB_INVALID；②try_xor 的 key 只接受 0 到 255 的整数，布尔值不算整数，越界或非整数报 MALWARE_KEY_INVALID，解密结果保持原长度；③单样本解密尝试次数受 max_xor_attempts 限制，用尽后继续尝试报 MALWARE_BUDGET_EXHAUSTED，budget 返回 limit、used、remaining 三项；④harvest 只保留结构合法的候选，域名至少两段且末段为 2 到 24 位字母，IPv4 四段各 0 到 255，URL 只认 http 与 https，端口 1 到 65535，非法候选跳过，重复候选按归一化后的主机名与端口保留首次出现；⑤候选去重必须按归一化后的主机名与端口比较，大小写不同或带末尾点的写法要落到同一个基础设施，否则同一台服务器会被重复入库；⑥rank 的结构分：URL 70、域名 55、IPv4 45，显式端口加 10，URL 带路径再加 5，封顶 100；排序按分数降序、同分按主机名升序；非法候选报 MALWARE_CANDIDATE_INVALID；⑦零密钥异或等于明文，命令控制列表常以这种方式存放；只保留熵大于四的可打印串会把熵约三点七的明文域名当噪声丢掉，域名与地址结构命中时必须以结构分保留候选，否则命令控制基础设施漏报；⑧scan 是对单样本的完整流程：先算内容哈希，命中缓存直接返回并计入命中；否则按密钥枚举解密、提取字符串、筛选排序，候选数超过 max_candidates 时截断并标记；⑨解密尝试预算耗尽时必须把结果标记为不完整，不能输出空候选列表当作没有配置；⑩同一内容哈希只分析一次，重复调用不重新消耗尝试预算；⑪snapshot 是深拷贝，含 version、cache、counters 三项，restore 遇到缺字段或类型不对报 MALWARE_SNAPSHOT_INVALID 且不动现存缓存；⑫stats 固定返回 scans、cached_hits、attempts、candidates、truncated、restores。

硬性约束：多线程对同一样本或多个样本解密时共享尝试预算、缓存与计数，取预算、写缓存、累加统计要持同一把锁，六路并发下 attempts 与 scans 不得丢；快照恢复后已分析结论、内容哈希索引与各计数要与中断前一致，恢复后重复分析同一样本仍命中缓存。

验收：python3 -m pytest -q tests 15 条全过；不得改测试、跳过或按固定输入写死；并发与重启自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 漏洞检测与攻防
- type: Bugfix
- module: malware_config_extractor
- typeName: MalwareConfigExtractor
