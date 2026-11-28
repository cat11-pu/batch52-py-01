# batch52-py-safety-a-30

## 题面

网关设备发现出怪事：音箱的 LOCATION 指向公网，网关照样去抓；同一台 NAS 每三十秒被重新发现，位置来回跳。SSDP 是内网暴露面里最容易被忽视的一环：LOCATION 不做同网段校验，网关就成了 SSRF 跳板，攻击者可借它逐段探测内网、把描述文件带出去；响应源不校验，伪造响应能污染缓存，把用户引到恶意端点，缓存投毒还会持续一段时间；M-SEARCH 不限速，本身就能被拿来做反射放大。设备发现本来只在本地链路内进行，网关一旦把它代理到跨网段，所有信任假设都要重新核对：谁发的、发到哪、内容能不能碰。落点 gsb/batch52-py-safety-a-30 的 ssdp_discovery_guard.py，类 SsdpDiscoveryGuard，要求把响应源校验、LOCATION 限制与缓存生命周期一起收口。

公开接口：SsdpDiscoveryGuard(*, subnets, age_cap, limit, window, cache_cap)；parse_search(src, raw)、allow_search(src, now)、register_response(usn, st, location, max_age, src, now)；devices、cache_size、expire_cache、stats、snapshot()、restore(state)。拒绝抛 SsdpGuardError(code)。

故障与边界：①parse_search 回 mx、man 去引号、st、host，解析要容忍大小写但不能放过畸形行，字段缺失时不能猜默认值；②首行非 M-SEARCH * HTTP/1.1、MAN 非 ssdp:discover、MX 不在 1 到 5、ST 空均抛 SSDP_SEARCH，MX 越大越容易被用来放大延迟，畸形行不能带着默认值进缓存；③allow_search 同源 window 秒内达 limit 抛 SSDP_RATE，限速按源地址计数，不能按全局计数，窗口按秒滑动，旧记录要及时清理；④register_response 按 usn+st 去重，同键更新位置与 max-age 并回条目，重复登记不能堆出多份，去重键不区分大小写，USN 与 ST 的写法差异不能造出两条记录；⑤max_age≤0 抛 SSDP_MAXAGE，超 age_cap 截顶，超长存活等于延长缓存投毒窗口，上限保护的是自身内存与上游带宽；⑥devices 只回未过期条目、按 usn 升序，满 max_age 过期，结果要稳定可复现，同一时刻多次查询不能给出不同顺序；⑦expire_cache 删过期项回条数，cache_size 为条数，过期清理要能重复执行而不重复计数；⑧响应源与请求目标不一致直接丢弃，防止伪造响应污染缓存，源地址校验要在入缓存之前完成；⑨LOCATION 只许 http 且同网段、不跟重定向，否则 SSDP_LOCATION，必须阻断 SSRF 与跨网段探测，重定向链一律不跟；⑩同 USN NOTIFY 取更小 max-age 按新值过期，byebye 移除，设备下线不能靠等过期，移除后同 USN 再出现要当新设备处理；⑪stats 返回 searches、rate_limited、registered、expired，计数要能对账，限速与注册数量对不上说明有丢更新。

硬约束：同源 M-SEARCH 与同 USN NOTIFY 并发时窗口与缓存不得错乱；snapshot 为 version、cache、search_log、stats 深拷贝，restore 版本非 1 或结构不全抛 SSDP_SNAPSHOT；缓存按 cache_cap 硬顶、满淘汰最早到期。缓存是设备描述的唯一来源，任何半更新都会让后续抓取指向错误端点；快照恢复后限速窗口同样要保留，不能让重启变成绕过限速的机会。

验收：python3 -m pytest -q tests 15 条全过，不改测试不跳不写死；并发重启自验；只做本地。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 网络与通信安全
- type: Bugfix
- module: ssdp_discovery_guard
- typeName: SsdpDiscoveryGuard
