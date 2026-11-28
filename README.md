# batch52-py-safety-r-02

## 题面

密钥托管平台这个月连爆三张单子：一家租户的服务账号拿着别家租户的数据密钥 ID 直接解封成功，审计里只留下一句解密完成；轮换窗口里有的旧密文突然解不开，有的新写入还在用上一版密钥；还有几次审计记录缺了服务身份，出了事既没法归因，也没法证明到底是谁取走了密钥。范围是 gsb/batch52-py-safety-r-02 的 envelope_kms_guard.py，类 EnvelopeKmsGuard，负责租户数据密钥的信封封装与解封授权、轮换、吊销和访问审计，任何一次越权解封都等于把客户数据整包交出去。平台组复盘时还发现，密钥的租户归属只记在创建时的返回值里，查询接口根本拿不到，解封路径也就无从比对。

公开接口：EnvelopeKmsGuard(*, max_plaintext=65536, max_audit_entries=500)；register_tenant(tenant)；register_service(service_id, *, tenant, can_unwrap=True)；create_data_key(tenant, *, key_id, now=None)；describe_key(tenant, key_id)；wrap(*, tenant, key_id, plaintext, service_id, now=None)；unwrap(envelope, *, tenant, service_id, now=None)；rotate(*, tenant, key_id, now=None)；revoke_key(*, tenant, key_id, now=None)；verify_envelope(envelope)；audit_entries()；stats()；snapshot()、restore(state)；其余公开方法见同文件；拒绝抛 EnvelopeKmsError(code, detail)。

故障与边界：①同一数据密钥被跨租户引用时，必须按租户隔离拒绝，不能因为密钥 ID 存在就放行，解封前要同时核对密钥归属租户与调用方租户；②轮换后旧密文仍用其封装时的版本解封，新封装一律使用最新版本，版本号单调加一，不能出现空洞或回退；③审计记录缺少服务身份时按不可判定处理，拒绝并记 AUDIT_INDETERMINATE，不能当成匿名请求放行；④未登记租户报 TENANT_UNKNOWN，同一租户重复登记按幂等处理；⑤服务未登记报 SERVICE_UNKNOWN，服务不属于请求租户或 can_unwrap 为假报 SERVICE_NOT_AUTHORIZED，同一服务改绑其它租户报 SERVICE_CONFLICT；⑥同一租户下重复的 key_id 报 KEY_EXISTS，密钥不存在报 KEY_NOT_FOUND，create_data_key 返回 KeyView(key_id、tenant、version、status、created_at)；⑦明文必须是 bytes 且非空，类型不对或空串报 PLAINTEXT_INVALID，超过 max_plaintext 报 PAYLOAD_TOO_LARGE，空明文不能当成合法输入，避免用空串探测密钥是否存在；⑧信封必须包含 key_id、tenant、version、nonce、ciphertext、tag 六个字段且十六进制合法，否则报 ENVELOPE_INVALID，密文或 tag 被改动报 INTEGRITY_FAILED；⑨每次封装都要使用新的随机 nonce，同一明文两次封装不得产生相同密文，杜绝 IV 重用；⑩吊销后封装与解封都报 KEY_REVOKED，重复吊销幂等只计一次，轮换不改变密钥状态；⑪审计条目含 seq、operation、tenant、key_id、service_id、outcome、code，按 seq 从 1 递增，只保留最近 max_audit_entries 条，成功与拒绝都记，拒绝计入 denied 并带错误码；⑫快照固定含 schema、tenants、services、keys、audit、stats 六个键，必须可 JSON 序列化且为深拷贝，结构不合法报 SNAPSHOT_INVALID 且原状态不变。

硬约束：封装、解封、轮换、吊销与审计在同一把锁内完成，并发轮换的版本号不得重号、不得跳号，并发请求的审计与统计不得丢条；stats 返回 wraps、unwraps、denied、rotations、revoked 五个计数，统计与审计必须对得上；解封授权与解密是原子的，不能在核对租户之后、取出明文之前被吊销插队；快照恢复后密钥材料、版本、状态、审计与计数都要在，且不与实例共享结构；明文长度与审计条数是资源预算，超限必须明确拒绝，不能截断后放行；审计与统计的写入顺序要让同一请求的成功或拒绝只留一条记录，重试不能重复记账。

验收：python3 -m pytest -q tests 15 条必须全过；不得改测试、跳过、按固定输入写死；并发与重启自行验证；只做本地实现，不引入外部依赖。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 漏洞检测与攻防
- type: Bugfix
- module: envelope_kms_guard
- typeName: EnvelopeKmsGuard
