# batch52-py-safety-a-11

## 题面

授权服务这周连着出了两次事故：一次是第三方客户端把同一份签名请求对象隔了两分钟又提交了一遍，审批页照常弹出；另一次更严重，攻击者在授权链接上补了一个 response_type=token，原本只发授权码的流程被改成了隐式流程，令牌直接回到攻击者控制的重定向地址。范围是 gsb/batch52-py-safety-a-11 的 jar_request_object_guard.py，类 JarRequestObjectGuard，在授权端点进入业务处理前完成请求对象的验签、声明核对与一次性消费。

公开接口：JarRequestObjectGuard(*, audience, clock_skew=60, request_uri_ttl=120, jti_retention=3600, max_object_bytes=8192)；register_client(client_id, keys)；has_client(client_id)；create_request_uri(client_id, encoded_object, *, now)；request_uri_state(uri, *, now)；validate_request(query, *, now)；decode_object(encoded)；jti_seen(issuer, client_id, jti)；prune(*, now)；snapshot()；restore(state)；stats()。请求对象是紧凑三段式，段间用点分隔，每段 base64url 无填充编码；签名串取前两段的 ASCII 原文，密钥为该 client_id 下 kid 对应的共享密钥，摘要用 HMAC-SHA256。拒绝统一抛 JarError(code, detail)，错误码以 JAR_ 开头，取值包括 JAR_OBJECT_MISSING、JAR_OBJECT_AMBIGUOUS、JAR_ALGORITHM_REJECTED、JAR_SIGNATURE_INVALID、JAR_CLIENT_UNKNOWN、JAR_ISSUER_MISMATCH、JAR_AUDIENCE_MISMATCH、JAR_EXPIRED、JAR_NOT_YET_VALID、JAR_JTI_MISSING、JAR_PARAMETER_UNSUPPORTED、JAR_PARAMETER_CONFLICT、JAR_OBJECT_TOO_LARGE。create_request_uri 返回以 urn:ietf:params:oauth:request_uri: 开头的地址。校验通过返回 ValidatedRequest，字段为 client_id、response_type（字符串元组）、redirect_uri、scope（去重升序元组）、jti、issued_at、expires_at、state。stats 返回 validated、rejected、request_uris_consumed、jti_recorded、pruned、clients。

要修的行为：① request 与 request_uri 两种携带方式二选一，都没有按对象缺失拒绝，同时出现按携带方式冲突拒绝；② request_uri 只接受本模块创建过的地址，未知地址、超过存活期、已被取用过的地址分别按不同原因拒绝；③ 头部 alg 只接受 HS256，alg 为 none 或其它算法一律拒绝，且必须在验签前判定；④ 按 URL 上的 client_id 取注册密钥验签，client_id 未登记先拒，对象内的 client_id 声明必须与 URL 上的值一致，kid 不存在或签名不符按签名无效拒绝；⑤ iss 必须等于 client_id，aud 必须是授权服务器标识，aud 为数组时包含该标识即可；⑥ exp 必须存在，now 超过 exp 加允许时钟偏移判过期，恰好等于 exp 加偏移仍放行，nbf 晚于 now 加偏移判尚未生效；⑦ jti 必须存在，同一签发方、client_id、jti 只能成功一次，记账窗口至少覆盖对象有效期；⑧ URL 上出现不在支持范围内的查询参数必须整单拒绝，不得忽略，对象内出现未知声明同样拒绝；⑨ 查询参数与对象内声明冲突时整体拒绝，包括对象里 response_type 是 code、URL 上被改成 token 的情形，不得用 URL 值覆盖对象声明；⑩ redirect_uri 与 scope 两侧都带时必须完全一致，scope 去重后按字典序返回；⑪ 请求对象原文超过 max_object_bytes 直接拒绝，不得先解析再判断；⑫ 时钟偏移配置限制在 0 到 300 秒，request_uri 存活期与 jti 记账期必须为正数，配置越界在构造时即拒绝。

硬约束：同一 request_uri 与同一签发方、client_id、jti 组合的并发提交只能有一次成功，其余必须拿到已取用或重放的原因码，判定与写账在同一把锁内完成；快照要还原客户端密钥、request_uri 台账、jti 账本与计数，恢复后继续提交老对象必须仍被拦住，快照不得与在线数据共享可变结构；jti 账本按记账期裁剪，容量不随运行时长增长。

验收：python3 -m pytest -q tests 15 条必须全过；不得改测试、跳过或按固定输入写死；并发与重启场景自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 身份认证
- type: Bugfix
- module: jar_request_object_guard
- typeName: JarRequestObjectGuard
