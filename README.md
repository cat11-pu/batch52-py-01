# batch52-py-safety-a-05

## 题面

校验方这周收到安全组的通报：有人给一份合法的 SD-JWT 凭证额外附了一条自己编的 role=admin 披露，校验方照样采信并放行，持有者凭空多出一个高危角色；另一份提交把密钥绑定 JWT 的 aud 改成别的校验方，签名有效就被通过，凭证可以在不同校验方之间搬运重放；另有一份状态列表索引超出位图长度，被当成未撤销，已吊销的凭证继续通过闸机。凭证是持有者自己挑选披露后提交的，校验方拿到的东西不等于签发时的全量声明，任何一处对位失误都会把未授权声明当成已签发，通报要求把披露对位、密钥绑定与状态查询三处一起收紧。范围是 gsb/batch52-py-safety-a-05 的 sdjwt_vc_verifier.py，类 SdJwtVcVerifier，接收持有者提交的可验证凭证与挑选披露，输出可用声明集合与信任结论。

公开接口：SdJwtVcVerifier(key_resolver, signature_checker, verifier_id='gsb-verifier', max_clock_skew=120, require_kb=True)；parse_sd_jwt(token)；resolve_disclosures(parsed)；verify_presentation(token, kb_jwt, audience, nonce, now)；check_status(issuer, index, now)；register_status_list(issuer, version, bits, now)；其余公开方法见同文件；拒绝抛 SdJwtError(code)。

故障与边界：①令牌按波浪号拆出 JWS 与披露，段数、base64 或 JSON 不合法一律报格式错误，不能让格式异常绕过后续校验；②只接纳摘要与 _sd 条目对得上的披露，未被引用的披露不得并入声明，未对上的披露要整份拒绝，不能只丢那一条了事，否则持有者可以伪造任意声明；③披露只认三元素数组且名称是字符串，结构不对直接拒绝；④头部 alg 只认 ES256，_sd_alg 只认 sha-256，算法白名单写死，不采信头部自称的算法，防止降级到 none；⑤签发者签名不过即拒，验签用解析出来的密钥而不是头部声明；⑥kb-jwt 必填，sd_hash 覆盖整份提交，少一段披露都要对不上，缺失时按拒绝处理，不降级成只验签发者签名；⑦kb-jwt 的 aud 必须等于校验方标识，nonce 只能用一次，iat 超出偏移窗口拒绝；⑧kb-jwt 的 kid 必须等于 cnf 里绑定的持有者公钥标识，防止换钥匙重签；⑨状态位为 1 按已撤销拒绝，越界或找不到列表按未知拒绝，不能当成有效，未知状态不许默认放行；⑩状态列表版本号回退整份丢弃，防止用旧列表洗白已撤销凭证；⑪签发者公钥与状态列表按 kid 缓存，失效后必须回源，缓存条目要有上限，缓存过期不能让吊销结论滞后。

硬约束：校验、状态查询、缓存更新同一把锁，并发提交同一 nonce 只能成功一次，重放请求必须被挡在门外；重启后 nonce 集合、公钥缓存、状态列表与计数从快照恢复，恢复后判定结果与重启前一致；重复登记同版本状态列表幂等；位图与缓存有硬顶，所有拒绝都给出稳定错误码，方便网关按码做差异处置。

验收：python3 -m pytest -q tests 15 条必须全过；不得改测试、跳过、按固定输入写死；并发与重启自行验证；只做本地实现，不引入外部依赖。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 身份认证
- type: Bugfix
- module: sdjwt_vc_verifier
- typeName: SdJwtVcVerifier
