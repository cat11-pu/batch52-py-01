# batch52-py-safety-a-04

## 题面

账号安全组这周合并了两起冒名工单：有人注册 alice@example.com 之后用 Alice@Example.com 登录，系统当成两个人，攻击者用大小写变体注册了视觉相同的账号，给正主发私信借钱；另一个用户名里夹了零宽字符，肉眼与正主完全一样却通过了唯一性检查，后台按不同键存了两条记录；还有一个域名的 Unicode 写法转码后与公司域名一致，注册入口没认出来，钓鱼账号就这样混进了企业通讯录。这类账号分裂在应急响应里最难查，攻击者用视觉相同的账号发钓鱼邮件、提交改密工单，日志里两条记录看起来都是同一个人。范围是 gsb/batch52-py-safety-a-04 的 identifier_canonicalize_gate.py，类 IdentifierCanonicalizer，把邮箱与用户名换算成系统唯一键，并在注册侧做冲突检测。

公开接口：IdentifierCanonicalizer(policy=None, max_per_tenant=100)；canonical_key(identifier, kind)；normalize_email(email)；to_ascii_domain(domain)；register_identifier(tenant, identifier, kind, now)；bind_login(tenant, identifier, kind, now)；bump_policy(changes, now)；其余公开方法见同文件；拒绝抛 IdentifierError(code)。

故障与边界：①先 NFKC 归一、去首尾空白、剔除格式类不可见字符，格式类包括零宽空格、零宽连接符与左右方向标记，纯不可见表单按非法拒绝，不能让它们参与唯一性判断；②默认折叠大小写，注册与登录共用同一个规整函数，任何一侧单独折叠都会把一个人拆成两个账号，唯一键必须由同一个函数产出；③邮箱本地部按策略折叠加号别名与点号，域名转 punycode 并小写，同一邮箱的常见变体必须落到同一个键；④同一租户内规整键唯一，重复注册按已占用拒绝，冲突要留审计记录；⑤拉丁与西里尔、希腊字母混写的同形字拒绝，脚本按字母的 Unicode 名称归类，数字与符号不参与，只有全同脚本才接受；⑥非法输入统一报参数错误，探测接口只返回原因不抛异常，方便注册页做前置提示；⑦注册保留原始串与规整键的映射供审计，审计映射可按租户导出，事后能还原用户当时输入了什么；⑧策略版本只影响新键，旧键不回溯改写，避免策略升级把存量账号批量改坏；⑨释放后可重新登记，重复释放幂等返回零；⑩租户内登记数受硬顶，防止脚本化批量占名，硬顶与规整长度都在注册前校验。

硬约束：注册、登录、释放共用一把锁，同一租户同键并发注册只能成一个，另一个必须收到占用错误；重启后登记表、策略版本与计数从快照恢复，恢复后规整结果必须与重启前一致；重复释放与重复查询幂等；规整结果长度与登记数都有硬上限。

验收：python3 -m pytest -q tests 15 条必须全过；不得改测试、跳过、按固定输入写死；并发与重启自行验证；只做本地实现，不引入外部依赖。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 身份认证
- type: Bugfix
- module: identifier_canonicalize_gate
- typeName: IdentifierCanonicalizer
