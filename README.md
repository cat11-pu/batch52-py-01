# batch52-py-safety-a-28

## 题面

移动端成批掉线：网关换新证书，客户端固定 pin 还停在旧集；另一个域名的 pin 集早该轮换，报警只堆一条。证书固定是对抗中间人签发链的最后一道闸门，pin 集轮换若没有宽限，一次正常换证就能在窗口期把全量连接打成拒绝服务；反过来 report_only 与聚合上报做不好，违规既拦不住也看不清，攻击者用一张伪造证书就可能把整批客户端引到仿冒端点；客户端侧只能靠预置 pin 认服务端身份，pin 集一旦管错，中间人就拿到了长期通行证。落点 gsb/batch52-py-safety-a-28 的 tls_pin_set_guard.py，类 TlsPinSetGuard，要求把 pin 归一、轮换宽限与违规上报一起收口。

公开接口：TlsPinSetGuard(mode="enforce")；add_pin_set(host, version, pins, not_before, not_after)、pin_sets、current_version、promote_backup(host, version)；verify_chain(host, spki_sha256)、snapshot()、restore(state)。拒绝抛 TlsPinError(code)。

故障与边界：①pin 去冒号转小写后须为 64 位十六进制，否则 TLS_PIN，归一化不统一会让同一个 SPKI 在两处算出不同指纹；②集合内去重排序，空集 TLS_SET_EMPTY，空集等于没有校验目标，不能当成通配放行，集合内部排序是为了让比对结果稳定可复现；③not_before 不小于 not_after 给 TLS_WINDOW，同版本重复给 TLS_VERSION，时间窗写反会让集合永远不生效；④pin_sets 按版本升序回 version、pins、backup，current_version 取最高非备份集，无集或未知域名给 TLS_NO_POLICY，版本顺序错乱会让旧集压住新集，备份集不能抢在当前集前面参与匹配；⑤verify_chain 链上任一 SPKI 命中当前集任一 pin 即通过，回 allowed、reason、matched_version、mode，命中 pin_match，链上任意一环命中都算，不能只看叶证书，命中记录要能回答是哪一个版本放行的；⑥未命中 allowed False、reason pin_mismatch、matched_version None，记违规，违规按域名分开计数并落审计，便于定位受影响面；⑦promote_backup 备份转正、原当前转备份，转正必须原子，不能出现两个当前集；⑧enforce 拒绝违规，report_only 只计数不断连接，两种模式共用同一套匹配逻辑，不能各写一套判定，report_only 也不能静默吞异常；⑨上报摘要按域名与版本聚合去重，明细保留，避免同一违规在告警面上刷屏；⑩当前集过期而备份集命中在宽限内按备份放行；都过期即便命中也要拒，除非显式配宽限，否则轮换窗口会全量失败。

硬约束：轮换与在途校验并发只见完整旧集或新集；stats 返回 evaluations、allowed、denied；snapshot 为 version、hosts、modes、violations、stats 深拷贝，restore 版本非 1 或结构不全给 TLS_SNAPSHOT；违规明细按上限留。pin 集合是信任锚，读取方在轮换瞬间拿到半套配置就等于放宽校验，因此快照与热更新都要整体切换；违规明细按容量淘汰最旧，不能无界增长，否则长期运行会把内存吃穿；恢复后也不得放宽任何已生效的拒绝状态。

验收：python3 -m pytest -q tests 15 条全过，不改测试、不跳过、不写死；轮换与重启自验；只做本地。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 网络与通信安全
- type: Bugfix
- module: tls_pin_set_guard
- typeName: TlsPinSetGuard
