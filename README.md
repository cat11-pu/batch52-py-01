# batch52-py-safety-a-08

## 题面

值班同事这周处理了十几起「密码明明是对的」工单：用户从公司 VPN 登录后反复认证失败，页面提示凭据无效，实际是他手边客户端缓存的 nonce 已经过期，服务端只回了一个不带 stale 标记的普通 401，客户端把过期当成口令错误，用户被引导去重置口令，重置完照样失败。另一头，抓包发现同一个 nonce 配合同一个 cnonce 的计数被重放，摘要却仍然被接受。两件事叠在一起，值班表上写的是认证服务异常，实际是服务端把过期与重放都当成了同一类失败，回给客户端的提示也分不清该换 nonce 还是该改口令。

范围是 gsb/batch52-py-safety-a-08 下的 digest_auth_nonce_guard.py，类名 DigestNonceGuard，模块内另有 hash_hex 与 constant_time_equal 两个工具函数。

公开接口：DigestNonceGuard(*, realm="gsb", secret=None, nonce_ttl=300, nonce_capacity=64, algorithms=("MD5-sess", "SHA-256"), users=None)；set_password(user, password)；issue_challenge(now=None)；parse_authorization(header)；check_authorization(header, *, method="GET", uri="/", body=None, now=None)；nonce_state(nonce)；live_nonces()；purge_expired(now=None)；snapshot() 与 restore(state)；stats()。

摘要口径：MD5-sess 的 HA1 为 md5(md5(user:realm:password):nonce:cnonce)，SHA-256 的 HA1 为 sha256(user:realm:password)；HA2 在 qop=auth 时为 H(method:uri)，在 qop=auth-int 时为 H(method:uri:H(body))；带 qop 时 response 为 H(HA1:nonce:nc:cnonce:qop:HA2)，不带 qop 时为 H(HA1:nonce:HA2)。授权头按逗号分隔的参数解析，参数名大小写不敏感，值由引号包裹，同名参数重复出现按 malformed 处理。

要处理的现象与边界：

① 签发挑战要带 realm、随机 nonce、opaque、qop 列表与算法，qop 按 "auth,auth-int" 输出，默认算法取白名单第一项 MD5-sess，stale 初始为假，nonce 带时间戳与签名，伪造的 nonce 按 nonce_invalid 拒绝；
② nonce 表按 nonce_capacity 封顶，超限淘汰最早签发的一条并计数，不能让表随登录量无限膨胀；nonce_state 返回 live、expired 或 unknown；校验成功时 status 与 code 均为 ok，拒绝时 status 为 rejected、code 为具体原因；
③ 解析失败按 malformed 拒绝，缺少 username、realm、nonce、uri、response 任一必填项按 missing_field 拒绝；
④ 算法只接受白名单内的 MD5-sess 与 SHA-256，SHA-1 之类按 algorithm_unsupported 拒绝；
⑤ realm 与请求不符按 realm_mismatch 拒绝；
⑥ 未登记用户按 unknown_user 拒绝，摘要不符按 bad_credentials 拒绝，两者都不得回显口令；
⑦ nc 必须是 8 位十六进制，格式不符按 nc_invalid 拒绝；服务端按 nonce 与 cnonce 组合记录已用 nc，计数回退或重复一律按重放拒绝，不同 cnonce 各自独立计数，不能共用一条记录；
⑧ 授权头里的 uri 与请求行不一致按 uri_mismatch 拒绝；
⑨ qop 只接受 auth 与 auth-int，其他值按 qop_unsupported 拒绝；qop=auth-int 时实体摘要不匹配要拒绝，qop 缺省时按兼容模式只校验头部字段；
⑩ 过期 nonce 即使摘要正确也不能按凭据错误处理：必须返回带 stale=true 的挑战让客户端换新 nonce 重试，不能返回普通 401 让用户以为口令错了；挑战的存活期按签发时刻加 nonce_ttl；
⑪ 校验摘要使用常数时间比较，不得用普通相等或前缀比较；
⑫ stats 返回 challenges、accepted、rejected、stale_challenges、purged、evicted 六个键；snapshot 返回 version、secret、nonces、stats 四个键。

硬约束：同一 nonce 的多路并发校验以 nonce 为粒度串行，nc 记录与挑战状态不得出现丢更新；nonce 表与 nc 记录都要有硬上限，长期运行不得无限增长；每个 nonce 记录签发时刻、签名与已用 nc 集合，恢复后仍能按原签名通过校验；快照要深拷贝，恢复后已签发 nonce、nc 记录与计数器都要在。

验收：`python3 -m pytest -q tests` 的 15 条用例必须全过，测试不得修改、跳过或按固定输入写死；并发校验与快照恢复自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- name: batch52-py-safety-a-08
- domain: 安全
- sub: 身份认证
- type: Bugfix
- module: digest_auth_nonce_guard
- typeName: DigestNonceGuard
