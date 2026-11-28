# batch52-py-safety-a-01

## 题面

堡垒机的权限回收这周连出三张事故单：一名上周办完离职手续的运维，手里那本去年签发的属性证书还能连生产库，网关读到证书里的 role:admin 就直接放行，审计里只留下一条成功记录，事后没人能说清他到底动过哪些库；另一张单子里 CA 已经把某人的证书写进吊销清单，网关却照旧认可，越权窗口一直开到有人手工封号为止；还有一次网关重启后角色表整份归零，值班同学临时手工补权限，反而把不该给的角色发到了外包账号上。范围是 gsb/batch52-py-safety-a-01 的 attr_cert_role_broker.py，类 AttributeCertRoleBroker，负责把 CA 签发的属性证书换算成可授权角色集合，供堡垒机与网关做权限判定，任何一条判定错漏都可能变成横向移动和权限提升的入口。

公开接口：AttributeCertRoleBroker(max_depth=8, max_certificates=1000, require_crl=False)；register_certificate(issuer, serial, subject, holder_spki_sha256, not_before, not_after, roles, now)；bind_holder(issuer, serial, holder_spki_sha256, now)；roles_for_subject(subject, now)；revoke_certificate(issuer, serial, reason, now)；apply_crl(crl, now)；其余公开方法见同文件；拒绝抛 AttributeCertError(code)。

故障与边界：①同一 issuer 与 serial 重复登记时，内容一致按幂等返回原记录并计入 duplicates，内容不一致必须拒绝，防止有人拿同一序列号顶替他人证书；②角色先按字典序去重，再按角色映射做嵌套展开，顺序必须稳定，避免同一份证书在不同网关得到不同角色集；③同一主体可持多本证书，按主体查询要把所有仍然有效的证书角色合并后排序，不能因为遍历顺序不同而漏掉其中一本；④已吊销证书的角色不得出现在任何查询结果里，吊销之后连已经缓存过的判定也要立刻失效，不能留下继续放行的旧结论；⑤吊销清单按版本号单调推进，版本号不增加的整份丢弃，新版本里没有列出的既有撤销不得回滚，防止攻击者用旧清单洗白已撤销证书；⑥未拿到任何吊销清单且 require_crl 为真时，按主体查询必须报吊销信息不可用并按拒绝处理，宁可拒绝也不能当成未吊销放行，这是失效关闭的底线；⑦证书过了 notAfter 或还没到 notBefore 就不再授予角色，哪怕同一主体还有别的有效证书，时间窗判定一律以服务端时钟为准；⑧角色展开遇到互相引用的环按已访问集合去重，每个角色只出现一次，深度超过 max_depth 时整次查询报错而不是返回半份角色，避免半份授权被当成完整结果；⑨批量导入必须原子，任一行非法则一条都不落库，避免只导入一半导致同一主体角色残缺；⑩证书总数受 max_certificates 硬顶，超出报容量错误，不允许无限登记把内存和查询耗时拖垮。

硬约束：登记、撤销与清单更新在同一把锁内完成，并发登记不得丢角色、不得串号，也不能让两本证书互相覆盖；快照必须是可 JSON 序列化的深拷贝，certificates 为列表，恢复后证书、持有者绑定、角色映射、吊销版本与计数都要在且不与实例共享结构，重启后不得出现权限真空；同一 payload 重复登记与重复撤销必须幂等，重试风暴不能把计数打花；角色缓存按证书序列号与清单版本双键失效，清单版本推进后旧结果不得复用，避免缓存变成绕过吊销的后门。

验收：python3 -m pytest -q tests 15 条必须全过；不得改测试、跳过、按固定输入写死；并发与重启自行验证；只做本地实现，不引入外部依赖。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 身份认证
- type: Bugfix
- module: attr_cert_role_broker
- typeName: AttributeCertRoleBroker
