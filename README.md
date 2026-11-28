# batch52-py-safety-a-29

## 题面

边缘机房连吃投诉：正常 DNS 客户端查几十次被封半小时，真的 memcached 反射大响应却照常放行。UDP 反射放大是典型的带宽型攻击，攻击者伪造源地址，把无连接服务的大响应打到受害者，网关如果按目的地址聚合字节比，就会把正常用户一分钟里的多次小响应累加成放大流量，反过来真正的反射流量又因为缺少配对而被放过；白名单与封禁表没有边界，还会被拿来做二次放大。正常业务被误封只是表象，真正危险的是反射流量从网关穿过去，带宽被打满时上游先受影响，事后定位却要翻很久的流表记录。落点 gsb/batch52-py-safety-a-29 的 udp_reflection_guard.py，类 UdpReflectionGuard，要求按单请求单响应配对计量，并把威胁判定与资源上限一起收紧。

公开接口：UdpReflectionGuard(*, ratio, min_bytes, ttl, ban_ttl, ban_cap, whitelist)；classify；note_request(src, dst, sport, dport, service, req_bytes, now)、note_response(token, resp_bytes, now)、note_unsolicited(src, dst, dport, resp_bytes)；expire_pairs、stats、snapshot()、restore(state)。拒绝抛 UdpReflectionError(code)。

故障与边界：①ratio≤1、min_bytes<0、ttl 与 ban_cap≤0 抛 UDP_CONFIG，参数越界等于关掉判定，必须在构造时就挡回，不能让运行期继续做无意义的判定；②classify 只按单请求单响应算比值，小于 min_bytes 为 normal，达 ratio 为 reflection，绝不能按目的地址把多条响应累加，计量单位是字节，不能把请求数与响应数混在一起比；③字节非法给 UDP_BYTES，服务不在支持集给 UDP_SERVICE，未知服务不能落到默认放行，服务名要与端口语义对应，不能把别的协议塞进白名单；④note_request 每次发唯一一次性令牌，同五元组不同，令牌不允许重复，只在本进程内有效，跨重启是否保留由快照决定；⑤note_response 只认该令牌那次请求，回 verdict 与 drop，reflection 为真；⑥令牌用过即废，重复用或超 ttl 给 UDP_PAIR，过期项不消费，expire_pairs 回数，配对窗口是防重放的关键；⑦无请求的响应走 note_unsolicited，verdict 为 unsolicited，达 min_bytes 丢，这类响应最像放大攻击的第一步，源地址本身就可能是伪造的；⑧白名单按服务与源网段放行大响应，非白名单源只限速不永封，白名单不能变成后门，条目按网段最长前缀理解，避免相邻网段被顺带放行；⑨封禁按 ban_ttl 衰减，表满淘汰最早到期非拒新条目，封禁表是有限资源；⑩stats 回 requests、responses、dropped、allowed，计数要能用于容量规划与告警联动。

硬约束：并发时配对表与封禁表不丢条目；snapshot 为 version、pairs、bans、stats 深拷贝，restore 版本非 1 或结构不全抛 UDP_SNAPSHOT；两表按容量硬顶，容量使用情况要能被观测，运维据此判断是否需要扩容。配对表按令牌索引，重复令牌会串掉两条流；封禁与统计在并发下必须一致，否则限速会出现假阴性；快照恢复后封禁不能凭空消失，也不能把已丢弃的响应补放回去。

验收：python3 -m pytest -q tests 15 条全过，不改测试不跳不写死；并发重启自验；只做本地。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 网络与通信安全
- type: Bugfix
- module: udp_reflection_guard
- typeName: UdpReflectionGuard
